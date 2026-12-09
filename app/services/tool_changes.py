"""Журнал замін фрез — екран «Фрези» (TOOL_CHANGE_PLAN.md, 08.12.26).

Власник: CRM замість Google-таблиці «Фрезы», групування за типом фрези,
заміну з верстата CRM записує сама, без підтвердження. Тут — домен:

* `record_events` — події спостерігача (`tool_watch`) → заміни за правилами
  адміна (`rules`): «сам» — запис одразу, «підказка» — запис `pending`,
  який чекає «Записати» / «Не заміна», «ні» — пропустити;
* `add_manual` / `delete` / `confirm` / `dismiss` — дії екрана;
* `overview` — блоки за типом для вкладки «Облік».

Години заміни = лічильник ПЕРЕД скиданням (так їх записував оператор у
таблицю, власник 08.12.26). RemiCORE: `run_hours` попереднього знімка.
SmartControl: одиниці залишку ще не звірені з екраном — годин не вигадуємо,
у примітці «залишок X → Y».
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Iterable, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Machine, MachineToolEvent, ToolChange, ToolKind

logger = logging.getLogger(__name__)

RULES_KEY = "tool_change_rules"
# Ознака події → правило. Рішення власника 08.12.26: скидання лічильника
# записується само; решта — як налаштує адмін.
RULE_OF_SIGN = {
    "counter_reset": "reset",
    "remaining_up": "reset",
    "new_row": "new_row",
    "tool": "tool",
    "length": "length",
    "filled": "place",
    "emptied": "place",
}
RULES = (
    ("reset", "Лічильник скинули", "залишок угору (SmartControl) або ActRunTime упав (RemiCORE) — головна ознака"),
    ("new_row", "У гнізді новий рядок фрези", "SmartControl"),
    ("tool", "Інший тип фрези в гнізді", "SmartControl — інший T; RemiCORE — інший опис"),
    ("length", "Довжина змінилась ≥ 0,1 мм", "лише підтверджує: довжина «плаває» при кожному вимірюванні"),
    ("place", "Гніздо спорожніло / заповнилось", "фрезу витягли чи поставили"),
)
MODES = ("auto", "hint", "off")
DEFAULT_RULES = {"reset": "auto", "new_row": "auto", "tool": "hint", "length": "off", "place": "off"}
_STRENGTH = {"off": 0, "hint": 1, "auto": 2}

PERIODS = {"30": 30, "365": 365, "all": None}
LAST_ROWS = 5


# ── Хто керує налаштуваннями (власник 08.12.26: «я + кого я додам») ──────────
ACCESS_KEY = "tool_settings_access"


def settings_people(db: Session) -> list[int]:
    """Id людей із доступом до налаштувань «Фрез». Порожньо — усі адміни."""
    from app.settings_store import get_setting

    try:
        raw = json.loads(get_setting(db, ACCESS_KEY) or "[]")
    except ValueError:
        return []
    return [int(v) for v in raw if isinstance(v, int) or (isinstance(v, str) and v.isdigit())]


def can_configure(db: Session, user: Any) -> bool:
    if user is None:
        return False
    people = _active_people(db, settings_people(db))
    if not people:
        return getattr(user, "role", "") == "адмін"
    return user.id in people


def _active_people(db: Session, ids: list[int]) -> list[int]:
    """Лише живі обліковки: вимкнений чи видалений єдиний у списку інакше
    замкнув би налаштування для всіх (тоді — знову всі адміни)."""
    if not ids:
        return []
    from app.models import User

    return list(db.scalars(select(User.id).where(User.id.in_(ids), User.is_active.is_(True))))


def set_settings_people(db: Session, ids: Iterable[int], by: Any) -> list[int]:
    """Зберегти список. Себе прибрати не можна — інакше налаштування замкнуться."""
    from app.settings_store import set_setting

    chosen = sorted({int(i) for i in ids})
    if chosen and by.id not in chosen:
        raise ValueError("себе зі списку прибрати не можна")
    set_setting(db, ACCESS_KEY, json.dumps(chosen))
    return chosen


def rules(db: Session) -> dict[str, str]:
    from app.settings_store import get_setting

    out = dict(DEFAULT_RULES)
    try:
        saved = json.loads(get_setting(db, RULES_KEY) or "{}")
    except ValueError:
        saved = {}
    if isinstance(saved, dict):
        for key, mode in saved.items():
            if key in out and mode in MODES:
                out[key] = mode
    return out


def set_rule(db: Session, key: str, mode: str) -> None:
    from app.settings_store import set_setting

    if key not in DEFAULT_RULES or mode not in MODES:
        raise ValueError("невідоме правило")
    current = rules(db)
    current[key] = mode
    set_setting(db, RULES_KEY, json.dumps(current))


def mode_for(kind: str, current: dict[str, str]) -> str:
    """Найсильніше правило серед ознак події («сам» > «підказка» > «ні»)."""
    best = "off"
    for sign in kind.split(","):
        rule = RULE_OF_SIGN.get(sign.strip())
        if rule and _STRENGTH[current.get(rule, "off")] > _STRENGTH[best]:
            best = current[rule]
    return best


def _norm(text: str) -> str:
    return " ".join(text.lower().replace(".", ",").split())


# Кирилиця, що виглядає як латиниця T-номера: у довідник T13 вписують з
# української розкладки («Т13»), а верстат пише латинське «T13» (08.12.26 так
# не впізнались ні Titan, ні Sec).
_LOOKALIKE = str.maketrans({"Т": "T", "т": "T"})


def tnum(text: str) -> str:
    """T-номер у єдиному вигляді: латинська T, великі літери, без пробілів."""
    return text.translate(_LOOKALIKE).strip().upper()


def _tokens(text: str) -> list[str]:
    return [_norm(t) for t in (text or "").split(",") if t.strip()] if text else []


def match_kind(kinds: Iterable[ToolKind], names: str, *, ini: bool) -> Optional[ToolKind]:
    """Тип фрези за тим, що пише верстат. SmartControl — T-номер (`T13` у
    «T13/T14»), RemiCORE — підрядок опису. Двозначно — None (не вгадуємо)."""
    if not names:
        return None
    found: list[ToolKind] = []
    if ini:
        desc = _norm(names)
        for kind in kinds:
            # Кома в `ini_match` — і розділювач, і частина «2,5mm»: беремо
            # шаблони, розділені «;» або переносом, а кому лишаємо значущою.
            patterns = [_norm(p) for p in (kind.ini_match or "").replace("\n", ";").split(";") if p.strip()]
            if any(p and p in desc for p in patterns):
                found.append(kind)
    else:
        # Гніздо SmartControl несе всі логічні назви фрези («T13/T40/T50»,
        # коротші першими). Власник 08.12.26: T40/T50 не використовуються —
        # вирішує ПЕРША назва, що дає рівно один тип; решта лише запасні.
        wanted = [(kind, {tnum(n) for n in (kind.sc_names or "").split(",") if n.strip()}) for kind in kinds]
        for name in (tnum(n) for n in names.split("/") if n.strip()):
            hits = [kind for kind, have in wanted if name in have]
            if len(hits) == 1:
                return hits[0]
            if hits:
                return None   # одна назва — кілька типів: не вгадуємо
        return None
    return found[0] if len(found) == 1 else None


# Карта гнізд цеху — правило власника (08.12.26), ГОЛОВНЕ джерело типу, без
# довідника: номер гнізда → розмір фрези, хвостовик → з назви верстата.
#   цирконій: T13 — 2,5; T14 — 1,0; T15 — 0,6; T33 — 0,3; T17 — 1,5 торцева;
#   ПММА: T11 — 2,5; T12 — 1,0.
#   Хвостовик 6 мм: 250 нової серії (250i — Sec, Tolik) і 350 старої серії;
#   3 мм: 250 старої серії (250-New, 250-pmma) і 150 серія.
# ПММА іде в той самий блок за геометрією: так таблиця «Фрезы» велася й до CRM
# («250dry pmma» стоїть у «Циркон 3*2,5» і «Циркон 3*1»). Кілька назв — порядок
# переваги (у таблиці є й «6x0.3», і «Циркон 6*0,3»). Довідник типів (колонка
# «T-номери», опис INI) — лише для гнізд, яких тут немає.
SLOT_KINDS: dict[str, tuple[str, ...]] = {
    "T13": ("циркон {s}*2,5",),
    "T14": ("циркон {s}*1",),
    "T15": ("циркон {s}*0,6",),
    "T33": ("циркон {s}*0,3", "{s}*0,3"),
    "T17": ("{s}*1,5 торцевая", "циркон {s}*1,5"),
    "T11": ("циркон {s}*2,5",),
    "T12": ("циркон {s}*1",),
}


def shank_mm(machine_name: str) -> Optional[int]:
    """Хвостовик фрез верстата за назвою: 150 — 3 мм; 250i (нова серія) — 6;
    інший 250 (стара серія) — 3; 350 — 6. Невідома назва — None."""
    name = (machine_name or "").lower()
    if "150" in name:
        return 3
    if "250i" in name:
        return 6
    if "250" in name:
        return 3
    if "350" in name:
        return 6
    return None


def _kind_key(name: str) -> str:
    text = " ".join(name.lower().replace("х", "*").replace("x", "*").replace(".", ",").split())
    return text.replace(" *", "*").replace("* ", "*")


def slot_kind(kinds: Iterable[ToolKind], names: str, machine_name: str) -> Optional[ToolKind]:
    """Тип за картою гнізд: перша назва гнізда, що є в карті, і хвостовик верстата."""
    shank = shank_mm(machine_name)
    if shank is None:
        return None
    by_name = {_kind_key(k.name): k for k in kinds}
    for name in (tnum(n) for n in names.split("/") if n.strip()):
        wanted = SLOT_KINDS.get(name)
        if wanted:
            for pattern in wanted:
                kind = by_name.get(pattern.format(s=shank))
                if kind is not None:
                    return kind
            return None
    return None


def kind_for_event(event: MachineToolEvent, kinds: list[ToolKind],
                   machine_name: str = "") -> Optional[ToolKind]:
    """Тип фрези події верстата.

    Спершу карта гнізд цеху (`SLOT_KINDS` + хвостовик з назви верстата). Гніздо
    поза картою — довідник: SmartControl за T-номером, RemiCORE за описом у
    ToolProperties.INI, а без опису — за номером гнізда з колонки T-номерів."""
    before = json.loads(event.before_json or "{}")
    after = json.loads(event.after_json or "{}")
    ini = before.get("run_hours") is not None or after.get("run_hours") is not None
    names = str(before.get("tool_names") or after.get("tool_names") or "")
    slot = f"T{event.place}" if ini and event.place is not None else names
    kind = slot_kind(kinds, slot, machine_name)
    if kind is None:
        kind = match_kind(kinds, names, ini=ini)
    if kind is None and ini and event.place is not None:
        kind = match_kind(kinds, slot, ini=False)
    return kind


def rematch_unknown(db: Session) -> int:
    """Заміни з верстата без типу — спробувати ще раз за поточним довідником
    (після того, як адмін дописав T-номер чи опис). Повертає, скільки впізнано."""
    kinds = list(db.scalars(select(ToolKind).where(ToolKind.active.is_(True))))
    rows = db.scalars(select(ToolChange).where(
        ToolChange.source == "machine", ToolChange.kind_id.is_(None),
        ToolChange.deleted_at.is_(None), ToolChange.event_id.is_not(None)))
    found = 0
    for change in rows:
        event = db.get(MachineToolEvent, change.event_id)
        kind = kind_for_event(event, kinds, change.machine_label or "") if event is not None else None
        if kind is not None:
            change.kind_id = kind.id
            found += 1
    if found:
        db.commit()
    return found


def _fmt_hours(value: Optional[float]) -> str:
    """Години як у таблиці «Фрезы»: «87», «73,5» (одна цифра після коми)."""
    if value is None:
        return "—"
    rounded = round(value, 1)
    if rounded == int(rounded):
        return str(int(rounded))
    return f"{rounded:.1f}".replace(".", ",")


def sc_worked_hours(before: dict) -> Optional[float]:
    """SmartControl: `ServiceLife` — заданий ліміт годин (напр. 70), `ServiceLifeRemaining`
    — скільки годин з нього лишилось (власник 09.12.26). Напрацювання знятої фрези =
    ліміт − залишок ДО заміни. Немає чисел чи вийшло від'ємне — None, не вгадуємо."""
    life, left = before.get("service_life"), before.get("remaining")
    if not isinstance(life, (int, float)) or not isinstance(left, (int, float)):
        return None
    worked = float(life) - float(left)
    return round(worked, 2) if worked >= 0 else None


