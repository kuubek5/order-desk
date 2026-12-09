"""Заміни фрез — дописати рядком у Google-таблицю «Фрезы» (власник 08.12.26).

На час переходу таблицю ще дивляться люди, тому заміна, записана в CRM
(з верстата сама чи формою), дописується в блок свого типу у вкладці року:
дата заміни / години / станок / оператор, під останнім заповненим рядком
блоку. Лише ДОПИСУЄМО — у чужі клітинки не пишемо ніколи, видалення в CRM
таблиці не чіпає.

Після запису робота отримує `import_key` «вкладка:колонка:рядок» — той самий
ключ, що дає перенесення історії (`tool_import._wide`). Тому повторне
перенесення цей рядок не задублює, а «вже в таблиці» = `import_key` не
порожній.

Вмикає адмін (`tool_sheet_write`): до ввімкнення і для робіт, створених ДО
нього, нічого не пишеться. Помилку (немає права, немає вкладки року чи блоку
типу) видно в налаштуваннях розділу — `tool_sheet_report`.
"""

from __future__ import annotations

import json
import logging
import threading
from datetime import datetime
from typing import Any, Callable, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import log_throttle
from app.models import ToolChange
from app.services import tool_import
from app.services.tool_changes import _fmt_hours

logger = logging.getLogger(__name__)

ENABLED_KEY = "tool_sheet_write"          # «1» = писати; значення — з якого моменту (ISO)
REPORT_KEY = "tool_sheet_report"
OPERATOR_FROM_MACHINE = "CRM"
_LOCK = threading.Lock()


# Власник 08.12.26: «щоб працювало гарантовано» — запис увімкнено типово й
# пише ВСІ заміни з початку автообліку (0.21.186), незалежно від того, коли
# натиснули «Дописувати». Історія з таблиці має `import_key` і сюди не йде.
# Вимикає лише явне «Ні» (значення «0»). Типово — ЛИШЕ у встановленій програмі
# (`sys.frozen`): dev, тести й копії бази пишуть у справжню «Фрезы» тільки після
# явного «Дописувати» (09.12.26 тест дописав рядок у робочу таблицю).
WRITE_FROM = datetime(2026, 12, 8)


def enabled_since(db: Session) -> Optional[datetime]:
    import sys

    from app.settings_store import get_setting

    raw = (get_setting(db, ENABLED_KEY) or "").strip()
    if raw == "0":
        return None
    if not raw and not getattr(sys, "frozen", False):
        return None
    return WRITE_FROM


def set_enabled(db: Session, on: bool) -> None:
    from app.settings_store import set_setting

    set_setting(db, ENABLED_KEY, datetime.now().isoformat() if on else "0")


def last_report(db: Session) -> dict[str, Any]:
    from app.settings_store import get_setting

    try:
        return json.loads(get_setting(db, REPORT_KEY) or "{}")
    except ValueError:
        return {}


def _save_report(db: Session, report: dict[str, Any]) -> None:
    from app.settings_store import set_setting

    set_setting(db, REPORT_KEY, json.dumps(report, ensure_ascii=False))
    db.commit()


def waiting(db: Session) -> list[ToolChange]:
    """Заміни, які ще треба дописати в таблицю."""
    since = enabled_since(db)
    if since is None:
        return []
    return list(db.scalars(
        select(ToolChange)
        .where(ToolChange.source.in_(("manual", "machine")), ToolChange.import_key.is_(None),
               ToolChange.pending.is_(False), ToolChange.deleted_at.is_(None),
               ToolChange.kind_id.is_not(None), ToolChange.created_at >= since)
        .order_by(ToolChange.changed_at, ToolChange.id)
    ))


def cells_of(change: ToolChange) -> list[str]:
    """Чотири клітинки рядка блоку — так, як їх пише оператор."""
    machine = change.machine.name if change.machine else (change.machine_label or "")
    return [change.changed_at.strftime("%d/%m/%y"), _fmt_hours(change.hours) if change.hours is not None else "",
            machine, change.operator or OPERATOR_FROM_MACHINE]


def pick_tab(titles: list[str], year: int) -> Optional[str]:
    """Вкладка року: точна назва «2026», інакше та, де рік — серед років назви."""
    exact = [t for t in titles if t.strip() == str(year)]
    if exact:
        return exact[0]
    for title in titles:
        if year in tool_import._tab_years(title):
            return title
    return None


def find_block(values: list[list[str]], kind_name: str) -> Optional[int]:
    """Колонка початку блоку типу: назва в першому рядку, «дата заміни» під нею."""
    head = values[0] if values else []
    sub = values[1] if len(values) > 1 else []
    want = tool_import._kind_key(kind_name)
    for col, name in enumerate(head):
        if tool_import._kind_key(tool_import._clean(name)) != want:
            continue
        if col < len(sub) and tool_import._clean(sub[col]).lower().startswith("дата зам"):
            return col
    return None


def next_row(values: list[list[str]], col: int) -> int:
    """0-базовий індекс першого рядка під останнім заповненим у блоці (дані з 3-го)."""
    last = 1
    for r in range(2, len(values)):
        if any(c.strip() for c in values[r][col:col + 4]):
            last = r
    return last + 1


def _row_cells(values: list[list[str]], r: int, col: int) -> list[str]:
    row = values[r] if r < len(values) else []
    return [(row[col + i] if col + i < len(row) else "").strip() for i in range(4)]


