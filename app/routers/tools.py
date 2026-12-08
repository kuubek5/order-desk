"""Екран «Фрези» (/tools) — облік замін фрез замість Google-таблиці «Фрезы»
(TOOL_CHANGE_PLAN.md, варіант A макета `design/tools-screen-variants.html`,
обраний власником 08.12.26).

Вкладки:
  * «Облік» — блоки за типом фрези (кількість, середні години, стовпчики
    кожної заміни, останні 5), фільтр періоду й верстата, форма «Ввести
    заміну» праворуч; підказки з верстата («лише підказка») — смугою вгорі;
  * «Налаштування» (адмін) — верстати під наглядом, правила «що вважати
    заміною», довідник типів фрез, перенесення історії з таблиці.

Фрагменти: `#fr-ledger` (облік: підказки + блоки) свапається після кожної
дії; форма введення не свапається, щоб не губити набране.

Домен — `app/services/tool_changes.py`, `tool_import.py`, `tool_watch.py`.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, Form, HTTPException
from fastapi.responses import HTMLResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.requests import Request

from app.models import ToolKind, User
from app.routers.deps import get_current_user, get_db, login_redirect, templates
from app.routers.section_gate import admin_banner, blocked_response
from app.services import tool_changes, tool_import, tool_sheet, tool_stats, tool_watch
from app.services.machines import list_machines

router = APIRouter()

SECTION = "tools"
_MILL = re.compile(r"(?:^|[^0-9])(?:150|250|350)", re.IGNORECASE)


def _gate(request: Request, db: Session):
    user = get_current_user(request, db)
    if user is None:
        return None, login_redirect(request)
    blocked = blocked_response(request, db, user, SECTION)
    if blocked is not None:
        return None, blocked
    return user, None


def _mills(db: Session):
    return [m for m in list_machines(db) if _MILL.search(m.name)]


def _period(raw: str) -> str:
    return raw if raw in tool_changes.PERIODS else "365"


def _machine_id(raw: str) -> Optional[int]:
    return int(raw) if raw.isdigit() else None


def _ledger_context(db: Session, period: str, machine: str) -> dict:
    data = tool_changes.overview(db, period=_period(period), machine_id=_machine_id(machine))
    return {
        **data,
        "period": _period(period),
        "machine": machine if machine.isdigit() else "",
        "kinds": [b.kind for b in data["blocks"]],
        "mills": _mills(db),
    }


def _watched_names(db: Session) -> set[str]:
    return {m.name for m in tool_watch.watched(db, list_machines(db))}


def _settings_context(db: Session) -> dict:
    current = tool_changes.rules(db)
    return {
        "rules": [(key, title, hint, current[key]) for key, title, hint in tool_changes.RULES],
        "watch": [(m, m.name in _watched_names(db), tool_watch.source_of(m.name)) for m in _mills(db)],
        "all_kinds": list(db.scalars(select(ToolKind).order_by(ToolKind.sort_order, ToolKind.id))),
        "import_report": tool_import.last_report(db),
        "sheet_id": tool_import.sheet_id(db),
        "people": list(db.scalars(select(User).where(User.is_active.is_(True)).order_by(User.full_name, User.username))),
        "people_on": set(tool_changes.settings_people(db)),
        "board_on": _board_on(db),
        "board_links": [link + "/tools" for link in _board_links(db)],
        "sheet_write_since": tool_sheet.enabled_since(db),
        "sheet_report": tool_sheet.last_report(db),
        "sheet_waiting": len(tool_sheet.waiting(db)),
    }


def _render(request: Request, name: str, ctx: dict, *, toast: Optional[tuple[str, str]] = None) -> HTMLResponse:
    response = templates.TemplateResponse(request, name, ctx)
    if toast:
        response.headers["HX-Trigger"] = json.dumps({"toast": {"message": toast[0], "kind": toast[1]}})
    return response


def _ledger(request: Request, db: Session, user, period: str, machine: str,
            toast: Optional[tuple[str, str]] = None) -> HTMLResponse:
    ctx = {"user": user, **_ledger_context(db, period, machine)}
    return _render(request, "_tools_ledger.html", ctx, toast=toast)


def _require_settings(request: Request, db: Session):
    """Налаштування «Фрез» — лише людям зі списку (порожній — усі адміни)."""
    user = get_current_user(request, db)
    if user is None:
        raise HTTPException(status_code=401, detail="увійдіть в систему")
    if not tool_changes.can_configure(db, user):
        raise HTTPException(status_code=403, detail="налаштування «Фрез» — лише для тих, кому їх видано")
    return user


def _board_on(db: Session) -> bool:
    from app.services import furnace_board

    return furnace_board.board_enabled(db)


def _board_links(db: Session) -> list[str]:
    from app.services import furnace_board

    return furnace_board.board_links(db) if furnace_board.board_enabled(db) else []


def _kick_sheet(db: Session) -> None:
    """Дописати в таблицю «Фрезы» у фоні, якщо адмін це ввімкнув."""
    if tool_sheet.enabled_since(db) is not None:
        from app.db import SessionLocal

        tool_sheet.kick(SessionLocal)


def _error(message: str) -> Response:
    return Response(status_code=204, headers={"HX-Trigger": json.dumps(
        {"toast": {"message": message, "kind": "error"}})})


@router.get("/tools", response_class=HTMLResponse)
def get_tools(request: Request, tab: str = "ledger", period: str = "365", machine: str = "",
              units: str = "min", db: Session = Depends(get_db)):
    user, stop = _gate(request, db)
    if stop is not None:
        return stop
    is_admin = tool_changes.can_configure(db, user)
    tab = tab if (tab == "settings" and is_admin) or tab == "stats" else "ledger"
    ctx = {
        "user": user,
        "tab": tab,
        "is_admin": is_admin,
        "mills": _mills(db),
        "today": datetime.now().strftime("%Y-%m-%d"),
        "section_banner": admin_banner(db, user, SECTION),
        **_ledger_context(db, period, machine),
    }
    if tab == "settings":
        ctx.update(_settings_context(db))
    if tab == "stats":
        ctx.update(tool_stats.view(db, period=period if period in tool_stats.PERIODS else "all", units=units))
        ctx["public"] = False
    return templates.TemplateResponse(request, "tools.html", ctx)


@router.get("/tools/ledger", response_class=HTMLResponse)
def get_tools_ledger(request: Request, period: str = "365", machine: str = "", db: Session = Depends(get_db)):
    user, stop = _gate(request, db)
    if stop is not None:
        return stop
    return _ledger(request, db, user, period, machine)


@router.get("/tools/stats", response_class=HTMLResponse)
def get_tools_stats(request: Request, period: str = "all", units: str = "min", db: Session = Depends(get_db)):
    """Статистика (варіант A) — фрагмент #fr-stats для перемикачів періоду й одиниць."""
    user, stop = _gate(request, db)
    if stop is not None:
        return stop
    ctx = {"user": user, "public": False, **tool_stats.view(db, period=period, units=units)}
    return templates.TemplateResponse(request, "_tools_stats.html", ctx)