def _from_event(event: MachineToolEvent, kinds: list[ToolKind], machine: Optional[Machine],
                mode: str) -> ToolChange:
    before = json.loads(event.before_json or "{}")
    after = json.loads(event.after_json or "{}")
    ini = before.get("run_hours") is not None or after.get("run_hours") is not None
    names = str(before.get("tool_names") or after.get("tool_names") or "")
    kind = kind_for_event(event, kinds, machine.name if machine else "")
    if ini:
        hours = before.get("run_hours")
        note = f"T{event.place} · лічильник {_fmt_hours(hours)} → {_fmt_hours(after.get('run_hours'))}"
    else:
        hours = sc_worked_hours(before)
        note = (f"{names or 'гніздо'} · гніздо {event.place}: залишок "
                f"{before.get('remaining', '—')} → {after.get('remaining', '—')}")
    return ToolChange(
        kind_id=kind.id if kind else None,
        kind_label=(names or f"T{event.place}")[:120],
        machine_id=event.machine_id,
        machine_label=machine.name if machine else "",
        changed_at=event.at,
        hours=float(hours) if isinstance(hours, (int, float)) else None,
        operator="",
        note=f"{note} ({event.kind})"[:300],
        source="machine",
        pending=mode == "hint",
        event_id=event.id,
        created_at=datetime.now(),
    )


