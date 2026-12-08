"""Перенесення історії замін фрез із Google-таблиці «Фрезы (кол-во
пройденных минут)» у журнал CRM (TOOL_CHANGE_PLAN.md, власник 08.12.26:
«CRM замість таблиці, історію перенести»).

Таблицю лише ЧИТАЄМО (сервісним акаунтом), нічого в ній не пишемо. Дві форми
вкладок, перевірені на живій таблиці 08.12.26:

* `2026`, `2025-2024`, `2021` — блок 4 стовпці на тип: «дата заміни |
  години | станок | оператор» (у 2021 «CAM» замість оператора);
* `2020` — три рядки на тип (назва / «дата установки» / «кол-во пройденых
  часов|минут»), заміни йдуть стовпцями; «минут» → ділимо на 60.

Решта вкладок (`Лист4` — генератор) пропускається зі слідом у звіті.

Дані брудні: дати `03/01/26`, `02,02,26`, `27,01` (без року), `17/08/06`
(=2026); верстати вільним текстом. Правило — не вгадувати: рік виправляємо
лише на рік ВКЛАДКИ, коли вона однорічна; верстат, якого немає в словнику
синонімів, лишається текстом (`machine_label`) без прив'язки; рядок з
нерозбірною датою — у звіт, не в базу. Повторний запуск не дублює: ключ —
вкладка:стовпець:рядок (`ToolChange.import_key`).
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Callable, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Machine, ToolChange, ToolKind

logger = logging.getLogger(__name__)

SHEET_KEY = "tool_sheet_id"
REPORT_KEY = "tool_import_report"
DEFAULT_SHEET_ID = "1RZXr1ccLn8iVatK1tkW0ZpN5wV5muO1FdZKGlvv2E3A"
MAX_PROBLEMS = 60

# Як верстат пишуть у таблиці → підрядок справжньої назви верстата в CRM.
# Порядок важливий: «350t» не має з'їсти «350tol».
MACHINE_ALIASES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"^250\s*-?\s*tol", re.I), "tolik"),
    (re.compile(r"^250\s*-?\s*sec", re.I), "sec"),
    (re.compile(r"^250\s*-?\s*new", re.I), "new"),
    (re.compile(r"^250\s*-?\s*pmma$", re.I), "250-pmma"),
    (re.compile(r"^150\s*-?\s*ole", re.I), "olejka"),
    (re.compile(r"^350\s*-?\s*(b|bor|boris)$", re.I), "boris"),
    (re.compile(r"^350\s*-?\s*(l|lod|load|loader)$", re.I), "loader"),
    (re.compile(r"^(350\s*-?\s*(t|tit|titan)|titan)$", re.I), "titan"),
]
_PMMA = re.compile(r"\(?\s*pmma\s*\)?", re.I)
# Кирилиця, набрана замість латиниці в назві верстата («350Т», «350В»).
_LOOKALIKE = str.maketrans("ТтВвЬьОоАаСсНнЕеРрКкМм", "TtBbbbOoAaCcHhEePpKkMm")


@dataclass
class Row:
    key: str
    kind_name: str
    changed_at: datetime
    hours: Optional[float]
    machine_raw: str
    operator: str
    note: str


def _kind_key(name: str) -> str:
    text = name.lower().replace("х", "*").replace("x", "*").replace(".", ",")
    return " ".join(text.split())


def _clean(cell: Any) -> str:
    return " ".join(str(cell or "").split())


def _tab_years(title: str) -> set[int]:
    return {int(y) for y in re.findall(r"(?<!\d)(20\d\d)(?!\d)", title)}


def parse_date(raw: str, tab_years: set[int], today: date) -> tuple[Optional[date], str]:
    """Дата з комірки або (None, причина). Друга частина — примітка
    («рік виправлено»), якщо рік узято з вкладки."""
    parts = [p for p in re.split(r"[\/.,\-\s]+", raw.strip()) if p]
    if len(parts) not in (2, 3) or not all(p.isdigit() for p in parts):
        return None, "не дата"
    day, month = int(parts[0]), int(parts[1])
    note = ""
    year: Optional[int] = None
    if len(parts) == 3:
        y = int(parts[2])
        year = y + 2000 if y < 100 else y
    single = next(iter(tab_years)) if len(tab_years) == 1 else None
    if year is None or not (2018 <= year <= today.year):
        if single is None:
            return None, "рік не визначити"
        note = f"рік «{parts[2] if len(parts) == 3 else '—'}» → {single}"
        year = single
    try:
        value = date(year, month, day)
    except ValueError:
        return None, "немає такого дня"
    if value > today:
        return None, "дата в майбутньому"
    return value, note


def parse_hours(raw: str, *, minutes: bool = False) -> tuple[Optional[float], bool]:
    """(години, чи розібрано). Порожньо — (None, True)."""
    text = raw.strip().replace(",", ".")
    if not text:
        return None, True
    match = re.fullmatch(r"(\d+):(\d{1,2})(?::(\d{1,2}))?", text)
    if match:
        h, m, s = int(match.group(1)), int(match.group(2)), int(match.group(3) or 0)
        value = h + m / 60 + s / 3600
        return round(value / 60 if minutes else value, 4), True
    try:
        value = float(text)
    except ValueError:
        return None, False
    return round(value / 60 if minutes else value, 4), True


def _wide(title: str, rows: list[list[str]], today: date, problems: list[dict]) -> list[Row]:
    head = rows[0] if rows else []
    years = _tab_years(title)
    out: list[Row] = []
    for col, name in enumerate(head):
        kind = _clean(name)
        if not kind:
            continue
        for r in range(2, len(rows)):
            cells = [(_clean(rows[r][col + i]) if col + i < len(rows[r]) else "") for i in range(4)]
            if not any(cells):
                continue
            where = f"{title}!{_col(col)}{r + 1}"
            if not cells[0]:
                problems.append({"де": where, "чому": "немає дати", "що": " | ".join(cells)})
                continue
            when, note = parse_date(cells[0], years, today)
            if when is None:
                problems.append({"де": where, "чому": note, "що": cells[0]})
                continue
            hours, ok = parse_hours(cells[1])
            if not ok:
                problems.append({"де": where, "чому": "години не число", "що": cells[1]})
                note = (note + "; " if note else "") + f"години: «{cells[1][:120]}»"
            out.append(Row(f"{title}:{col}:{r}", kind, datetime.combine(when, datetime.min.time()),
                           hours, cells[2], cells[3], note))
    return out


def _stacked(title: str, rows: list[list[str]], today: date, problems: list[dict]) -> list[Row]:
    """Вкладка 2020: назва типу, під нею «дата установки», під нею години."""
    years = _tab_years(title)
    out: list[Row] = []
    for r in range(len(rows) - 2):
        kind = _clean(rows[r][0] if rows[r] else "")
        dates_label = _clean(rows[r + 1][0] if rows[r + 1] else "").lower()
        hours_label = _clean(rows[r + 2][0] if rows[r + 2] else "").lower()
        if not kind or not dates_label.startswith("дата") or "кол-во" not in hours_label:
            continue
        minutes = "минут" in hours_label
        for col in range(1, len(rows[r + 1])):
            raw_date = _clean(rows[r + 1][col])
            raw_hours = _clean(rows[r + 2][col]) if col < len(rows[r + 2]) else ""
            if not raw_date and not raw_hours:
                continue
            where = f"{title}!{_col(col)}{r + 2}"
            if not raw_date:
                problems.append({"де": where, "чому": "немає дати", "що": raw_hours})
                continue
            when, note = parse_date(raw_date, years, today)
            if when is None:
                problems.append({"де": where, "чому": note, "що": raw_date})
                continue
            hours, ok = parse_hours(raw_hours, minutes=minutes)
            if not ok:
                problems.append({"де": where, "чому": "години не число", "що": raw_hours})
                note = (note + "; " if note else "") + f"години: «{raw_hours[:120]}»"
            if minutes and hours is not None:
                note = (note + "; " if note else "") + f"у таблиці {raw_hours} хв"
            out.append(Row(f"{title}:{col}:{r}", kind, datetime.combine(when, datetime.min.time()),
                           hours, "", "", note))
    return out


def _col(index: int) -> str:
    name = ""
    index += 1
    while index:
        index, rem = divmod(index - 1, 26)
        name = chr(65 + rem) + name
    return name


def parse_tabs(tabs: list[tuple[str, list[list[str]]]], today: date) -> tuple[list[Row], list[dict], list[str]]:
    """Рядки замін з усіх вкладок, проблеми й пропущені вкладки."""
    rows: list[Row] = []
    problems: list[dict] = []
    skipped: list[str] = []
    for title, values in tabs:
        second = [_clean(c).lower() for c in (values[1] if len(values) > 1 else [])]
        first_col = [_clean(r[0]).lower() for r in values if r]
        if any(c.startswith("дата зам") for c in second):
            rows.extend(_wide(title, values, today, problems))
        elif any(c.startswith("дата установки") for c in first_col):
            rows.extend(_stacked(title, values, today, problems))
        else:
            skipped.append(title)
    return rows, problems, skipped


def resolve_machine(raw: str, machines: list[Machine]) -> tuple[Optional[Machine], bool]:
    """(верстат, чи була позначка pmma). Не впізнали — (None, …)."""
    pmma = bool(_PMMA.search(raw))
    text = " ".join(_PMMA.sub(" ", raw).replace('"', " ").split()).translate(_LOOKALIKE)
    for pattern, needle in MACHINE_ALIASES:
        if pattern.search(text):
            found = [m for m in machines if needle in m.name.lower()]
            return (found[0] if len(found) == 1 else None), pmma
    return None, pmma


def apply(db: Session, rows: list[Row], *, user_id: Optional[int] = None) -> dict[str, Any]:
    """Записати рядки в журнал (лише нові ключі); типи фрез створюються з
    назв таблиці в порядку появи."""
    kinds = {_kind_key(k.name): k for k in db.scalars(select(ToolKind))}
    order = max((k.sort_order for k in kinds.values()), default=0)
    machines = list(db.scalars(select(Machine)))
    known = set(db.scalars(select(ToolChange.import_key).where(ToolChange.import_key.is_not(None))))
    added = 0
    unknown_machines: dict[str, int] = {}
    now = datetime.now()
    for row in rows:
        key = _kind_key(row.kind_name)
        kind = kinds.get(key)
        if kind is None:
            order += 10
            kind = ToolKind(name=row.kind_name[:80], sort_order=order,
                            material="титан" if "титан" in key else "цирконій" if "циркон" in key else "")
            db.add(kind)
            db.flush()
            kinds[key] = kind
        if row.key in known:
            continue
        machine, pmma = resolve_machine(row.machine_raw, machines) if row.machine_raw else (None, False)
        if row.machine_raw and machine is None:
            unknown_machines[row.machine_raw] = unknown_machines.get(row.machine_raw, 0) + 1
        note = "; ".join(n for n in (row.note, "pmma" if pmma else "") if n)
        db.add(ToolChange(
            kind_id=kind.id, kind_label=row.kind_name[:120], machine_id=machine.id if machine else None,
            machine_label=row.machine_raw[:80], changed_at=row.changed_at, hours=row.hours,
            operator=row.operator[:40], note=note[:300], source="import", import_key=row.key,
            created_at=now, created_by_id=user_id,
        ))
        known.add(row.key)
        added += 1
    db.commit()
    return {"додано": added, "невідомі_верстати": unknown_machines}


def _fetch(db: Session, sheet_id: str) -> list[tuple[str, list[list[str]]]]:
    from app.sheets import get_client

    spreadsheet = get_client(db).open_by_key(sheet_id)
    return [(ws.title, ws.get_all_values()) for ws in spreadsheet.worksheets()]


def sheet_id(db: Session) -> str:
    from app.settings_store import get_setting

    return (get_setting(db, SHEET_KEY) or "").strip() or DEFAULT_SHEET_ID


def run(db: Session, *, user_id: Optional[int] = None, today: Optional[date] = None,
        fetch: Optional[Callable[[Session, str], list[tuple[str, list[list[str]]]]]] = None) -> dict[str, Any]:
    """Прочитати таблицю, перенести нове, зберегти звіт. Помилку читання
    повертаємо у звіті — нічого не записуючи."""
    from app.settings_store import set_setting

    started = datetime.now()
    try:
        tabs = (fetch or _fetch)(db, sheet_id(db))
    except Exception as exc:  # noqa: BLE001 — будь-який збій Google = звіт, а не 500
        logger.warning("Фрези: таблицю історії не прочитано — %s", exc)
        report: dict[str, Any] = {"коли": started.strftime("%d.%m.%y %H:%M"), "помилка": str(exc)[:300]}
        set_setting(db, REPORT_KEY, json.dumps(report, ensure_ascii=False))
        db.commit()
        return report
    rows, problems, skipped = parse_tabs(tabs, today or started.date())
    result = apply(db, rows, user_id=user_id)
    report = {
        "коли": started.strftime("%d.%m.%y %H:%M"),
        "рядків": len(rows),
        "додано": result["додано"],
        "вже_були": len(rows) - result["додано"],
        "невідомі_верстати": result["невідомі_верстати"],
        "пропущені_вкладки": skipped,
        "проблеми": problems[:MAX_PROBLEMS],
        "проблем_усього": len(problems),
    }
    set_setting(db, REPORT_KEY, json.dumps(report, ensure_ascii=False))
    db.commit()
    return report


def last_report(db: Session) -> Optional[dict[str, Any]]:
    from app.settings_store import get_setting

    try:
        data = json.loads(get_setting(db, REPORT_KEY) or "null")
    except ValueError:
        return None
    return data if isinstance(data, dict) else None
