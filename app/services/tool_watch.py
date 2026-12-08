"""Спостерігач за фрезами нових CORiTEC (TOOL_CHANGE_PLAN.md, етап 0, 08.12.26).

Власник: «фіксувати заміну фрези, коли на станку обнуляють лічильник». База
SmartControl тримає лише ПОТОЧНИЙ стан гнізд (`ToolPlaceTools`), історії
замін у ній немає. Тому KuubMill раз на кілька хвилин читає гнізда через
агента (лише читання, `machine_files.sql_probe`), пам'ятає останній знімок
(`MachineToolSlot`) і пише зміни, що можуть бути заміною
(`MachineToolEvent`).

Як саме виглядає скидання лічильника в базі, ще НЕ бачили. Тому тут ще
немає правила «це заміна» і нічого не йде в журнал «Обладнання»: пишемо всі
ознаки, з яких правило складемо після першого справжнього скидання.
Падіння залишку — знос, подією не є (інакше подія кожні 5 хв на кожну
фрезу, що ріже).

Верстати — за налаштуванням `tool_watch_machines` (підрядки назв через
кому); без нього лише 250i-Sec (власник: «спочатку на 250sec, потім на
інших»).
"""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any, Callable, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import log_throttle
from app.models import MachineToolEvent, MachineToolSlot
from app.services import machine_files

logger = logging.getLogger(__name__)

SETTING_KEY = "tool_watch_machines"
DEFAULT_MACHINES = ("250i-sec",)
INTERVAL_SECONDS = 300.0
# Довжина «плаває» на мікрони при кожному вимірюванні; нова фреза — на міліметри.
LENGTH_JUMP_UM = 100.0
# Залишок пишеться дробом (91.188 → 91.104 за годину); «угору» — не похибка запису.
REMAINING_UP = 0.5
LOGICAL_REFRESH_SECONDS = 24 * 3600.0


@dataclass(frozen=True)
class Slot:
    place: int
    sc_row_id: Optional[int]
    tool_id: Optional[int]
    tool_names: str
    condition: Optional[int]
    service_life: Optional[float]
    remaining: Optional[float]
    length_um: Optional[float]


def _rows(data: dict[str, Any]) -> list[dict[str, Any]]:
    cols = data.get("columns") or []
    out = []
    for row in data.get("rows") or []:
        if isinstance(row, list):
            out.append({str(c): row[i] if i < len(row) else None for i, c in enumerate(cols)})
    return out


def _num(value: Any) -> Optional[float]:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _int(value: Any) -> Optional[int]:
    number = _num(value)
    return int(number) if number is not None else None