def record_events(db: Session, machine_id: int, events: list[MachineToolEvent]) -> list[ToolChange]:
    """Події спостерігача → заміни. Точку відліку й нове гніздо не пишемо."""
    real = [e for e in events if e.kind not in ("baseline", "new_place") and e.id is not None]
    if not real:
        return []
    current = rules(db)
    kinds = list(db.scalars(select(ToolKind).where(ToolKind.active.is_(True))))
    machine = db.get(Machine, machine_id)
    made: list[ToolChange] = []
    for event in real:
        mode = mode_for(event.kind, current)
        if mode == "off":
            continue
        change = _from_event(event, kinds, machine, mode)
        db.add(change)
        made.append(change)
        logger.info("Фрези %s: заміна %s (%s, %s)", change.machine_label, change.kind_label or "?",
                    event.kind, "підказка" if change.pending else "записано")
    db.commit()
    return made


# ── Дії екрана ──────────────────────────────────────────────────────────────


def parse_hours(raw: str) -> Optional[float]:
    """«72», «72,5», «36:14:22» → години; порожньо — None; сміття — ValueError."""
    text = (raw or "").strip().replace(",", ".")
    if not text:
        return None
    if ":" in text:
        parts = text.split(":")
        if len(parts) not in (2, 3) or not all(p.isdigit() for p in parts):
            raise ValueError("години — число або ГГ:ХХ:СС")
        nums = [int(p) for p in parts] + [0]
        return round(nums[0] + nums[1] / 60 + nums[2] / 3600, 4)
    value = float(text)
    if value < 0 or value > 2000:
        raise ValueError("години поза межами")
    return value