def push(db: Session, *, open_sheet: Optional[Callable[[Session], Any]] = None) -> dict[str, Any]:
    """Дописати всі заміни, що чекають. Звіт кладеться в `tool_sheet_report`."""
    if not _LOCK.acquire(blocking=False):
        return {"зайнято": True}
    try:
        return _push(db, open_sheet or _open)
    finally:
        _LOCK.release()


def _open(db: Session):
    from app.sheets import get_client

    return get_client(db).open_by_key(tool_import.sheet_id(db))


def _push(db: Session, open_sheet: Callable[[Session], Any]) -> dict[str, Any]:
    import gspread

    todo = waiting(db)
    if not todo:
        return {"записано": 0}
    report: dict[str, Any] = {"коли": datetime.now().isoformat(timespec="seconds"), "записано": 0, "помилки": []}
    try:
        spreadsheet = open_sheet(db)
        sheets = {ws.title: ws for ws in spreadsheet.worksheets()}
    except Exception as exc:  # noqa: BLE001 — мережа/доступ: звіт і повтор наступним проходом
        skipped = log_throttle.due("tool_sheet:errors")
        if skipped is not None:
            logger.warning("Фрези → таблиця: не відкрито — %s (пропущено %d)", exc, skipped)
        report["помилки"].append(f"таблицю не відкрито: {exc}"[:300])
        _save_report(db, report)
        return report
    cache: dict[str, list[list[str]]] = {}
    for change in todo:
        kind_name = change.kind.name if change.kind else ""
        title = pick_tab(list(sheets), change.changed_at.year)
        if title is None:
            report["помилки"].append(f"немає вкладки {change.changed_at.year} року")
            continue
        ws = sheets[title]
        try:
            if title not in cache:
                cache[title] = ws.get_all_values()
            values = cache[title]
            col = find_block(values, kind_name)
            if col is None:
                report["помилки"].append(f"у вкладці «{title}» немає блоку «{kind_name}»")
                continue
            cells = cells_of(change)
            r = next_row(values, col)
            # Відповідь Google могла загубитись після дійшлого запису: той самий
            # рядок уже стоїть останнім і нічий — приймаємо його, а не пишемо
            # вдруге. Рядок іншої роботи (дві однакові заміни поспіль) — не наш.
            if (r > 2 and _row_cells(values, r - 1, col) == cells
                    and _owner(db, f"{title}:{col}:{r - 1}") is None):
                r -= 1
            elif _owner(db, f"{title}:{col}:{r}") is not None:
                # Рядок уже має запис CRM (перенесений чи дописаний), а в таблиці
                # він порожній — рядки видалили/зсунули. Не пишемо: ключ став би
                # чужим, повтор перенесення історії дав би дубль.
                report["помилки"].append(
                    f"«{title}»: рядок {r + 1} блоку «{kind_name}» у CRM уже має запис, а в таблиці порожній — "
                    "рядки зсунуто, допишіть вручну")
                continue
            else:
                fresh = ws.get_values(f"{tool_import._col(col)}{r + 1}:{tool_import._col(col + 3)}{r + 1}")
                if any(c.strip() for c in (fresh[0] if fresh else [])):
                    cache.pop(title, None)
                    report["помилки"].append(f"«{title}»: рядок {r + 1} блоку «{kind_name}» уже зайнятий — повтор пізніше")
                    continue
                if r + 1 > ws.row_count:
                    ws.add_rows(r + 1 - ws.row_count + 20)
                ws.update(range_name=f"{tool_import._col(col)}{r + 1}:{tool_import._col(col + 3)}{r + 1}",
                          values=[cells], value_input_option=gspread.utils.ValueInputOption.raw)
                while len(values) <= r:
                    values.append([])
                row = values[r]
                while len(row) < col + 4:
                    row.append("")
                row[col:col + 4] = cells
        except Exception as exc:  # noqa: BLE001 — звіт і повтор наступним проходом
            logger.warning("Фрези → таблиця: заміну %s не записано — %s", change.id, exc)
            report["помилки"].append(_explain(exc))
            cache.pop(title, None)
            continue
        change.import_key = f"{title}:{col}:{r}"
        db.commit()
        report["записано"] += 1
        logger.info("Фрези → таблиця: %s, %s!%s%d", kind_name, title, tool_import._col(col), r + 1)
    report["помилки"] = list(dict.fromkeys(report["помилки"]))[:10]
    if report["помилки"]:
        # Без цього «немає блоку/вкладки» видно лише в налаштуваннях, а лог
        # мовчить (08.12.26: заміна Sec «зникла» без сліду). Раз на годину.
        skipped = log_throttle.due("tool_sheet:errors")
        if skipped is not None:
            logger.warning("Фрези → таблиця: не дописано — %s (пропущено %d)",
                           "; ".join(report["помилки"]), skipped)
    else:
        log_throttle.clear("tool_sheet:errors")
    _save_report(db, report)
    return report


def _owner(db: Session, key: str) -> Optional[int]:
    return db.scalar(select(ToolChange.id).where(ToolChange.import_key == key))


def _explain(exc: Exception) -> str:
    text = str(exc)
    if "PERMISSION_DENIED" in text or "403" in text:
        return "немає права писати: дайте сервісному акаунту роль «Редактор» у таблиці «Фрезы»"
    return text[:300]


def kick(session_factory: Callable[[], Session]) -> None:
    """Дописати у фоні (після дії людини), не тримаючи запит."""
    def run() -> None:
        try:
            with session_factory() as db:
                push(db)
        except Exception:  # noqa: BLE001 — фон; повтор зробить спостерігач
            logger.exception("Фрези → таблиця: фоновий запис не вдався")

    threading.Thread(target=run, name="kuubmill-tool-sheet", daemon=True).start()