def _all_rows(target: Any, table: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    offset = 0
    for _page in range(10):
        data = machine_files.sql_probe(
            target, "rows", table=table, limit=machine_files.SQL_MAX_ROWS, offset=offset
        )
        rows.extend(_rows(data))
        nxt = data.get("next_offset")
        if not isinstance(nxt, int) or nxt <= offset:
            break
        offset = nxt
    return rows


# machine_id → (коли читали, ToolId → «T13/T14»)
_logical_cache: dict[int, tuple[float, dict[int, str]]] = {}


def _logical_names(machine_id: int, target: Any, now_ts: float) -> dict[int, str]:
    cached = _logical_cache.get(machine_id)
    if cached and now_ts - cached[0] < LOGICAL_REFRESH_SECONDS:
        return cached[1]
    names: dict[int, list[str]] = {}
    for row in _all_rows(target, "LogicalTools"):
        tool_id, name = _int(row.get("ToolId")), str(row.get("Name") or "").strip()
        if tool_id is not None and name and name not in names.setdefault(tool_id, []):
            names[tool_id].append(name)
    result = {k: "/".join(sorted(v, key=lambda n: (len(n), n)))[:80] for k, v in names.items()}
    _logical_cache[machine_id] = (now_ts, result)
    return result


def parse_slots(places: list[dict[str, Any]], tools: list[dict[str, Any]],
                names: dict[int, str]) -> dict[int, Slot]:
    """Гнізда з рядків `ToolPlaces` і `ToolPlaceTools`. Гніздо без фрези —
    `Slot` з порожніми полями (спорожніле гніздо теж подія)."""
    place_of = {}
    for row in places:
        row_id, place = _int(row.get("Id")), _int(row.get("Place"))
        if row_id is not None and place is not None:
            place_of[row_id] = place
    slots = {p: Slot(p, None, None, "", None, None, None, None) for p in place_of.values()}
    for row in tools:
        place = place_of.get(_int(row.get("ToolPlace_Id")) or -1)
        if place is None:
            continue
        tool_id = _int(row.get("ToolId"))
        slots[place] = Slot(
            place=place,
            sc_row_id=_int(row.get("Id")),
            tool_id=tool_id,
            tool_names=names.get(tool_id, "") if tool_id is not None else "",
            condition=_int(row.get("Condition")),
            service_life=_num(row.get("ServiceLife")),
            remaining=_num(row.get("ServiceLifeRemaining")),
            length_um=_num(row.get("LengthCurrent")),
        )
    return slots


def fetch_slots(machine_id: int, target: Any, now_ts: float) -> dict[int, Slot]:
    names = _logical_names(machine_id, target, now_ts)
    return parse_slots(_all_rows(target, "ToolPlaces"), _all_rows(target, "ToolPlaceTools"), names)


def signs(before: Slot, after: Slot) -> list[str]:
    """Ознаки можливої заміни між двома знімками гнізда. Порожньо — нічого
    вартого уваги (знос, дрібна зміна довжини)."""
    out: list[str] = []
    if before.sc_row_id is None and after.sc_row_id is not None:
        return ["filled"]
    if before.sc_row_id is not None and after.sc_row_id is None:
        return ["emptied"]
    if before.sc_row_id != after.sc_row_id:
        out.append("new_row")
    if before.tool_id != after.tool_id:
        out.append("tool")
    if (before.remaining is not None and after.remaining is not None
            and after.remaining - before.remaining >= REMAINING_UP):
        out.append("remaining_up")
    if before.service_life != after.service_life:
        out.append("service_life")
    if (before.length_um is not None and after.length_um is not None
            and abs(after.length_um - before.length_um) >= LENGTH_JUMP_UM):
        out.append("length")
    if before.condition != after.condition:
        out.append("condition")
    return out


def _slot_of(row: MachineToolSlot) -> Slot:
    return Slot(row.place, row.sc_row_id, row.tool_id, row.tool_names or "", row.condition,
                row.service_life, row.remaining, row.length_um)


def _dump(slot: Slot) -> str:
    return json.dumps(asdict(slot), ensure_ascii=False)


def observe(db: Session, machine_id: int, slots: dict[int, Slot], now: datetime) -> list[MachineToolEvent]:
    """Порівняти знімок із попереднім, записати події й новий стан.

    Перший знімок верстата — точка відліку (`baseline`), не заміна: інакше
    кожна фреза при першому запуску «щойно замінена»."""
    known = {row.place: row for row in db.scalars(
        select(MachineToolSlot).where(MachineToolSlot.machine_id == machine_id))}
    first = not known
    events: list[MachineToolEvent] = []
    for place, slot in sorted(slots.items()):
        row = known.get(place)
        if row is None:
            kind = "baseline" if first else "new_place"
            events.append(MachineToolEvent(machine_id=machine_id, place=place, kind=kind, at=now,
                                           before_json="", after_json=_dump(slot)))
            db.add(MachineToolSlot(machine_id=machine_id, place=place, seen_at=now, **_fields(slot)))
            continue
        found = signs(_slot_of(row), slot)
        if found:
            events.append(MachineToolEvent(
                machine_id=machine_id, place=place, kind=",".join(found), at=now,
                prev_seen_at=row.seen_at, before_json=_dump(_slot_of(row)), after_json=_dump(slot)))
        for key, value in _fields(slot).items():
            setattr(row, key, value)
        row.seen_at = now
    for event in events:
        db.add(event)
    db.commit()
    return events


def _fields(slot: Slot) -> dict[str, Any]:
    data = asdict(slot)
    data.pop("place")
    return data


def watched(db: Session, machines: list[Any]) -> list[Any]:
    from app.settings_store import get_setting

    raw = get_setting(db, SETTING_KEY)
    wanted = [w.strip().lower() for w in (raw.split(",") if raw else DEFAULT_MACHINES) if w.strip()]
    return [m for m in machines if m.enabled and any(w in m.name.lower() for w in wanted)]


def run_once(session_factory: Callable[[], Session], *, now: Optional[datetime] = None,
             now_ts: Optional[float] = None) -> int:
    """Один прохід по верстатах під наглядом. Повертає кількість подій.

    Агент мовчить, старий чи база не пускає — тихо пропускаємо (у лог раз на
    годину на верстат): знімок наступного проходу покаже різницю сам."""
    import time

    from app.services.machines import list_machines, target_of

    total = 0
    with session_factory() as db:
        machines = watched(db, list_machines(db))
        jobs = [(m.id, m.name, target_of(m)) for m in machines]
    for machine_id, name, target in jobs:
        if not getattr(target, "is_agent", False):
            continue
        try:
            slots = fetch_slots(machine_id, target, now_ts if now_ts is not None else time.time())
        except machine_files.AgentError as exc:
            skipped = log_throttle.due(f"tool_watch:{machine_id}")
            if skipped is not None:
                logger.info("Фрези %s: знімок не взято — %s (пропущено %d)", name, exc, skipped)
            continue
        if not slots:
            continue
        log_throttle.clear(f"tool_watch:{machine_id}")
        with session_factory() as db:
            events = observe(db, machine_id, slots, now or datetime.now())
        for event in events:
            if event.kind != "baseline":
                logger.info("Фрези %s: гніздо %s — %s", name, event.place, event.kind)
        total += len(events)
    return total
