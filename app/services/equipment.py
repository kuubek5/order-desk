"""Обладнання: паспорти, журнал робіт і доступ (EQUIPMENT_BRIEF.md, етап Ф1).

Що тут живе і чому так:

* **Паспорт** (`Equipment`) — окрема таблиця з посиланням на `Machine` /
  `Furnace`; ті живуть для телеметрії й не чіпаються. Паспорти фрезерних, SISMA
  й печей застосунок створює сам із наявних рядків (`ensure_passports`), Limu й
  непідключені печі — адмін руками. Назву пов'язаного обладнання показуємо
  ЖИВОЮ з `Machine`/`Furnace` — друге джерело правди про назву не заводимо.
* **Журнал лише дописується** (бриф §2): правка = новий рядок із `supersedes_id`,
  видалення = позначка з причиною. Поточна версія — та, яку ніхто не замінив
  (`_current_clause`). Дві одночасні правки однієї версії ловить унікальність
  `supersedes_id`: друга отримує «запис уже змінили».
* **Доступ поіменно** (рішення власника 01.12.26): JSON `{id: рівень}` у
  `equipment_access`. Адмін KuubMill — завжди рівень «адмін»; не вписаний у
  перелік — розділу не бачить. Рівні: перегляд < записи < адмін. Файли й
  ліцензії — етап Ф3.
* **Дубль журналу** (бриф §6): після кожного запису — `journal.json` (повний,
  усі версії, для відновлення) і `Журнал <назва>.csv` (Excel) у теку
  обладнання. Поки лише локально (`equipment_journal_dir`, типово
  `DATA_DIR/equipment`); Synology — Ф3. Збій дубля запис НЕ скасовує: база
  головна, дубль доганяє на наступному записі або кнопкою.

Грошей тут немає свідомо (рішення власника): запчастини — назва й кількість.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import DATA_DIR
from app.models import Equipment, Furnace, Machine, MaintenanceEntry, MaintenancePlan, User
from app.settings_store import get_setting, set_setting

logger = logging.getLogger(__name__)

# ── Словники ────────────────────────────────────────────────────────────────

# Порядок груп у списку — як у цеху: фрезерування → спікання → друк.
KINDS: dict[str, tuple[str, str]] = {
    "mill": ("Фрезерні", "Фрезерний верстат"),
    "furnace": ("Печі", "Піч спікання"),
    "slm": ("SLM", "SLM-принтер"),
}
STATUSES: dict[str, str] = {"working": "Працює", "repair": "Ремонт", "retired": "Списано"}
ENTRY_KINDS: dict[str, str] = {
    "planned": "Планове ТО",
    "repair": "Ремонт",
    "software": "ПЗ",
    "calibration": "Калібрування",
    "inspection": "Огляд",
    "incident": "Інцидент",
}
ENTRY_STATES: dict[str, str] = {"closed": "закрито", "open": "відкрито"}
# Мірило напрацювання за типом обладнання. Знімок підставляє лічильник із
# телеметрії (`equipment_runtime`, Ф2); введене руками має позначку.
RUNTIME_UNITS: dict[str, str] = {"h": "год", "cycles": "циклів", "layers": "шарів"}
DEFAULT_UNIT = {"mill": "h", "furnace": "cycles", "slm": "layers"}

# ── Доступ ──────────────────────────────────────────────────────────────────

ACCESS_KEY = "equipment_access"
DIR_KEY = "equipment_journal_dir"

NONE = ""
VIEW = "view"
WRITE = "write"
# Ф3 (бриф §7): «Файли» — завантажує й качає копії, крім ліцензій; «Ліцензії» —
# ще й категорію «ліцензії й ключі». Порядок — як у брифі, кожен рівень
# включає попередні; адмін — усе.
FILES = "files"
LICENSES = "licenses"
ADMIN = "admin"
LEVELS: dict[str, str] = {VIEW: "Перегляд", WRITE: "Записи", FILES: "Файли", LICENSES: "Ліцензії", ADMIN: "Адмін"}
_RANK = {NONE: 0, VIEW: 1, WRITE: 2, FILES: 3, LICENSES: 4, ADMIN: 5}
# Слово форми → рівень. «none» — ВЛАСНЕ слово для «немає доступу»: порожнє
# поле сервер читає як «поля не було» (CLAUDE.md §14).
LEVEL_WORDS: dict[str, str] = {"none": NONE, **{key: key for key in LEVELS}}

KUUBMILL_ADMIN = "адмін"


def access_map(db: Session) -> dict[int, str]:
    """{id користувача: рівень}. Зіпсоване значення = порожньо (нікому), а не 500."""
    try:
        raw = json.loads(get_setting(db, ACCESS_KEY) or "{}")
    except ValueError:
        return {}
    if not isinstance(raw, dict):
        return {}
    out: dict[int, str] = {}
    for key, level in raw.items():
        if str(key).isdigit() and level in LEVELS:
            out[int(key)] = level
    return out


def level_from_map(user: Any, levels: dict[int, str]) -> str:
    if user is None:
        return NONE
    if getattr(user, "role", None) == KUUBMILL_ADMIN:
        return ADMIN
    return levels.get(getattr(user, "id", None) or 0, NONE)


def level_of(db: Session, user: Any) -> str:
    return level_from_map(user, access_map(db))


def allows(level: str, need: str) -> bool:
    return _RANK.get(level, 0) >= _RANK[need]


def set_level(db: Session, user_id: int, level: str) -> None:
    """Видати людині рівень (`NONE` — забрати). Адміна KuubMill тут не буває:
    він «адмін» завжди, і запис у перелік нічого б не змінив."""
    if level not in _RANK:
        raise ValueError(level)
    levels = access_map(db)
    if level == NONE:
        levels.pop(user_id, None)
    else:
        levels[user_id] = level
    set_setting(db, ACCESS_KEY, json.dumps({str(k): v for k, v in sorted(levels.items())}))


def access_rows(db: Session) -> list[dict]:
    """Таблиця «Доступ»: усі не-адміни з поточним рівнем."""
    levels = access_map(db)
    people = db.scalars(
        select(User).where(User.role != KUUBMILL_ADMIN).order_by(User.full_name, User.username)
    ).all()
    return [
        {"id": u.id, "name": u.full_name or u.username, "level": levels.get(u.id, NONE)}
        for u in people
    ]


# ── Паспорти ────────────────────────────────────────────────────────────────


def _is_sisma(name: str) -> bool:
    return "sisma" in (name or "").lower()


def ensure_passports(db: Session) -> int:
    """Створити паспорти для верстатів і печей, яких ще немає. Повертає скільки.

    Рядок, що вже є (зокрема «не ведемо облік»), не чіпається: інакше вибір
    адміна прибрати допоміжну піч скасовувався б на кожному відкритті сторінки.
    Коміт — справа того, хто кличе."""
    have_m = set(db.scalars(select(Equipment.machine_id).where(Equipment.machine_id.is_not(None))))
    have_f = set(db.scalars(select(Equipment.furnace_id).where(Equipment.furnace_id.is_not(None))))
    created = 0
    now = datetime.now()
    for m in db.scalars(select(Machine).order_by(Machine.sort_order, Machine.id)):
        if m.id in have_m:
            continue
        sisma = _is_sisma(m.name)
        db.add(Equipment(
            kind="slm" if sisma else "mill", machine_id=m.id, name=m.name,
            manufacturer="SISMA" if sisma else "imes-icore", created_at=now,
        ))
        created += 1
    for f in db.scalars(select(Furnace).order_by(Furnace.sort_order, Furnace.id)):
        if f.id in have_f:
            continue
        db.add(Equipment(kind="furnace", furnace_id=f.id, name=f.name, created_at=now))
        created += 1
    if created:
        db.flush()
    return created


def create_manual(db: Session, *, kind: str, name: str, user: Any) -> Equipment:
    """Паспорт без посилання (Limu, піч, якої немає в KuubMill)."""
    name = (name or "").strip()[:80]
    if kind not in KINDS:
        raise EquipmentError("Невідомий вид обладнання.")
    if not name:
        raise EquipmentError("Вкажіть назву.")
    eq = Equipment(kind=kind, name=name, created_at=datetime.now(),
                   created_by_id=getattr(user, "id", None))
    db.add(eq)
    db.flush()
    return eq


class EquipmentError(ValueError):
    """Помилка вводу, яку показуємо людині як є."""


def _names(db: Session) -> tuple[dict[int, Machine], dict[int, Furnace]]:
    machines = {m.id: m for m in db.scalars(select(Machine))}
    furnaces = {f.id: f for f in db.scalars(select(Furnace))}
    return machines, furnaces


def display_name(eq: Equipment, machines: dict[int, Machine], furnaces: dict[int, Furnace]) -> str:
    if eq.machine_id and eq.machine_id in machines:
        return machines[eq.machine_id].name
    if eq.furnace_id and eq.furnace_id in furnaces:
        return furnaces[eq.furnace_id].name
    return eq.name


def _parse_date(raw: str) -> Optional[date]:
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        raise EquipmentError(f"Дата «{raw}» не читається.") from None


def update_passport(db: Session, eq: Equipment, form: dict[str, str], user: Any) -> None:
    """Правка паспорта (рівень «адмін»). Хто й коли — завжди."""
    def text(key: str, limit: int) -> str:
        return (form.get(key) or "").strip()[:limit]

    if not (eq.machine_id or eq.furnace_id):
        name = text("name", 80)
        if not name:
            raise EquipmentError("Назва не може бути порожньою.")
        eq.name = name
    year_raw = text("year", 4)
    if year_raw and not (year_raw.isdigit() and 1980 <= int(year_raw) <= 2100):
        raise EquipmentError("Рік — чотири цифри.")
    status = form.get("status") or eq.status
    if status not in STATUSES:
        raise EquipmentError("Невідомий статус.")
    eq.model = text("model", 120)
    eq.manufacturer = text("manufacturer", 120)
    eq.serial_no = text("serial_no", 80)
    eq.year = int(year_raw) if year_raw else None
    eq.commissioned_on = _parse_date(form.get("commissioned_on", ""))
    eq.warranty_until = _parse_date(form.get("warranty_until", ""))
    eq.location = text("location", 120)
    eq.note = (form.get("note") or "").strip()[:4000]
    eq.status = status
    # «tracked» — власне слово для кожного стану (§14: порожнє = «поля не було»).
    tracked = form.get("tracked")
    if tracked in ("yes", "no"):
        eq.tracked = tracked == "yes"
    eq.updated_at = datetime.now()
    eq.updated_by_id = getattr(user, "id", None)


# ── Журнал ──────────────────────────────────────────────────────────────────


def _current_clause():
    """Поточна версія = на неї ніхто не посилається `supersedes_id`."""
    replaced = select(MaintenanceEntry.supersedes_id).where(MaintenanceEntry.supersedes_id.is_not(None))
    return MaintenanceEntry.id.not_in(replaced)


def current_entries(db: Session, equipment_id: int) -> list[MaintenanceEntry]:
    """Поточні версії записів (і видалені — вони лишаються на екрані з позначкою)."""
    return list(db.scalars(
        select(MaintenanceEntry)
        .where(MaintenanceEntry.equipment_id == equipment_id, _current_clause())
        .order_by(MaintenanceEntry.started_at.desc(), MaintenanceEntry.id.desc())
    ))


def versions_of(db: Session, root_id: int) -> list[MaintenanceEntry]:
    """Усі версії запису, від першої до поточної."""
    return list(db.scalars(
        select(MaintenanceEntry).where(MaintenanceEntry.root_id == root_id).order_by(MaintenanceEntry.id)
    ))


def is_current(db: Session, entry: MaintenanceEntry) -> bool:
    return db.scalar(
        select(func.count()).select_from(MaintenanceEntry).where(MaintenanceEntry.supersedes_id == entry.id)
    ) == 0


@dataclass
class EntryInput:
    kind: str
    title: str
    description: str
    started_at: datetime
    ended_at: Optional[datetime]
    downtime_min: Optional[int]
    runtime_value: Optional[float]
    runtime_unit: str
    performer_id: Optional[int]
    parts: list[dict] = field(default_factory=list)
    state: str = "closed"
    plan_id: Optional[int] = None
    # False — значення підставив лічильник і людина його не міняла.
    runtime_manual: bool = True


_PART_RE = re.compile(r"^(?P<name>.*?)[\s×xх*·:,;-]+(?P<qty>\d+(?:[.,]\d+)?)\s*(?:шт\.?)?$", re.IGNORECASE)


def parse_parts(raw: str) -> list[dict]:
    """Запчастини з textarea: рядок = «назва × кількість»; без числа — 1."""
    out = []
    for line in (raw or "").splitlines():
        line = line.strip()
        if not line:
            continue
        match = _PART_RE.match(line)
        if match and match.group("name").strip():
            qty_raw = match.group("qty").replace(",", ".")
            qty: float | int = float(qty_raw)
            if float(qty).is_integer():
                qty = int(qty)
            out.append({"name": match.group("name").strip()[:120], "qty": qty})
        else:
            out.append({"name": line[:120], "qty": 1})
    return out[:30]


def parts_text(parts: list[dict]) -> str:
    return "\n".join(f"{p['name']} × {p['qty']}" for p in parts)


def parts_of(entry: MaintenanceEntry) -> list[dict]:
    try:
        raw = json.loads(entry.parts_json or "[]")
    except ValueError:
        return []
    return [p for p in raw if isinstance(p, dict) and p.get("name")] if isinstance(raw, list) else []


def _parse_dt(raw: str, label: str) -> Optional[datetime]:
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        raise EquipmentError(f"{label}: дата «{raw}» не читається.") from None


def _parse_int(raw: str, label: str) -> int:
    raw = (raw or "").strip()
    if not raw:
        return 0
    if not raw.isdigit():
        raise EquipmentError(f"{label} — ціле число.")
    return int(raw)


def entry_input(form: dict[str, str], eq: Equipment, *, now: Optional[datetime] = None) -> EntryInput:
    """Розібрати форму запису. Дата й виконавець підставляються самі."""
    kind = form.get("kind") or ""
    if kind not in ENTRY_KINDS:
        raise EquipmentError("Оберіть, що робили.")
    started = _parse_dt(form.get("started_at", ""), "Початок") or (now or datetime.now()).replace(second=0, microsecond=0)
    ended = _parse_dt(form.get("ended_at", ""), "Кінець")
    if ended is not None and ended < started:
        raise EquipmentError("Кінець раніше за початок.")
    hours = _parse_int(form.get("downtime_h", ""), "Простій, год")
    minutes = _parse_int(form.get("downtime_m", ""), "Простій, хв")
    downtime = hours * 60 + minutes if (form.get("downtime_h") or form.get("downtime_m")) else None
    runtime_raw = (form.get("runtime_value") or "").strip().replace(",", ".").replace(" ", "")
    runtime: Optional[float] = None
    if runtime_raw:
        try:
            runtime = float(runtime_raw)
        except ValueError:
            raise EquipmentError("Напрацювання — число.") from None
        if runtime < 0:
            raise EquipmentError("Напрацювання не буває від'ємним.")
    unit = form.get("runtime_unit") or DEFAULT_UNIT.get(eq.kind, "h")
    if unit not in RUNTIME_UNITS:
        unit = DEFAULT_UNIT.get(eq.kind, "h")
    performer_raw = (form.get("performer_id") or "").strip()
    state = form.get("state") or "closed"
    if state not in ENTRY_STATES:
        state = "closed"
    title = (form.get("title") or "").strip()[:200] or ENTRY_KINDS[kind]
    plan_raw = (form.get("plan_id") or "").strip()
    # Підставлене лічильником значення повертається з форми прихованим полем:
    # збіг = людина його не чіпала, позначки «вручну» немає.
    auto_raw = (form.get("runtime_auto") or "").strip().replace(",", ".").replace(" ", "")
    manual = runtime is not None and not (auto_raw and auto_raw == runtime_raw)
    return EntryInput(
        kind=kind,
        title=title,
        description=(form.get("description") or "").strip()[:8000],
        started_at=started,
        ended_at=ended,
        downtime_min=downtime,
        runtime_value=runtime,
        runtime_unit=unit if runtime is not None else "",
        performer_id=int(performer_raw) if performer_raw.isdigit() else None,
        parts=parse_parts(form.get("parts", "")),
        state=state,
        plan_id=int(plan_raw) if plan_raw.isdigit() else None,
        runtime_manual=manual,
    )


def _apply(entry: MaintenanceEntry, data: EntryInput) -> None:
    entry.kind = data.kind
    entry.title = data.title
    entry.description = data.description
    entry.started_at = data.started_at
    entry.ended_at = data.ended_at
    entry.downtime_min = data.downtime_min
    entry.runtime_value = data.runtime_value
    entry.runtime_unit = data.runtime_unit
    entry.runtime_manual = data.runtime_value is not None and data.runtime_manual
    entry.plan_id = data.plan_id
    entry.performer_id = data.performer_id
    entry.parts_json = json.dumps(data.parts, ensure_ascii=False)
    entry.state = data.state


def add_entry(db: Session, eq: Equipment, data: EntryInput, user: Any) -> MaintenanceEntry:
    entry = MaintenanceEntry(equipment_id=eq.id, created_at=datetime.now(),
                             created_by_id=getattr(user, "id", None))
    _apply(entry, data)
    db.add(entry)
    db.flush()
    entry.root_id = entry.id
    return entry


def edit_entry(db: Session, old: MaintenanceEntry, data: EntryInput, user: Any) -> MaintenanceEntry:
    """Правка = нова версія. Стара лишається як є (бриф §2 п.1)."""
    if old.deleted_at is not None:
        raise EquipmentError("Запис видалено — правити нема чого.")
    if not is_current(db, old):
        raise EquipmentError("Запис уже змінили — відкрийте його ще раз.")
    entry = MaintenanceEntry(
        equipment_id=old.equipment_id, root_id=old.root_id or old.id, supersedes_id=old.id,
        created_at=datetime.now(), created_by_id=getattr(user, "id", None),
    )
    _apply(entry, data)
    db.add(entry)
    db.flush()
    return entry


def delete_entry(db: Session, entry: MaintenanceEntry, reason: str, user: Any) -> None:
    """Видалення = позначка з причиною на поточній версії; рядок лишається."""
    reason = (reason or "").strip()[:300]
    if not reason:
        raise EquipmentError("Вкажіть причину видалення.")
    if entry.deleted_at is not None:
        raise EquipmentError("Запис уже видалено.")
    if not is_current(db, entry):
        raise EquipmentError("Видаляти можна лише поточну версію запису.")
    entry.deleted_at = datetime.now()
    entry.deleted_by_id = getattr(user, "id", None)
    entry.delete_reason = reason


# ── Огляд для екрана ────────────────────────────────────────────────────────


def _fmt_minutes(total: int) -> str:
    hours, minutes = divmod(int(total), 60)
    if hours and minutes:
        return f"{hours} год {minutes} хв"
    if hours:
        return f"{hours} год"
    return f"{minutes} хв"


def downtime_text(minutes: Optional[int]) -> str:
    return "" if minutes is None else _fmt_minutes(minutes)


def runtime_text(entry: MaintenanceEntry) -> str:
    if entry.runtime_value is None:
        return ""
    value = entry.runtime_value
    shown = f"{int(value):,}".replace(",", " ") if float(value).is_integer() else f"{value:g}"
    return f"{shown} {RUNTIME_UNITS.get(entry.runtime_unit, '')}".strip()


def kpis(db: Session, equipment_id: int, *, now: Optional[datetime] = None) -> dict:
    """Показники з журналу. Напрацювання й наступне ТО рахує
    `equipment_runtime` / `equipment_plan` — їх додає роутер."""
    now = now or datetime.now()
    live = [e for e in current_entries(db, equipment_id) if e.deleted_at is None]
    since = now - timedelta(days=30)
    recent = [e for e in live if e.started_at >= since]
    downtime = sum(e.downtime_min or 0 for e in recent)
    repairs = sum(1 for e in recent if e.kind in ("repair", "incident"))
    return {
        "entries": len(live),
        "downtime_30": _fmt_minutes(downtime) if downtime else "0",
        "repairs_30": repairs,
        "open": sum(1 for e in live if e.state == "open"),
        "last": live[0] if live else None,
    }


def group_list(db: Session) -> dict:
    """Список зліва: групи за `KINDS` + згорнута «Не ведемо облік»."""
    machines, furnaces = _names(db)
    rows = db.scalars(select(Equipment).order_by(Equipment.id)).all()
    counts = dict(db.execute(
        select(MaintenanceEntry.equipment_id, func.count())
        .where(_current_clause(), MaintenanceEntry.deleted_at.is_(None))
        .group_by(MaintenanceEntry.equipment_id)
    ).all())
    open_counts = dict(db.execute(
        select(MaintenanceEntry.equipment_id, func.count())
        .where(_current_clause(), MaintenanceEntry.deleted_at.is_(None), MaintenanceEntry.state == "open")
        .group_by(MaintenanceEntry.equipment_id)
    ).all())

    def sort_key(eq: Equipment) -> tuple:
        if eq.machine_id and eq.machine_id in machines:
            return (0, machines[eq.machine_id].sort_order, eq.id)
        if eq.furnace_id and eq.furnace_id in furnaces:
            return (0, furnaces[eq.furnace_id].sort_order, eq.id)
        return (1, 0, eq.id)

    groups: dict[str, list[dict]] = {kind: [] for kind in KINDS}
    hidden = []
    for eq in sorted(rows, key=sort_key):
        item = {
            "eq": eq,
            "name": display_name(eq, machines, furnaces),
            "sub": eq.model or KINDS.get(eq.kind, ("", ""))[1],
            "entries": counts.get(eq.id, 0),
            "open": open_counts.get(eq.id, 0),
            "linked": bool(eq.machine_id or eq.furnace_id),
        }
        if not eq.tracked:
            hidden.append(item)
        elif eq.kind in groups:
            groups[eq.kind].append(item)
    return {
        "groups": [{"kind": k, "title": KINDS[k][0], "items": groups[k]} for k in KINDS],
        "hidden": hidden,
        "total": sum(len(v) for v in groups.values()),
    }


def live_states(db: Session) -> dict[int, dict]:
    """Живий стан пов'язаного обладнання — з ТИХ САМИХ знімків, що екрани
    «Верстати» й «Печі» (бриф §4.1: не друге джерело правди). Лише пам'ять
    процесу, до пристроїв не ходимо."""
    from app.furnace_ocr import STATUS_RUN, STATUS_WAIT
    from app.services import furnace as furnace_svc
    from app.services import machines as machines_svc

    rows = db.scalars(select(Equipment)).all()
    by_machine = {eq.machine_id: eq.id for eq in rows if eq.machine_id}
    by_furnace = {eq.furnace_id: eq.id for eq in rows if eq.furnace_id}
    out: dict[int, dict] = {}
    try:
        for card in machines_svc.snapshot(db):
            eq_id = by_machine.get(card.target.machine_id) if card.target.machine_id else None
            if eq_id is None:
                continue
            key = card.state_key
            if key == "run":
                pct = card.percent
                text = f"фрезерує · {pct} %" if pct is not None else "фрезерує"
            else:
                text = card.state_word or key
            tone = {"run": "ok", "busy": "ok", "done": "ok", "off": "bad", "fault": "bad"}.get(key, "idle")
            out[eq_id] = {"text": text, "tone": tone}
        furnace_ids = {(f.host, f.port): f.id for f in db.scalars(select(Furnace))}
        for fcard in furnace_svc.snapshot(db):
            fid = furnace_ids.get((fcard.target.host, fcard.target.port))
            eq_id = by_furnace.get(fid) if fid is not None else None
            if eq_id is None:
                continue
            if fcard.has_problem:
                out[eq_id] = {"text": "немає зв'язку", "tone": "bad"}
            elif fcard.status == STATUS_RUN:
                out[eq_id] = {"text": "спікає", "tone": "ok"}
            elif fcard.status == STATUS_WAIT:
                out[eq_id] = {"text": "очікує", "tone": "idle"}
    except Exception:  # noqa: BLE001 — живий стан не варт того, щоб ламати сторінку
        logger.warning("Обладнання: живий стан не зібрано", exc_info=True)
    return out


# ── Дубль журналу (journal.json + CSV) ──────────────────────────────────────

ROOT_FOLDER = "KuubMill-Equipment"
_UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


def journal_root(db: Session) -> Path:
    raw = (get_setting(db, DIR_KEY) or "").strip()
    return Path(raw) if raw else DATA_DIR / "equipment"


def _safe(name: str) -> str:
    return _UNSAFE.sub("_", name).strip(" .") or "без назви"


def equipment_dir(root: Path, eq: Equipment, name: str) -> Path:
    """`<корінь>/KuubMill-Equipment/<Група>/<назва>__e<id>/` (бриф §5). Номер
    паспорта в імені теки — щоб перейменування верстата не губило журнал."""
    group = KINDS.get(eq.kind, ("Інше", ""))[0]
    return root / ROOT_FOLDER / group / f"{_safe(name)}__e{eq.id}"


def csv_name(name: str) -> str:
    return f"Журнал {_safe(name)}.csv"


def _iso(value: Any) -> Optional[str]:
    return value.isoformat() if isinstance(value, (datetime, date)) else None


def _people(db: Session) -> dict[int, str]:
    return {u.id: (u.full_name or u.username) for u in db.scalars(select(User))}


def journal_payload(db: Session, eq: Equipment, name: str) -> dict:
    """Повний журнал для відновлення: паспорт і ВСІ версії всіх записів."""
    people = _people(db)
    entries = db.scalars(
        select(MaintenanceEntry).where(MaintenanceEntry.equipment_id == eq.id).order_by(MaintenanceEntry.id)
    ).all()
    plans = db.scalars(
        select(MaintenancePlan).where(MaintenancePlan.equipment_id == eq.id).order_by(MaintenancePlan.id)
    ).all()
    plan_titles = {p.id: p.title for p in plans}
    return {
        "format": "kuubmill-equipment-journal",
        "version": 1,
        "exported_at": datetime.now().isoformat(timespec="seconds"),
        "equipment": {
            "id": eq.id, "kind": eq.kind, "name": name, "machine_id": eq.machine_id,
            "furnace_id": eq.furnace_id, "model": eq.model, "manufacturer": eq.manufacturer,
            "serial_no": eq.serial_no, "year": eq.year, "commissioned_on": _iso(eq.commissioned_on),
            "warranty_until": _iso(eq.warranty_until), "location": eq.location,
            "status": eq.status, "tracked": eq.tracked, "note": eq.note,
        },
        "entries": [
            {
                "id": e.id, "root_id": e.root_id, "supersedes_id": e.supersedes_id,
                "kind": e.kind, "title": e.title, "description": e.description,
                "plan_id": e.plan_id, "plan": plan_titles.get(e.plan_id or 0),
                "started_at": _iso(e.started_at), "ended_at": _iso(e.ended_at),
                "downtime_min": e.downtime_min, "runtime_value": e.runtime_value,
                "runtime_unit": e.runtime_unit, "runtime_manual": e.runtime_manual,
                "performer_id": e.performer_id, "performer": people.get(e.performer_id or 0),
                "parts": parts_of(e), "state": e.state,
                "created_at": _iso(e.created_at), "created_by_id": e.created_by_id,
                "created_by": people.get(e.created_by_id or 0),
                "deleted_at": _iso(e.deleted_at), "deleted_by_id": e.deleted_by_id,
                "deleted_by": people.get(e.deleted_by_id or 0), "delete_reason": e.delete_reason,
            }
            for e in entries
        ],
        # Регламент (Ф2) — щоб відновлений журнал знав, що означав `plan_id`.
        "plans": [
            {
                "id": p.id, "title": p.title, "measure": p.measure, "interval": p.interval,
                "warn_before": p.warn_before, "instruction": p.instruction, "state": p.state,
                "active": p.active, "start_on": _iso(p.start_on),
                "confirmed_at": _iso(p.confirmed_at), "confirmed_by": people.get(p.confirmed_by_id or 0),
            }
            for p in plans
        ],
    }


CSV_HEADER = [
    "№", "Версія", "Початок", "Кінець", "Що робили", "Назва", "Пункт регламенту", "Опис", "Простій, хв",
    "Напрацювання", "Виконавець", "Запчастини", "Стан", "Записав", "Коли", "Видалено", "Причина видалення",
]


def journal_csv(db: Session, eq: Equipment) -> str:
    """Поточні версії для Excel: `;` і BOM — так кирилицю відкриває Excel у
    нашій локалі без майстра імпорту. Замінені версії — лише в journal.json."""
    people = _people(db)
    plan_titles = dict(db.execute(
        select(MaintenancePlan.id, MaintenancePlan.title).where(MaintenancePlan.equipment_id == eq.id)
    ).all())
    version_no: dict[int, int] = {}
    seen: dict[int, int] = {}
    for e in db.scalars(select(MaintenanceEntry).where(MaintenanceEntry.equipment_id == eq.id).order_by(MaintenanceEntry.id)):
        root = e.root_id or e.id
        seen[root] = seen.get(root, 0) + 1
        version_no[e.id] = seen[root]
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=";", lineterminator="\r\n")
    writer.writerow(CSV_HEADER)
    for e in reversed(current_entries(db, eq.id)):
        writer.writerow([
            e.root_id or e.id,
            version_no.get(e.id, 1),
            e.started_at.strftime("%d.%m.%Y %H:%M"),
            e.ended_at.strftime("%d.%m.%Y %H:%M") if e.ended_at else "",
            ENTRY_KINDS.get(e.kind, e.kind),
            e.title,
            plan_titles.get(e.plan_id or 0, ""),
            e.description,
            "" if e.downtime_min is None else e.downtime_min,
            runtime_text(e) + (" (вручну)" if e.runtime_manual else ""),
            people.get(e.performer_id or 0, ""),
            "; ".join(f"{p['name']} × {p['qty']}" for p in parts_of(e)),
            ENTRY_STATES.get(e.state, e.state),
            people.get(e.created_by_id or 0, ""),
            e.created_at.strftime("%d.%m.%Y %H:%M"),
            e.deleted_at.strftime("%d.%m.%Y %H:%M") if e.deleted_at else "",
            e.delete_reason,
        ])
    return "﻿" + buf.getvalue()


def _write_atomic(target: Path, data: str) -> None:
    """`.kmill-part` → перейменування: читач ніколи не бачить напівфайл."""
    part = target.with_name(target.name + ".kmill-part")
    with open(part, "w", encoding="utf-8", newline="") as fh:
        fh.write(data)
    os.replace(part, target)


@dataclass
class ExportResult:
    ok: bool
    folder: Optional[Path] = None
    error: str = ""


def journal_roots(db: Session) -> list[Path]:
    """Куди класти дубль журналу: тека дубля (Ф1) і корінь кожного ввімкненого
    сховища архіву (Ф3, бриф §6: «на ОБОХ сховищах»). Однакові шляхи — один раз."""
    from app.models import StorageTarget

    roots = [journal_root(db)]
    for storage in db.scalars(select(StorageTarget).where(StorageTarget.enabled.is_(True)).order_by(StorageTarget.id)):
        roots.append(Path(storage.path))
    seen: set[str] = set()
    out = []
    for root in roots:
        key = os.path.normcase(os.path.normpath(str(root)))
        if key not in seen:
            seen.add(key)
            out.append(root)
    return out


def _export_into(db: Session, eq: Equipment, name: str, folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    _write_atomic(folder / "journal.json",
                  json.dumps(journal_payload(db, eq, name), ensure_ascii=False, indent=2))
    # Старий CSV від попередньої назви не лишаємо поруч: два «журнали» в
    # одній теці людина не розрізнить.
    current_csv = csv_name(name)
    for stale in folder.glob("Журнал *.csv"):
        if stale.name != current_csv:
            stale.unlink(missing_ok=True)
    _write_atomic(folder / current_csv, journal_csv(db, eq))


def export_journal(db: Session, eq: Equipment) -> ExportResult:
    """Записати `journal.json` і CSV у теку обладнання — у теці дубля й у кожному
    сховищі. Не кидає: збій дубля не має скасовувати запис у базі — його видно
    в повідомленні й у лозі. Недоступне сховище не заважає записати в інші."""
    machines, furnaces = _names(db)
    name = display_name(eq, machines, furnaces)
    folders = [equipment_dir(root, eq, name) for root in journal_roots(db)]
    errors = []
    for folder in folders:
        try:
            _export_into(db, eq, name, folder)
        except OSError as exc:
            logger.warning("Обладнання: дубль журналу «%s» не записано в %s: %s", name, folder, exc)
            errors.append(f"{folder}: {exc}")
    if errors:
        return ExportResult(ok=False, folder=folders[0], error="; ".join(errors))
    return ExportResult(ok=True, folder=folders[0])


def duplicate_info(db: Session, eq: Equipment, name: str) -> dict:
    """Що лежить у теці дубля — для картки «Дублікат журналу»."""
    folder = equipment_dir(journal_root(db), eq, name)
    files = []
    for fname in ("journal.json", csv_name(name)):
        path = folder / fname
        try:
            stat = path.stat()
            files.append({"name": fname, "at": datetime.fromtimestamp(stat.st_mtime), "size": stat.st_size})
        except OSError:
            files.append({"name": fname, "at": None, "size": None})
    return {"folder": str(folder), "files": files}


def probe_dir(raw: str) -> tuple[bool, str]:
    """Перевірка запису в теку (адмін): створити теку й пробний файл."""
    root = Path(raw) if raw.strip() else DATA_DIR / "equipment"
    try:
        target = root / ROOT_FOLDER
        target.mkdir(parents=True, exist_ok=True)
        probe = target / ".kmill-write-probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        return False, str(exc)
    return True, str(target)