def add_manual(db: Session, *, kind_id: int, machine_id: Optional[int], changed_at: datetime,
               hours: Optional[float], operator: str, note: str, user_id: Optional[int]) -> ToolChange:
    kind = db.get(ToolKind, kind_id)
    if kind is None:
        raise ValueError("невідомий тип фрези")
    machine = db.get(Machine, machine_id) if machine_id else None
    change = ToolChange(
        kind_id=kind.id, kind_label=kind.name, machine_id=machine.id if machine else None,
        machine_label=machine.name if machine else "", changed_at=changed_at, hours=hours,
        operator=operator.strip()[:40], note=note.strip()[:300], source="manual",
        created_at=datetime.now(), created_by_id=user_id,
    )
    db.add(change)
    db.commit()
    return change


def delete(db: Session, change_id: int, reason: str, user_id: Optional[int]) -> ToolChange:
    change = db.get(ToolChange, change_id)
    if change is None or change.deleted_at is not None:
        raise ValueError("запису немає")
    reason = reason.strip()
    if not reason:
        raise ValueError("потрібна причина")
    change.deleted_at = datetime.now()
    change.deleted_reason = reason[:200]
    change.deleted_by_id = user_id
    db.commit()
    return change


def confirm(db: Session, change_id: int, kind_id: Optional[int], user_id: Optional[int]) -> ToolChange:
    """Підказку з верстата — у журнал (з типом, якщо його обрали)."""
    change = db.get(ToolChange, change_id)
    if change is None or change.deleted_at is not None:
        raise ValueError("запису немає")
    if kind_id:
        kind = db.get(ToolKind, kind_id)
        if kind is None:
            raise ValueError("невідомий тип фрези")
        change.kind_id = kind.id
    if change.kind_id is None:
        raise ValueError("оберіть тип фрези")
    change.pending = False
    change.created_by_id = change.created_by_id or user_id
    db.commit()
    return change


