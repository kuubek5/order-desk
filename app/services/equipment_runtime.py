"""Напрацювання обладнання з телеметрії (EQUIPMENT_BRIEF.md §2 п.7, §8, етап Ф2).

Одне джерело правди для лічильників ТО — покази, які KuubMill і так пише:

* **фрезерний** — години, коли верстат фрезерував: між двома сусідніми
  показами (`MachineReading`), з яких перший — програма з відсотком нижче
  100 %. Пауза в показах довша за `GAP` — розрив (KuubMill чи ПК лежали),
  такий проміжок не рахується: краще недорахувати, ніж вигадати;
* **піч** — цикли: перехід у RUN після WAIT (`FurnaceReading`). Невідомий
  статус («?») цикл не рве й не починає (як `shop_history.furnace_cycles`);
* **SLM (SISMA)** — шари: прирости номера шару між показами. Спад номера =
  новий друк. Стрибок понад `LAYER_STEP_MAX` за один крок не рахується —
  хибне читання гірше за недорахований шар.

Покази живуть 30 днів, тому воркер згортає їх у `EquipmentRuntimeDay` (день ×
мірило, з розкладом по годинах). День, старший за вчора, вже не
перераховується: після прибирання показів перерахунок дав би нуль.

Верстат, на екрані якого відсоток не читається (VNC без агента), дає дні з
`known=False`: «не знаємо», а не «нуль годин».
"""

from __future__ import annotations

import json
import logging
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Iterable, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Equipment, EquipmentRuntimeDay, Furnace, FurnaceReading, Machine, MachineReading

logger = logging.getLogger(__name__)

# Покази пишуться на зміну або раз на хвилину («я живий»): довша пауза — розрив.
GAP = timedelta(minutes=10)
DONE_PERCENT = 100
LAYER_STEP_MAX = 300
# Скільки днів назад добирати порожні дні: менше за 30-денне зберігання показів,
# щоб найстаріший день не попав під прибирання посеред проходу.
BACKFILL_DAYS = 28
# Сьогодні й учора перераховуються щоразу (покази вчорашнього вечора могли
# дописатись уже після півночі).
RECOMPUTE_DAYS = 2
PACE_DAYS = 14


def telemetry_unit(eq: Equipment) -> Optional[str]:
    """Мірило, яке дає телеметрія цього обладнання; None — лише календар."""
    if eq.kind == "furnace":
        return "cycles" if eq.furnace_id else None
    if eq.machine_id:
        return "layers" if eq.kind == "slm" else "h"
    return None


def machine_keys(machine: Machine, machines: Iterable[Machine]) -> list[str]:
    """Ключі, під якими пишуться покази верстата (як у `shop_history`):
    агентні — `адреса-порт`; гола адреса — покази до переходу на агента, якщо
    вона не належить іншому верстату."""
    from app.services.machines import DEFAULT_PORT

    keys = [machine.host if machine.port == DEFAULT_PORT else f"{machine.host}-{machine.port}"]
    if not any(o.id != machine.id and o.host == machine.host and o.port == DEFAULT_PORT for o in machines):
        if machine.host not in keys:
            keys.append(machine.host)
    return keys


@dataclass
class Tally:
    """Внесок по днях: 24 години кожного дня і чи було мірило в показах."""

    hours: dict[date, list[float]]
    known: dict[date, bool]
    seen: set[date]

    @classmethod
    def empty(cls) -> "Tally":
        return cls(hours=defaultdict(lambda: [0.0] * 24), known={}, seen=set())

    def add(self, at: datetime, amount: float) -> None:
        self.hours[at.date()][at.hour] += amount