@router.get("/tools/kind/{kind_id}", response_class=HTMLResponse)
def get_tools_kind(request: Request, kind_id: int, period: str = "all", machine: str = "",
                   db: Session = Depends(get_db)):
    user, stop = _gate(request, db)
    if stop is not None:
        return stop
    kind = db.get(ToolKind, kind_id)
    if kind is None:
        raise HTTPException(status_code=404)
    rows = tool_changes.all_rows(db, kind_id, period=period if period in tool_changes.PERIODS else "all",
                                 machine_id=_machine_id(machine))
    return templates.TemplateResponse(request, "_tools_kind_rows.html", {
        "user": user, "kind": kind, "rows": rows, "fmt_hours": tool_changes._fmt_hours,
    })


@router.post("/tools/change", response_class=HTMLResponse)
def post_tools_change(
    request: Request,
    kind_id: str = Form(""),
    machine_id: str = Form(""),
    changed_on: str = Form(""),
    hours: str = Form(""),
    operator: str = Form(""),
    note: str = Form(""),
    period: str = Form("365"),
    machine: str = Form(""),
    db: Session = Depends(get_db),
):
    user, stop = _gate(request, db)
    if stop is not None:
        return stop
    try:
        if not kind_id.isdigit():
            raise ValueError("оберіть тип фрези")
        when = datetime.strptime(changed_on, "%Y-%m-%d") if changed_on else datetime.now()
        if when.date() > datetime.now().date():
            raise ValueError("дата в майбутньому")
        if when.date() == datetime.now().date():
            when = datetime.now().replace(microsecond=0)
        change = tool_changes.add_manual(
            db, kind_id=int(kind_id), machine_id=_machine_id(machine_id), changed_at=when,
            hours=tool_changes.parse_hours(hours), operator=operator, note=note, user_id=user.id,
        )
    except ValueError as exc:
        return _error(str(exc) or "не вдалося записати")
    label = change.kind.name if change.kind else "фреза"
    _kick_sheet(db)
    return _ledger(request, db, user, period, machine, toast=(f"Записано: {label}", "success"))