def dismiss(db: Session, change_id: int, user_id: Optional[int]) -> ToolChange:
    return delete(db, change_id, "не заміна (підказка з верстата)", user_id)


# ── Облік ───────────────────────────────────────────────────────────────────


@dataclass
class KindBlock:
    kind: ToolKind
    rows: list[ToolChange] = field(default_factory=list)

    @property
    def count(self) -> int:
        return len(self.rows)

    @property
    def avg(self) -> Optional[float]:
        hours = [r.hours for r in self.rows if r.hours is not None]
        return sum(hours) / len(hours) if hours else None

    @property
    def last(self) -> Optional[ToolChange]:
        return self.rows[-1] if self.rows else None

    @property
    def recent(self) -> list[ToolChange]:
        return list(reversed(self.rows[-LAST_ROWS:]))

    @property
    def bars(self) -> list[dict[str, Any]]:
        """Стовпчики годин кожної заміни: висота від найдовшої, мітка
        «довше/коротше» — на ±20 % від середнього."""
        avg = self.avg
        top = max((r.hours or 0 for r in self.rows), default=0) or 1
        out = []
        for r in self.rows[-40:]:
            tone = ""
            if avg and r.hours is not None:
                tone = "hi" if r.hours > avg * 1.2 else "lo" if r.hours < avg * 0.8 else ""
            out.append({"pct": round((r.hours or 0) / top * 100, 1), "tone": tone, "row": r})
        return out

    @property
    def avg_pct(self) -> Optional[float]:
        avg = self.avg
        top = max((r.hours or 0 for r in self.rows), default=0)
        return round(avg / top * 100, 1) if avg and top else None


def _live(db: Session):
    return select(ToolChange).where(ToolChange.deleted_at.is_(None))


def overview(db: Session, *, period: str = "365", machine_id: Optional[int] = None,
             now: Optional[datetime] = None) -> dict[str, Any]:
    days = PERIODS.get(period, 365)
    query = _live(db).where(ToolChange.pending.is_(False))
    if days is not None:
        query = query.where(ToolChange.changed_at >= (now or datetime.now()) - timedelta(days=days))
    if machine_id:
        query = query.where(ToolChange.machine_id == machine_id)
    rows = list(db.scalars(query.order_by(ToolChange.changed_at, ToolChange.id)))
    kinds = list(db.scalars(select(ToolKind).where(ToolKind.active.is_(True))
                            .order_by(ToolKind.sort_order, ToolKind.id)))
    blocks = {k.id: KindBlock(k) for k in kinds}
    unknown: list[ToolChange] = []
    for row in rows:
        block = blocks.get(row.kind_id) if row.kind_id else None
        (block.rows if block else unknown).append(row)
    pending = list(db.scalars(_live(db).where(ToolChange.pending.is_(True))
                              .order_by(ToolChange.changed_at.desc())))
    return {
        "blocks": list(blocks.values()),
        "unknown": list(reversed(unknown)),
        "pending": pending,
        "total": len(rows),
        "fmt_hours": _fmt_hours,
    }


def all_rows(db: Session, kind_id: int, *, period: str = "all", machine_id: Optional[int] = None,
             now: Optional[datetime] = None) -> list[ToolChange]:
    days = PERIODS.get(period)
    query = _live(db).where(ToolChange.kind_id == kind_id, ToolChange.pending.is_(False))
    if days is not None:
        query = query.where(ToolChange.changed_at >= (now or datetime.now()) - timedelta(days=days))
    if machine_id:
        query = query.where(ToolChange.machine_id == machine_id)
    return list(db.scalars(query.order_by(ToolChange.changed_at.desc(), ToolChange.id.desc())))
