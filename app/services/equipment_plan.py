"""Регламент ТО обладнання (EQUIPMENT_BRIEF.md §4.3, §11, етап Ф2).

* **Чернетки.** Регламентів виробника в цеху немає (власник 01.12.26). KuubMill
  дає стартові пункти на тип обладнання (`STARTERS`) лише як чернетку: вона
  видна, але НЕ нагадує, доки адмін розділу не підтвердить її (часто — після
  правки інтервалу).
* **Строк.** Мірило пункту — календар або лічильник телеметрії
  (`equipment_runtime`). Відлік — від найсвіжішого живого запису журналу з цим
  пунктом; без такого — від «відлік від» пункту або від підтвердження.
  «≈ дата» для лічильників — з темпу останніх двох тижнів.
* **«✓ Виконано»** — один клік = готовий запис журналу «Планове ТО» з цим
  пунктом, датою, виконавцем і знімком лічильника; деталі дописуються потім
  (правило §2 CLAUDE.md: без підтверджень).
* **Нагадування лише в CRM** (рішення власника): бейдж на рейці й банер на
  сторінці — `attention`.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Equipment, MaintenanceEntry, MaintenancePlan, User
from app.services import equipment as eqs
from app.services import equipment_runtime as rt

MEASURES: dict[str, str] = {"days": "днів", "h": "год", "cycles": "циклів", "layers": "шарів"}
MEASURE_NAMES: dict[str, str] = {
    "days": "за календарем", "h": "години фрезерування", "cycles": "цикли печі", "layers": "шари друку",
}
DRAFT = "draft"
CONFIRMED = "confirmed"

# Стартові пункти — ЧЕРНЕТКА, не регламент виробника. Кожен:
# (назва, мірило, інтервал, попередити за, інтервал у днях без телеметрії, попередити за днів).
STARTERS: dict[str, list[tuple[str, str, float, float, float, float]]] = {
    "mill": [
        ("Чистка робочої камери", "days", 7, 1, 7, 1),
        ("Чистка цанги й конуса шпинделя", "h", 60, 10, 14, 2),
        ("Перевірка тиску повітря й водовідділювача", "days", 30, 5, 30, 5),
        ("Чистка/заміна фільтра пилососа", "days", 30, 5, 30, 5),
        ("Калібрування", "days", 90, 10, 90, 10),
    ],
    "furnace": [
        ("Чистка камери й лотків", "cycles", 50, 5, 30, 5),
        ("Огляд нагрівачів і ізоляції", "cycles", 200, 20, 90, 10),
        ("Калібрування температури", "days", 180, 14, 180, 14),
    ],
    "slm": [
        ("Чистка камери й рециркуляції порошку", "days", 14, 2, 14, 2),
        ("Огляд і заміна ракеля", "layers", 30000, 3000, 30, 5),
        ("Заміна фільтра", "days", 90, 10, 90, 10),
        ("Калібрування лазера", "days", 180, 14, 180, 14),
    ],
}


class PlanError(ValueError):
    """Помилка вводу пункту — текст для людини."""


def allowed_measures(eq: Equipment) -> dict[str, str]:
    unit = rt.telemetry_unit(eq)
    out = {"days": MEASURE_NAMES["days"]}
    if unit:
        out[unit] = MEASURE_NAMES[unit]
    return out


def plans_of(db: Session, equipment_id: int, *, active: Optional[bool] = True) -> list[MaintenancePlan]:
    query = select(MaintenancePlan).where(MaintenancePlan.equipment_id == equipment_id)
    if active is not None:
        query = query.where(MaintenancePlan.active.is_(active))
    return list(db.scalars(query.order_by(MaintenancePlan.sort_order, MaintenancePlan.id)))


def add_starters(db: Session, eq: Equipment, user: Any, now: Optional[datetime] = None) -> int:
    """Стартові пункти чернеткою — лише коли пунктів у обладнання ще немає."""
    if plans_of(db, eq.id, active=None):
        return 0
    now = now or datetime.now()
    allowed = allowed_measures(eq)
    count = 0
    for order, (title, measure, interval, warn, days, warn_days) in enumerate(STARTERS.get(eq.kind, [])):
        if measure not in allowed:
            measure, interval, warn = "days", days, warn_days
        db.add(MaintenancePlan(
            equipment_id=eq.id, title=title, measure=measure, interval=interval, warn_before=warn,
            state=DRAFT, active=True, sort_order=order, created_at=now,
            created_by_id=getattr(user, "id", None),
        ))
        count += 1
    db.flush()
    return count


def _number(raw: str, label: str, *, allow_zero: bool) -> float:
    raw = (raw or "").strip().replace(",", ".").replace(" ", "")
    if not raw:
        if allow_zero:
            return 0.0
        raise PlanError(f"{label} — вкажіть число.")
    try:
        value = float(raw)
    except ValueError:
        raise PlanError(f"{label} — число.") from None
    if value < 0 or (value == 0 and not allow_zero) or not math.isfinite(value):
        raise PlanError(f"{label} — більше нуля.")
    return value


def plan_input(form: dict[str, str], eq: Equipment) -> dict:
    title = (form.get("title") or "").strip()[:200]
    if not title:
        raise PlanError("Назва пункту порожня.")
    measure = form.get("measure") or "days"
    if measure not in allowed_measures(eq):
        raise PlanError("Це мірило для цього обладнання недоступне — телеметрії немає.")
    interval = _number(form.get("interval", ""), "Інтервал", allow_zero=False)
    warn = _number(form.get("warn_before", ""), "Попередити за", allow_zero=True)
    if warn >= interval:
        raise PlanError("«Попередити за» має бути менше за інтервал.")
    start_raw = (form.get("start_on") or "").strip()
    start_on: Optional[date] = None
    if start_raw:
        try:
            start_on = date.fromisoformat(start_raw)
        except ValueError:
            raise PlanError(f"Відлік від: дата «{start_raw}» не читається.") from None
    return {
        "title": title, "measure": measure, "interval": interval, "warn_before": warn,
        "instruction": (form.get("instruction") or "").strip()[:4000], "start_on": start_on,
    }


def create_plan(db: Session, eq: Equipment, data: dict, user: Any, now: Optional[datetime] = None) -> MaintenancePlan:
    """Пункт, доданий адміном руками, — одразу підтверджений: він сам його й склав."""
    now = now or datetime.now()
    top = db.scalar(select(func.max(MaintenancePlan.sort_order)).where(MaintenancePlan.equipment_id == eq.id))
    plan = MaintenancePlan(
        equipment_id=eq.id, state=CONFIRMED, active=True, sort_order=(top or 0) + 1,
        created_at=now, created_by_id=getattr(user, "id", None),
        confirmed_at=now, confirmed_by_id=getattr(user, "id", None), **data,
    )
    db.add(plan)
    db.flush()
    return plan


def update_plan(db: Session, plan: MaintenancePlan, data: dict, user: Any, now: Optional[datetime] = None) -> None:
    for key, value in data.items():
        setattr(plan, key, value)
    plan.updated_at = now or datetime.now()
    plan.updated_by_id = getattr(user, "id", None)


def confirm(plan: MaintenancePlan, user: Any, now: Optional[datetime] = None) -> bool:
    if plan.state == CONFIRMED:
        return False
    now = now or datetime.now()
    plan.state = CONFIRMED
    plan.confirmed_at = now
    plan.confirmed_by_id = getattr(user, "id", None)
    plan.updated_at = now
    plan.updated_by_id = getattr(user, "id", None)
    return True


def set_active(plan: MaintenancePlan, active: bool, user: Any, now: Optional[datetime] = None) -> None:
    plan.active = active
    plan.updated_at = now or datetime.now()
    plan.updated_by_id = getattr(user, "id", None)


# ── Строк пункту ────────────────────────────────────────────────────────────


def last_done(db: Session, plan_id: int) -> Optional[MaintenanceEntry]:
    """Найсвіжіший живий (поточна версія, не видалений) запис із пунктом."""
    rows = db.scalars(
        select(MaintenanceEntry).where(
            MaintenanceEntry.plan_id == plan_id, eqs._current_clause(),
            MaintenanceEntry.deleted_at.is_(None),
        )
    ).all()
    return max(rows, key=lambda e: e.ended_at or e.started_at, default=None)


def anchor_of(plan: MaintenancePlan, done: Optional[MaintenanceEntry]) -> datetime:
    if done is not None:
        return done.ended_at or done.started_at
    if plan.start_on is not None:
        return datetime.combine(plan.start_on, datetime.min.time())
    return plan.confirmed_at or plan.created_at


@dataclass
class PlanStatus:
    plan: MaintenancePlan
    tone: str                  # ok / soon / over / draft / nodata
    used: Optional[float]
    remaining: Optional[float]
    ratio: float               # 0..1 для смужки
    due: Optional[date]        # дата строку (для лічильника — «≈» з темпу)
    due_estimated: bool
    label: str
    done: Optional[MaintenanceEntry]
    anchor: datetime
    due_text: str = ""         # «05.12» або «03.01.28», якщо строк в іншому році


def _fmt(value: float, measure: str) -> str:
    if measure == "h":
        shown = f"{value:.0f}" if value >= 10 else f"{value:.1f}".rstrip("0").rstrip(".").replace(".", ",")
    else:
        shown = f"{math.ceil(value) if value > 0 else math.floor(value):,}".replace(",", " ")
    return f"{shown} {MEASURES[measure]}"


def status_of(db: Session, plan: MaintenancePlan, eq: Equipment, now: Optional[datetime] = None) -> PlanStatus:
    now = now or datetime.now()
    done = last_done(db, plan.id)
    anchor = anchor_of(plan, done)
    measure = plan.measure if plan.measure in MEASURES else "days"
    pace: Optional[float] = None
    if measure == "days":
        used: Optional[float] = max((now - anchor).total_seconds() / 86400, 0.0)
    else:
        counter = rt.counter(db, eq, now) if rt.telemetry_unit(eq) == measure else None
        if counter is None or not counter.known:
            used = None
        else:
            used = rt.used_since(db, eq, measure, anchor)
            pace = counter.pace
    if used is None:
        return PlanStatus(plan, "nodata" if plan.state == CONFIRMED else "draft", None, None, 0.0, None, False,
                          "лічильника ще немає — телеметрія не дала даних", done, anchor)
    remaining = plan.interval - used
    ratio = min(max(used / plan.interval, 0.0), 1.0) if plan.interval else 1.0
    if measure == "days":
        due: Optional[date] = (anchor + timedelta(days=plan.interval)).date()
        estimated = False
    elif pace and pace > 0:
        due = (now + timedelta(days=max(remaining, 0) / pace)).date() if remaining > 0 else now.date()
        estimated = True
    else:
        due, estimated = None, True
    if plan.state != CONFIRMED:
        tone = "draft"
    elif remaining <= 0:
        tone = "over"
    elif remaining <= plan.warn_before:
        tone = "soon"
    else:
        tone = "ok"
    if remaining <= 0:
        label = f"прострочено на {_fmt(-remaining, measure)}" if remaining < 0 else "строк сьогодні"
    else:
        label = f"лишилось {_fmt(remaining, measure)}"
    due_text = ""
    if due is not None:
        due_text = due.strftime("%d.%m" if due.year == now.year else "%d.%m.%y")
    if due is not None and remaining > 0:
        label += f" · {'≈ ' if estimated else ''}{due_text}"
    elif due is None and remaining > 0 and measure != "days":
        label += " · темпу ще немає"
    return PlanStatus(plan, tone, used, remaining, ratio, due, estimated, label, done, anchor, due_text)


_TONE_RANK = {"over": 0, "soon": 1, "ok": 2, "nodata": 3, "draft": 4}


def statuses(db: Session, eq: Equipment, now: Optional[datetime] = None) -> list[PlanStatus]:
    return [status_of(db, p, eq, now) for p in plans_of(db, eq.id)]


def next_due(items: list[PlanStatus]) -> Optional[PlanStatus]:
    """Найближчий строк серед підтверджених: спершу прострочені, далі за часткою."""
    live = [s for s in items if s.tone in ("over", "soon", "ok")]
    return min(live, key=lambda s: (_TONE_RANK[s.tone], -s.ratio), default=None)


def attention(db: Session, now: Optional[datetime] = None) -> dict[int, str]:
    """{id обладнання: "over" | "soon"} — те, що нагадує (бейдж, банер, мітка).

    Лише облікове (`tracked`), не списане, лише підтверджені пункти."""
    now = now or datetime.now()
    out: dict[int, str] = {}
    plan_eq = set(db.scalars(
        select(MaintenancePlan.equipment_id).where(
            MaintenancePlan.active.is_(True), MaintenancePlan.state == CONFIRMED)
    ))
    if not plan_eq:
        return out
    for eq in db.scalars(select(Equipment).where(Equipment.id.in_(plan_eq))):
        if not eq.tracked or eq.status == "retired":
            continue
        tones = {s.tone for s in statuses(db, eq, now)}
        if "over" in tones:
            out[eq.id] = "over"
        elif "soon" in tones:
            out[eq.id] = "soon"
    return out


def attention_rows(db: Session, now: Optional[datetime] = None) -> list[dict]:
    """Банер: кожен пункт, що нагадує, з назвою обладнання."""
    now = now or datetime.now()
    machines, furnaces = eqs._names(db)
    found: list[tuple[Equipment, PlanStatus]] = []
    for eq_id in attention(db, now):
        eq = db.get(Equipment, eq_id)
        if eq is None:
            continue
        found.extend((eq, s) for s in statuses(db, eq, now) if s.tone in ("over", "soon"))
    found.sort(key=lambda pair: (_TONE_RANK[pair[1].tone], -pair[1].ratio))
    return [{"eq": eq, "name": eqs.display_name(eq, machines, furnaces), "status": s} for eq, s in found]


# ── «✓ Виконано» ────────────────────────────────────────────────────────────


def mark_done(db: Session, plan: MaintenancePlan, eq: Equipment, user: Any,
              now: Optional[datetime] = None) -> MaintenanceEntry:
    """Один клік = запис «Планове ТО» з пунктом, часом, виконавцем і лічильником."""
    if plan.equipment_id != eq.id:
        raise PlanError("Пункт не цього обладнання.")
    now = (now or datetime.now()).replace(second=0, microsecond=0)
    snap = rt.snapshot(db, eq, now)
    data = eqs.EntryInput(
        kind="planned", title=plan.title[:200], description="", started_at=now, ended_at=None,
        downtime_min=None, runtime_value=snap[0] if snap else None,
        runtime_unit=snap[1] if snap else "", performer_id=getattr(user, "id", None),
        plan_id=plan.id, runtime_manual=False,
    )
    return eqs.add_entry(db, eq, data, user)


def performer_name(db: Session, entry: Optional[MaintenanceEntry]) -> str:
    if entry is None or entry.performer_id is None:
        return ""
    person = db.get(User, entry.performer_id)
    return (person.full_name or person.username) if person else ""