def tally_mill(rows: Iterable[tuple]) -> Tally:
    """`rows` — (час, відсоток, назва програми, помилка), за часом."""
    out = Tally.empty()
    prev: Optional[tuple] = None
    for row in rows:
        at, pct, iso, err = row
        out.seen.add(at.date())
        if pct is not None and not err:
            out.known[at.date()] = True
        else:
            out.known.setdefault(at.date(), False)
        if prev is not None:
            p_at, p_pct, p_iso, p_err = prev
            running = (not p_err) and p_iso and p_pct is not None and p_pct < DONE_PERCENT
            step = at - p_at
            if running and timedelta(0) < step <= GAP:
                out.add(p_at, step.total_seconds() / 3600)
        prev = row
    return out


def tally_furnace(rows: Iterable[tuple]) -> Tally:
    """`rows` — (час, статус, помилка), за часом. Цикл = перехід у RUN."""
    from app.furnace_ocr import STATUS_RUN, STATUS_WAIT

    out = Tally.empty()
    state: Optional[str] = None
    for at, status, err in rows:
        out.seen.add(at.date())
        if err or status not in (STATUS_RUN, STATUS_WAIT):
            out.known.setdefault(at.date(), False)
            continue
        out.known[at.date()] = True
        if status == STATUS_RUN and state == STATUS_WAIT:
            out.add(at, 1.0)
        state = status
    return out


def tally_layers(rows: Iterable[tuple]) -> Tally:
    """`rows` — (час, шар, помилка), за часом."""
    out = Tally.empty()
    prev: Optional[int] = None
    for at, layer, err in rows:
        out.seen.add(at.date())
        if err or layer is None:
            out.known.setdefault(at.date(), False)
            continue
        out.known[at.date()] = True
        if prev is not None:
            step = layer - prev
            if 0 < step <= LAYER_STEP_MAX:
                out.add(at, float(step))
            elif step < 0 and layer <= LAYER_STEP_MAX:
                # Новий друк: шари від початку.
                out.add(at, float(layer))
        prev = layer
    return out


def _tally(db: Session, eq: Equipment, unit: str, since: datetime,
           machines: list[Machine], furnaces: dict[int, Furnace]) -> Optional[Tally]:
    if unit == "cycles":
        furnace = furnaces.get(eq.furnace_id or 0)
        if furnace is None:
            return None
        return tally_furnace(db.execute(
            select(FurnaceReading.captured_at, FurnaceReading.status, FurnaceReading.error)
            .where(FurnaceReading.host == furnace.host, FurnaceReading.captured_at >= since)
            .order_by(FurnaceReading.captured_at)
        ).all())
    machine = next((m for m in machines if m.id == eq.machine_id), None)
    if machine is None:
        return None
    keys = machine_keys(machine, machines)
    if unit == "layers":
        return tally_layers(db.execute(
            select(MachineReading.captured_at, MachineReading.layer, MachineReading.error)
            .where(MachineReading.host.in_(keys), MachineReading.captured_at >= since)
            .order_by(MachineReading.captured_at)
        ).all())
    return tally_mill(db.execute(
        select(MachineReading.captured_at, MachineReading.percent, MachineReading.iso_name,
               MachineReading.error)
        .where(MachineReading.host.in_(keys), MachineReading.captured_at >= since)
        .order_by(MachineReading.captured_at)
    ).all())