@router.post("/tools/change/{change_id}/delete", response_class=HTMLResponse)
def post_tools_delete(request: Request, change_id: int, reason: str = Form(""), period: str = Form("365"),
                      machine: str = Form(""), db: Session = Depends(get_db)):
    user, stop = _gate(request, db)
    if stop is not None:
        return stop
    try:
        tool_changes.delete(db, change_id, reason, user.id)
    except ValueError as exc:
        return _error(str(exc))
    return _ledger(request, db, user, period, machine, toast=("Запис видалено", "success"))


@router.post("/tools/change/{change_id}/confirm", response_class=HTMLResponse)
def post_tools_confirm(request: Request, change_id: int, kind_id: str = Form(""), period: str = Form("365"),
                       machine: str = Form(""), db: Session = Depends(get_db)):
    user, stop = _gate(request, db)
    if stop is not None:
        return stop
    try:
        tool_changes.confirm(db, change_id, int(kind_id) if kind_id.isdigit() else None, user.id)
    except ValueError as exc:
        return _error(str(exc))
    _kick_sheet(db)
    return _ledger(request, db, user, period, machine, toast=("Заміну записано", "success"))


@router.post("/tools/change/{change_id}/dismiss", response_class=HTMLResponse)
def post_tools_dismiss(request: Request, change_id: int, period: str = Form("365"), machine: str = Form(""),
                       db: Session = Depends(get_db)):
    user, stop = _gate(request, db)
    if stop is not None:
        return stop
    try:
        tool_changes.dismiss(db, change_id, user.id)
    except ValueError as exc:
        return _error(str(exc))
    return _ledger(request, db, user, period, machine, toast=("Позначено: не заміна", "success"))


# ── Налаштування (адмін) ────────────────────────────────────────────────────


def _settings(request: Request, db: Session, user, toast: Optional[tuple[str, str]] = None) -> HTMLResponse:
    ctx = {"user": user, "is_admin": True, **_settings_context(db)}
    return _render(request, "_tools_settings.html", ctx, toast=toast)


@router.post("/tools/settings/machines", response_class=HTMLResponse)
async def post_tools_machines(request: Request, db: Session = Depends(get_db)):
    user = _require_settings(request, db)
    form = await request.form()
    chosen = {str(v) for v in form.getlist("on")}
    names = [m.name for m in _mills(db) if str(m.id) in chosen]
    from app.settings_store import set_setting

    # Порожній вибір — власне слово `none`: порожній рядок означав би «типово всі».
    set_setting(db, tool_watch.SETTING_KEY, ",".join(n.lower() for n in names) or tool_watch.NONE_WORD)
    db.commit()
    return _settings(request, db, user, toast=(f"Під наглядом: {len(names)}", "success"))


