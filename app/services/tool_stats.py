"""Статистика замін фрез — варіант A макета `design/tools-stats-variants.html`
(обраний власником 08.12.26): «скільки живе фреза» й «витрата по місяцях».

Ресурс — години на лічильнику перед скиданням. Кожна заміна — точка; смуга —
звичайний ресурс (10–90 % замін), риска — медіана. Рання заміна — менше
половини медіани (поломка, брак). Витрата — скільки фрез кожного типу пішло
за місяць, останні 24 місяці.

Титан у старих рядках таблиці записано хвилинами (числа 400–990 проти 8–20
на 350t; таблиця й зветься «кол-во пройденных минут»). `units="min"` (типово)
рахує титан понад `TI_MINUTES_ABOVE` хвилинами, `units="raw"` — як записано.
Журнал (`ToolChange.hours`) не змінюється — лише показ.

Тим самим зібраним видом користуються екран CRM і сторінка керівниці на
табло 8010 (`furnace_board`), тож числа там і тут не можуть розійтись.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import ToolChange, ToolKind
from app.services.tool_changes import _fmt_hours

TI_MINUTES_ABOVE = 200.0
EARLY_SHARE = 0.5
MONTHS = 24
SERIES = 8                      # кольорів серій у CSS (`fr-k0…fr-k7`)
UNITS = ("min", "raw")
PERIODS = {"365": 365, "all": None}
_MONTH_NAMES = ("січ", "лют", "бер", "кві", "тра", "чер", "лип", "сер", "вер", "жов", "лис", "гру")


def is_titanium(kind: ToolKind) -> bool:
    return "титан" in (kind.material or "").lower() or kind.name.lower().startswith("титан")


def shown_hours(kind: ToolKind, hours: float, units: str) -> float:
    if units == "min" and is_titanium(kind) and hours > TI_MINUTES_ABOVE:
        return hours / 60
    return hours


def _quantile(values: list[float], p: float) -> float:
    i = (len(values) - 1) * p
    lo, hi = int(i), min(int(i) + 1, len(values) - 1)
    return values[lo] + (values[hi] - values[lo]) * (i - lo)


@dataclass
class Point:
    hours: float
    left: float                 # % ширини смуги
    early: bool
    title: str


@dataclass
class KindResource:
    kind: ToolKind
    series: int
    count: int = 0
    median: float = 0.0
    p10: float = 0.0
    p90: float = 0.0
    early: int = 0
    scale: float = 1.0          # верх осі, год
    points: list[Point] = field(default_factory=list)
    machines: list[tuple[str, int, float]] = field(default_factory=list)
    converted: int = 0          # скільки значень перераховано з хвилин

    def pct(self, hours: float) -> float:
        return round(min(hours / self.scale, 1.0) * 100, 2)

    @property
    def axis(self) -> list[tuple[float, int]]:
        return [(t * 100, round(self.scale * t)) for t in (0, .25, .5, .75, 1)]


OTHER = SERIES - 1               # сірий — «інші»


def _window_start(today: date, months: int) -> datetime:
    y, m = today.year, today.month - (months - 1)
    while m < 1:
        y, m = y - 1, m + 12
    return datetime(y, m, 1)


def series_map(db: Session, *, today: date, months: int = MONTHS) -> dict[int, int]:
    """Колір типу: 7 найчастіших за вікно графіка — свої, решта — сірий «інші».
    Одна мапа для блоків ресурсу й графіка витрати, щоб колір означав одне."""
    counts: dict[int, int] = defaultdict(int)
    for kind_id in db.scalars(select(ToolChange.kind_id).where(
            ToolChange.deleted_at.is_(None), ToolChange.pending.is_(False), ToolChange.kind_id.is_not(None),
            ToolChange.changed_at >= _window_start(today, months))):
        if kind_id is not None:
            counts[kind_id] += 1
    ranked = sorted(counts, key=lambda k: (-counts[k], k))
    return {kind_id: i for i, kind_id in enumerate(ranked[:OTHER])}


def _machine_name(row: ToolChange) -> str:
    return row.machine.name if row.machine else (row.machine_label or "").strip()


def resource(db: Session, *, period: str = "all", units: str = "min",
             today: Optional[date] = None) -> list[KindResource]:
    units = units if units in UNITS else "min"
    today = today or datetime.now().date()
    days = PERIODS.get(period)
    query = select(ToolChange).where(ToolChange.deleted_at.is_(None), ToolChange.pending.is_(False),
                                     ToolChange.kind_id.is_not(None), ToolChange.hours.is_not(None))
    if days:
        query = query.where(ToolChange.changed_at >= datetime.combine(today - timedelta(days=days), datetime.min.time()))
    kinds = list(db.scalars(select(ToolKind).order_by(ToolKind.sort_order, ToolKind.id)))
    colors = series_map(db, today=today)
    series = {k.id: colors.get(k.id, OTHER) for k in kinds}
    rows: dict[int, list[ToolChange]] = defaultdict(list)
    for row in db.scalars(query):
        if row.kind_id is not None and row.hours and 0 < row.hours < 5000:
            rows[row.kind_id].append(row)
    out: list[KindResource] = []
    for kind in kinds:
        mine = rows.get(kind.id)
        if not mine:
            continue
        block = KindResource(kind=kind, series=series[kind.id])
        values = []
        for row in mine:
            h = shown_hours(kind, float(row.hours or 0), units)
            block.converted += h != row.hours
            values.append((h, row))
        hs = sorted(h for h, _ in values)
        block.count = len(hs)
        block.median = _quantile(hs, .5)
        block.p10 = _quantile(hs, .1)
        block.p90 = _quantile(hs, .9)
        block.scale = max(hs) * 1.05 or 1.0
        by_machine: dict[str, list[float]] = defaultdict(list)
        for h, row in sorted(values, key=lambda x: x[0]):
            early = h < block.median * EARLY_SHARE
            block.early += early
            name = _machine_name(row)
            block.points.append(Point(h, block.pct(h), early,
                                      f"{row.changed_at:%d.%m.%y} · {_fmt_hours(h)} год" + (f" · {name}" if name else "")))
            if name:
                by_machine[name].append(h)
        block.machines = sorted(((m, len(v), _quantile(sorted(v), .5)) for m, v in by_machine.items()),
                                key=lambda x: -x[1])[:5]
        out.append(block)
    out.sort(key=lambda b: -b.count)
    return out


@dataclass
class Month:
    key: str
    label: str
    total: int
    parts: list[tuple[int, str, int, float]]   # (колір, тип чи «інші», кількість, висота %)


def monthly(db: Session, *, months: int = MONTHS, today: Optional[date] = None) -> tuple[list[Month], list[tuple[int, str]]]:
    """Останні `months` місяців (порожні теж) і легенда (серія, тип)."""
    today = today or datetime.now().date()
    keys: list[str] = []
    y, m = today.year, today.month
    for _ in range(months):
        keys.append(f"{y:04d}-{m:02d}")
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    keys.reverse()
    start = datetime(int(keys[0][:4]), int(keys[0][5:]), 1)
    colors = series_map(db, today=today, months=months)
    names = {k.id: k.name for k in db.scalars(select(ToolKind))}
    # Серія → (колір, підпис); усі «інші» складаються в один сірий шматок.
    series = {kid: (colors.get(kid, OTHER), names.get(kid, "?") if kid in colors else "інші") for kid in names}
    counts: dict[str, dict[int, int]] = {k: defaultdict(int) for k in keys}
    for row in db.scalars(select(ToolChange).where(
            ToolChange.deleted_at.is_(None), ToolChange.pending.is_(False),
            ToolChange.kind_id.is_not(None), ToolChange.changed_at >= start)):
        key = f"{row.changed_at:%Y-%m}"
        if key in counts and row.kind_id in series:
            counts[key][series[row.kind_id][0]] += 1
    label_of = {color: label for color, label in series.values()}
    top = max([sum(c.values()) for c in counts.values()] + [1])
    used: set[int] = set()
    out = []
    for key in keys:
        c = counts[key]
        parts = []
        for color, n in sorted(c.items()):
            used.add(color)
            parts.append((color, label_of[color], n, round(n / top * 100, 2)))
        month = int(key[5:])
        label = _MONTH_NAMES[month - 1] + (f" {key[2:4]}" if month == 1 or key == keys[0] else "")
        out.append(Month(key, label, sum(c.values()), parts))
    legend = [(color, label_of[color]) for color in sorted(used)]
    return out, legend


def view(db: Session, *, period: str = "all", units: str = "min") -> dict[str, Any]:
    blocks = resource(db, period=period, units=units)
    months, legend = monthly(db)
    return {
        "stat_blocks": blocks, "stat_months": months, "stat_legend": legend,
        "stat_period": period if period in PERIODS else "all", "stat_units": units if units in UNITS else "min",
        "stat_converted": sum(b.converted for b in blocks), "fmt_hours": _fmt_hours,
    }