def refresh(db: Session, now: Optional[datetime] = None) -> int:
    """Згорнути свіжі покази в денні рядки. Повертає, скільки днів записано."""
    now = now or datetime.now()
    today = now.date()
    machines = list(db.scalars(select(Machine)))
    furnaces = {f.id: f for f in db.scalars(select(Furnace))}
    written = 0
    for eq in db.scalars(select(Equipment).order_by(Equipment.id)):
        unit = telemetry_unit(eq)
        if unit is None:
            continue
        stored = {
            row.day: row for row in db.scalars(
                select(EquipmentRuntimeDay).where(
                    EquipmentRuntimeDay.equipment_id == eq.id, EquipmentRuntimeDay.unit == unit,
                    EquipmentRuntimeDay.day >= today - timedelta(days=BACKFILL_DAYS),
                )
            )
        }
        todo = [
            today - timedelta(days=back) for back in range(BACKFILL_DAYS, -1, -1)
            if back < RECOMPUTE_DAYS or (today - timedelta(days=back)) not in stored
        ]
        if not todo:
            continue
        # Добу раніше — щоб знати стан на початок першого дня (піч уже в RUN?).
        since = datetime.combine(todo[0], datetime.min.time()) - timedelta(days=1)
        tally = _tally(db, eq, unit, since, machines, furnaces)
        if tally is None:
            continue
        for day in todo:
            hours = [round(v, 4) for v in tally.hours.get(day, [0.0] * 24)]
            row = stored.get(day)
            if row is None:
                row = EquipmentRuntimeDay(equipment_id=eq.id, day=day, unit=unit)
                db.add(row)
            row.value = round(sum(hours), 4)
            row.hours_json = json.dumps(hours)
            row.known = bool(tally.known.get(day, False))
            row.computed_at = now
            written += 1
    db.commit()
    return written


# ── Читання лічильників ─────────────────────────────────────────────────────


@dataclass
class Counter:
    unit: str
    total: float
    since_day: Optional[date]   # перший день, з якого KuubMill рахує
    known: bool                 # хоч один день із мірилом у показах
    pace: Optional[float]       # у середньому за день, останні PACE_DAYS


def _rows(db: Session, eq_id: int, unit: str, since_day: Optional[date] = None) -> list[EquipmentRuntimeDay]:
    query = select(EquipmentRuntimeDay).where(
        EquipmentRuntimeDay.equipment_id == eq_id, EquipmentRuntimeDay.unit == unit)
    if since_day is not None:
        query = query.where(EquipmentRuntimeDay.day >= since_day)
    return list(db.scalars(query.order_by(EquipmentRuntimeDay.day)))


def _hours(row: EquipmentRuntimeDay) -> list[float]:
    try:
        raw = json.loads(row.hours_json or "[]")
    except ValueError:
        raw = []
    if not isinstance(raw, list) or len(raw) != 24:
        return [0.0] * 23 + [float(row.value or 0)]
    return [float(v or 0) for v in raw]


def counter(db: Session, eq: Equipment, now: Optional[datetime] = None) -> Optional[Counter]:
    """Загальний лічильник обладнання; None — телеметрії немає (Limu)."""
    unit = telemetry_unit(eq)
    if unit is None:
        return None
    now = now or datetime.now()
    rows = _rows(db, eq.id, unit)
    known_rows = [r for r in rows if r.known]
    recent_from = now.date() - timedelta(days=PACE_DAYS - 1)
    recent = [r for r in rows if r.day >= recent_from]
    pace = (sum(r.value for r in recent) / PACE_DAYS) if any(r.known for r in recent) else None
    return Counter(
        unit=unit,
        total=sum(r.value for r in rows),
        since_day=known_rows[0].day if known_rows else None,
        known=bool(known_rows),
        pace=pace,
    )


def used_since(db: Session, eq: Equipment, unit: str, since: datetime) -> float:
    """Скільки набігло від `since`: дні після нього цілком, день `since` — з
    години запису (поточна година — пропорційно хвилинам)."""
    total = 0.0
    for row in _rows(db, eq.id, unit, since.date()):
        if row.day > since.date():
            total += row.value
            continue
        hours = _hours(row)
        total += sum(hours[since.hour + 1:]) + hours[since.hour] * (1 - since.minute / 60)
    return total


def snapshot(db: Session, eq: Equipment, now: Optional[datetime] = None) -> Optional[tuple[float, str]]:
    """(значення, мірило) для запису журналу — загальний лічильник зараз."""
    c = counter(db, eq, now)
    if c is None or not c.known:
        return None
    value = round(c.total, 1) if c.unit == "h" else float(round(c.total))
    return value, c.unit