@router.post("/tools/settings/rule", response_class=HTMLResponse)
def post_tools_rule(request: Request, key: str = Form(""), mode: str = Form(""), db: Session = Depends(get_db)):
    user = _require_settings(request, db)
    try:
        tool_changes.set_rule(db, key, mode)
    except ValueError as exc:
        return _error(str(exc))
    db.commit()
    return _settings(request, db, user)


@router.post("/tools/settings/kind", response_class=HTMLResponse)
def post_tools_kind(
    request: Request,
    kind_id: str = Form(""),
    name: str = Form(""),
    material: str = Form(""),
    sc_names: str = Form(""),
    ini_match: str = Form(""),
    active: str = Form(""),
    db: Session = Depends(get_db),
):
    user = _require_settings(request, db)
    name = " ".join(name.split())[:80]
    if not name:
        return _error("потрібна назва типу")
    clash = db.scalar(select(ToolKind).where(ToolKind.name == name))
    kind = db.get(ToolKind, int(kind_id)) if kind_id.isdigit() else None
    if clash is not None and (kind is None or clash.id != kind.id):
        return _error("такий тип уже є")
    if kind is None:
        top = db.scalar(select(ToolKind.sort_order).order_by(ToolKind.sort_order.desc()).limit(1)) or 0
        kind = ToolKind(name=name, sort_order=top + 10)
        db.add(kind)
    kind.name = name
    kind.material = material.strip()[:40]
    kind.sc_names = ",".join(tool_changes.tnum(t) for t in sc_names.replace(";", ",").split(",") if t.strip())[:120]
    kind.ini_match = ";".join(t.strip() for t in ini_match.split(";") if t.strip())[:200]
    kind.active = active != "0"
    db.commit()
    found = tool_changes.rematch_unknown(db)
    if found:
        _kick_sheet(db)
    text = f"Збережено: {name}" + (f" · впізнано замін: {found}" if found else "")
    return _settings(request, db, user, toast=(text, "success"))


@router.post("/tools/settings/import", response_class=HTMLResponse)
def post_tools_import(request: Request, db: Session = Depends(get_db)):
    user = _require_settings(request, db)
    report = tool_import.run(db, user_id=user.id)
    if report.get("помилка"):
        return _settings(request, db, user, toast=("Таблицю не прочитано", "error"))
    return _settings(request, db, user, toast=(f"Перенесено нових: {report['додано']}", "success"))


@router.post("/tools/settings/sheet", response_class=HTMLResponse)
def post_tools_sheet(request: Request, action: str = Form(""), db: Session = Depends(get_db)):
    """Запис замін у таблицю «Фрезы»: увімкнути / вимкнути / дописати зараз."""
    user = _require_settings(request, db)
    if action in ("on", "off"):
        tool_sheet.set_enabled(db, action == "on")
        db.commit()
        text = "Заміни дописуються в таблицю" if action == "on" else "Запис у таблицю вимкнено"
        return _settings(request, db, user, toast=(text, "success"))
    if action == "push":
        report = tool_sheet.push(db)
        if report.get("помилки"):
            return _settings(request, db, user, toast=(report["помилки"][0], "error"))
        return _settings(request, db, user, toast=(f"Дописано: {report.get('записано', 0)}", "success"))
    return _error("невідома дія")


@router.post("/tools/settings/access", response_class=HTMLResponse)
async def post_tools_access(request: Request, db: Session = Depends(get_db)):
    """Хто бачить і змінює налаштування «Фрез». Порожній список — усі адміни."""
    user = _require_settings(request, db)
    form = await request.form()
    ids = [int(str(v)) for v in form.getlist("on") if str(v).isdigit()]
    try:
        chosen = tool_changes.set_settings_people(db, ids, user)
    except ValueError as exc:
        return _error(str(exc))
    db.commit()
    text = f"Доступ до налаштувань: {len(chosen)}" if chosen else "Доступ до налаштувань: усі адміни"
    return _settings(request, db, user, toast=(text, "success"))
