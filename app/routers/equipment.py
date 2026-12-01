"""Екран «Обладнання» (`/equipment`): паспорти й журнал робіт (етап Ф1).

План і рішення власника — `EQUIPMENT_BRIEF.md` (§11 головний), макет —
`design/equipment-passport-mock.html`. Домен — `app/services/equipment.py`;
тут лише HTTP.

Доступ поіменно, три рівні (`equipment.LEVELS`): перегляд — бачить паспорти й
журнал; записи — додає й править записи (правка = нова версія); адмін — паспорт,
нове обладнання, видалення записів. Видавати рівні й міняти теку дубля може
лише адмін KuubMill з довіреної адреси: це керування доступом і запис у
довільну теку, не облік.

Фрагменти:
  * `#eqp-pane`   — паспорт обраного обладнання (вкладки «Журнал робіт»,
                    «Паспорт», «Доступ»); у відповідь їде й список `#eqp-list`
                    out-of-band, щоб підсвітка й лічильники не відставали;
  * `#eqp-drawer` — бокова панель «Новий запис» / «Змінити запис».
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, Form
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.requests import Request

from app.machine_portraits import portrait_version
from app.models import Equipment, MaintenanceEntry, User
from app.routers.deps import (
    clear_global_badge_cache,
    get_current_user,
    get_db,
    is_trusted_request,
    login_redirect,
    templates,
)
from app.routers.section_gate import admin_banner, blocked_response
from app.services import equipment as eqs
from app.settings_store import get_setting, set_setting

router = APIRouter()

SECTION = "equipment"
TABS = ("journal", "passport", "access")


class _Stop(Exception):
    def __init__(self, response: Response):
        self.response = response


def _toast_headers(message: str, kind: str = "success", extra: Optional[dict] = None) -> dict:
    # ensure_ascii лишається: значення заголовка — latin-1 (див. screens._toast).
    payload: dict = {"toast": {"message": message, "kind": kind}}
    if extra:
        payload.update(extra)
    return {"HX-Trigger": json.dumps(payload)}


def _gate(request: Request, db: Session, need: str = eqs.VIEW):
    """(користувач, рівень) або `_Stop` з готовою відповіддю."""
    user = get_current_user(request, db)
    if user is None:
        raise _Stop(login_redirect(request))
    blocked = blocked_response(request, db, user, SECTION)
    if blocked is not None:
        raise _Stop(blocked)
    level = eqs.level_of(db, user)
    if not eqs.allows(level, need):
        if request.method == "GET" and not request.headers.get("HX-Request"):
            raise _Stop(templates.TemplateResponse(
                request, "equipment.html",
                {"user": user, "topbar_active": "equipment", "denied": True, "level": level,
                 "section_banner": None},
                status_code=403,
            ))
        message = ("Немає доступу до розділу «Обладнання»." if level == eqs.NONE
                   else f"Для цієї дії потрібен рівень «{eqs.LEVELS[need]}».")
        raise _Stop(Response(status_code=403, headers=_toast_headers(message, "error")))
    return user, level


def _kuubmill_admin(request: Request, db: Session, user: User) -> None:
    """Видача рівнів і тека дубля — лише адмін KuubMill з довіреної адреси."""
    if getattr(user, "role", None) != eqs.KUUBMILL_ADMIN or not is_trusted_request(request, db):
        raise _Stop(Response(status_code=403, headers=_toast_headers(
            "Це може лише адміністратор KuubMill з цього ПК або довіреної адреси.", "error")))


def _equipment(db: Session, eq_id: int) -> Equipment:
    eq = db.get(Equipment, eq_id)
    if eq is None:
        raise _Stop(Response(status_code=404, headers=_toast_headers("Такого обладнання немає.", "error")))
    return eq


def _entry(db: Session, entry_id: int) -> MaintenanceEntry:
    entry = db.get(MaintenanceEntry, entry_id)
    if entry is None:
        raise _Stop(Response(status_code=404, headers=_toast_headers("Такого запису немає.", "error")))
    return entry


def _people(db: Session) -> dict[int, str]:
    return {u.id: (u.full_name or u.username) for u in db.scalars(select(User))}


def _version_numbers(db: Session, entries: list[MaintenanceEntry]) -> dict[int, int]:
    """Номер версії поточних записів (1 — правок не було)."""
    roots = {e.root_id or e.id for e in entries}
    if not roots:
        return {}
    counts: dict[int, int] = {}
    for root_id in db.scalars(select(MaintenanceEntry.root_id).where(MaintenanceEntry.root_id.in_(roots))):
        if root_id is not None:
            counts[root_id] = counts.get(root_id, 0) + 1
    return {e.id: counts.get(e.root_id or e.id, 1) for e in entries}


def _pane_context(request: Request, db: Session, user: User, level: str,
                  eq: Optional[Equipment], tab: str) -> dict:
    eqs.ensure_passports(db)
    db.commit()
    listing = eqs.group_list(db)
    if eq is None:
        first = next((item["eq"] for g in listing["groups"] for item in g["items"]), None)
        eq = first or next((item["eq"] for item in listing["hidden"]), None)
    if tab not in TABS or (tab == "access" and getattr(user, "role", None) != eqs.KUUBMILL_ADMIN):
        tab = "journal"
    ctx: dict = {
        "request": request,
        "user": user,
        "level": level,
        "can_write": eqs.allows(level, eqs.WRITE),
        "can_admin": eqs.allows(level, eqs.ADMIN),
        "is_kuubmill_admin": getattr(user, "role", None) == eqs.KUUBMILL_ADMIN,
        "listing": listing,
        "eq": eq,
        "tab": tab,
        "kinds": eqs.KINDS,
        "statuses": eqs.STATUSES,
        "entry_kinds": eqs.ENTRY_KINDS,
        "entry_states": eqs.ENTRY_STATES,
        "levels": eqs.LEVELS,
        "live": eqs.live_states(db),
    }
    if eq is None:
        return ctx
    machines, furnaces = eqs._names(db)
    name = eqs.display_name(eq, machines, furnaces)
    entries = eqs.current_entries(db, eq.id)
    ctx.update({
        "name": name,
        "machine": machines.get(eq.machine_id) if eq.machine_id else None,
        # Фото — лише коли файл справді є: інакше браузер малює «биту картинку».
        "portrait_v": portrait_version(eq.machine_id) if eq.machine_id else None,
        "furnace": furnaces.get(eq.furnace_id) if eq.furnace_id else None,
        "kpi": eqs.kpis(db, eq.id),
        "entries": entries,
        "versions": _version_numbers(db, entries),
        "people": _people(db),
        "parts_of": eqs.parts_of,
        "downtime_text": eqs.downtime_text,
        "runtime_text": eqs.runtime_text,
        "dup": eqs.duplicate_info(db, eq, name),
    })
    if tab == "access":
        ctx["access"] = eqs.access_rows(db)
        ctx["journal_dir"] = (get_setting(db, eqs.DIR_KEY) or "").strip()
        ctx["journal_root_default"] = str(eqs.DATA_DIR / "equipment")
    return ctx


def _pane(request: Request, db: Session, user: User, level: str, eq: Optional[Equipment],
          tab: str, *, headers: Optional[dict] = None) -> HTMLResponse:
    ctx = _pane_context(request, db, user, level, eq, tab)
    ctx["oob"] = True
    response = templates.TemplateResponse(request, "_equipment_pane.html", ctx)
    for key, value in (headers or {}).items():
        response.headers[key] = value
    return response


def _drawer(request: Request, db: Session, eq: Equipment, *, entry: Optional[MaintenanceEntry] = None,
            values: Optional[dict] = None, error: str = "", status_code: int = 200) -> HTMLResponse:
    machines, furnaces = eqs._names(db)
    users = db.scalars(select(User).order_by(User.full_name, User.username)).all()
    return templates.TemplateResponse(request, "_equipment_drawer.html", {
        "request": request,
        "eq": eq,
        "name": eqs.display_name(eq, machines, furnaces),
        "entry": entry,
        "v": values or {},
        "error": error,
        "users": users,
        "entry_kinds": eqs.ENTRY_KINDS,
        "units": eqs.RUNTIME_UNITS,
        "default_unit": eqs.DEFAULT_UNIT.get(eq.kind, "h"),
    }, status_code=status_code)


def _entry_values(entry: MaintenanceEntry) -> dict:
    minutes = entry.downtime_min
    return {
        "kind": entry.kind,
        "title": entry.title,
        "description": entry.description,
        "started_at": entry.started_at.strftime("%Y-%m-%dT%H:%M"),
        "ended_at": entry.ended_at.strftime("%Y-%m-%dT%H:%M") if entry.ended_at else "",
        "downtime_h": "" if minutes is None else str(minutes // 60),
        "downtime_m": "" if minutes is None else str(minutes % 60),
        "runtime_value": "" if entry.runtime_value is None else f"{entry.runtime_value:g}",
        "runtime_unit": entry.runtime_unit,
        "performer_id": entry.performer_id,
        "parts": eqs.parts_text(eqs.parts_of(entry)),
        "state": entry.state,
    }


def _export_note(db: Session, eq: Equipment) -> tuple[str, str]:
    result = eqs.export_journal(db, eq)
    if result.ok:
        return "", "success"
    return f" Дубль журналу в теку не записано: {result.error}", "warning"


# ── Сторінка й панель ───────────────────────────────────────────────────────


def _page(request: Request, db: Session, eq_id: Optional[int], tab: str):
    try:
        user, level = _gate(request, db)
        eq = _equipment(db, eq_id) if eq_id is not None else None
    except _Stop as stop:
        return stop.response
    ctx = _pane_context(request, db, user, level, eq, tab)
    ctx.update({
        "topbar_active": "equipment",
        "section_banner": admin_banner(db, user, SECTION),
        "oob": False,
        "toast_flash": request.session.pop("toast_flash", None),
    })
    return templates.TemplateResponse(request, "equipment.html", ctx)


@router.get("/equipment", response_class=HTMLResponse)
def get_equipment(request: Request, tab: str = "journal", db: Session = Depends(get_db)):
    return _page(request, db, None, tab)


@router.get("/equipment/{eq_id}", response_class=HTMLResponse)
def get_equipment_one(request: Request, eq_id: int, tab: str = "journal", db: Session = Depends(get_db)):
    return _page(request, db, eq_id, tab)


@router.get("/equipment/{eq_id}/pane", response_class=HTMLResponse)
def get_equipment_pane(request: Request, eq_id: int, tab: str = "journal", db: Session = Depends(get_db)):
    try:
        user, level = _gate(request, db)
        eq = _equipment(db, eq_id)
    except _Stop as stop:
        return stop.response
    return _pane(request, db, user, level, eq, tab)


# ── Журнал ──────────────────────────────────────────────────────────────────


@router.get("/equipment/{eq_id}/entries/new", response_class=HTMLResponse)
def get_entry_new(request: Request, eq_id: int, db: Session = Depends(get_db)):
    try:
        user, _level = _gate(request, db, eqs.WRITE)
        eq = _equipment(db, eq_id)
    except _Stop as stop:
        return stop.response
    now = datetime.now().replace(second=0, microsecond=0)
    return _drawer(request, db, eq, values={
        "kind": "planned", "started_at": now.strftime("%Y-%m-%dT%H:%M"),
        "performer_id": user.id, "state": "closed",
    })


def _form(**fields: str) -> dict[str, str]:
    return {key: (value or "") for key, value in fields.items()}


@router.post("/equipment/{eq_id}/entries", response_class=HTMLResponse)
def post_entry_new(
    request: Request,
    eq_id: int,
    kind: str = Form(""), title: str = Form(""), description: str = Form(""),
    started_at: str = Form(""), ended_at: str = Form(""),
    downtime_h: str = Form(""), downtime_m: str = Form(""),
    runtime_value: str = Form(""), runtime_unit: str = Form(""),
    performer_id: str = Form(""), parts: str = Form(""), state: str = Form("closed"),
    db: Session = Depends(get_db),
):
    try:
        user, level = _gate(request, db, eqs.WRITE)
        eq = _equipment(db, eq_id)
    except _Stop as stop:
        return stop.response
    form = _form(kind=kind, title=title, description=description, started_at=started_at,
                 ended_at=ended_at, downtime_h=downtime_h, downtime_m=downtime_m,
                 runtime_value=runtime_value, runtime_unit=runtime_unit,
                 performer_id=performer_id, parts=parts, state=state)
    try:
        data = eqs.entry_input(form, eq)
    except eqs.EquipmentError as exc:
        return _drawer(request, db, eq, values=form, error=str(exc))
    eqs.add_entry(db, eq, data, user)
    db.commit()
    note, kind_toast = _export_note(db, eq)
    return _pane(request, db, user, level, eq, "journal", headers={
        "HX-Retarget": "#eqp-pane", "HX-Reswap": "innerHTML",
        **_toast_headers("Запис додано." + note, kind_toast, {"eqp-drawer-close": True}),
    })


@router.get("/equipment/entries/{entry_id}/edit", response_class=HTMLResponse)
def get_entry_edit(request: Request, entry_id: int, db: Session = Depends(get_db)):
    try:
        _user, _level = _gate(request, db, eqs.WRITE)
        entry = _entry(db, entry_id)
        eq = _equipment(db, entry.equipment_id)
    except _Stop as stop:
        return stop.response
    if entry.deleted_at is not None or not eqs.is_current(db, entry):
        return Response(status_code=409, headers=_toast_headers(
            "Цю версію вже замінено або видалено — оновіть журнал.", "error"))
    return _drawer(request, db, eq, entry=entry, values=_entry_values(entry))


@router.post("/equipment/entries/{entry_id}", response_class=HTMLResponse)
def post_entry_edit(
    request: Request,
    entry_id: int,
    kind: str = Form(""), title: str = Form(""), description: str = Form(""),
    started_at: str = Form(""), ended_at: str = Form(""),
    downtime_h: str = Form(""), downtime_m: str = Form(""),
    runtime_value: str = Form(""), runtime_unit: str = Form(""),
    performer_id: str = Form(""), parts: str = Form(""), state: str = Form("closed"),
    db: Session = Depends(get_db),
):
    try:
        user, level = _gate(request, db, eqs.WRITE)
        old = _entry(db, entry_id)
        eq = _equipment(db, old.equipment_id)
    except _Stop as stop:
        return stop.response
    form = _form(kind=kind, title=title, description=description, started_at=started_at,
                 ended_at=ended_at, downtime_h=downtime_h, downtime_m=downtime_m,
                 runtime_value=runtime_value, runtime_unit=runtime_unit,
                 performer_id=performer_id, parts=parts, state=state)
    try:
        data = eqs.entry_input(form, eq)
        eqs.edit_entry(db, old, data, user)
        db.commit()
    except eqs.EquipmentError as exc:
        db.rollback()
        return _drawer(request, db, eq, entry=old, values=form, error=str(exc))
    except IntegrityError:
        # Хтось інший зберіг правку тієї самої версії секундою раніше:
        # унікальність `supersedes_id` не дала двом версіям замінити одну.
        db.rollback()
        return _drawer(request, db, eq, entry=old, values=form,
                       error="Запис щойно змінив інший оператор — закрийте панель і відкрийте його ще раз.")
    note, kind_toast = _export_note(db, eq)
    return _pane(request, db, user, level, eq, "journal", headers={
        "HX-Retarget": "#eqp-pane", "HX-Reswap": "innerHTML",
        **_toast_headers("Збережено нову версію запису." + note, kind_toast, {"eqp-drawer-close": True}),
    })


@router.post("/equipment/entries/{entry_id}/delete", response_class=HTMLResponse)
def post_entry_delete(request: Request, entry_id: int, reason: str = Form(""), db: Session = Depends(get_db)):
    try:
        user, level = _gate(request, db, eqs.ADMIN)
        entry = _entry(db, entry_id)
        eq = _equipment(db, entry.equipment_id)
    except _Stop as stop:
        return stop.response
    try:
        eqs.delete_entry(db, entry, reason, user)
    except eqs.EquipmentError as exc:
        return Response(status_code=422, headers=_toast_headers(str(exc), "error"))
    db.commit()
    note, kind_toast = _export_note(db, eq)
    return _pane(request, db, user, level, eq, "journal",
                 headers=_toast_headers("Запис позначено видаленим." + note, kind_toast))


@router.get("/equipment/entries/{entry_id}/versions", response_class=HTMLResponse)
def get_entry_versions(request: Request, entry_id: int, db: Session = Depends(get_db)):
    try:
        _user, _level = _gate(request, db)
        entry = _entry(db, entry_id)
    except _Stop as stop:
        return stop.response
    versions = eqs.versions_of(db, entry.root_id or entry.id)
    return templates.TemplateResponse(request, "_equipment_versions.html", {
        "request": request,
        "versions": versions,
        "people": _people(db),
        "entry_kinds": eqs.ENTRY_KINDS,
        "entry_states": eqs.ENTRY_STATES,
        "parts_of": eqs.parts_of,
        "downtime_text": eqs.downtime_text,
        "runtime_text": eqs.runtime_text,
        "root_id": entry.root_id or entry.id,
    })


@router.post("/equipment/{eq_id}/export", response_class=HTMLResponse)
def post_export(request: Request, eq_id: int, db: Session = Depends(get_db)):
    """Переписати дубль журналу зараз (після збою теки чи зміни шляху)."""
    try:
        user, level = _gate(request, db, eqs.WRITE)
        eq = _equipment(db, eq_id)
    except _Stop as stop:
        return stop.response
    result = eqs.export_journal(db, eq)
    message = ("Дубль журналу записано." if result.ok
               else f"Дубль журналу не записано: {result.error}")
    return _pane(request, db, user, level, eq, "journal",
                 headers=_toast_headers(message, "success" if result.ok else "error"))


# ── Паспорт і нове обладнання ───────────────────────────────────────────────


@router.post("/equipment/{eq_id}/passport", response_class=HTMLResponse)
def post_passport(
    request: Request,
    eq_id: int,
    name: str = Form(""), model: str = Form(""), manufacturer: str = Form(""),
    serial_no: str = Form(""), year: str = Form(""), commissioned_on: str = Form(""),
    warranty_until: str = Form(""), location: str = Form(""), status: str = Form(""),
    note: str = Form(""), tracked: str = Form(""),
    db: Session = Depends(get_db),
):
    try:
        user, level = _gate(request, db, eqs.ADMIN)
        eq = _equipment(db, eq_id)
    except _Stop as stop:
        return stop.response
    form = _form(name=name, model=model, manufacturer=manufacturer, serial_no=serial_no,
                 year=year, commissioned_on=commissioned_on, warranty_until=warranty_until,
                 location=location, status=status, note=note, tracked=tracked)
    try:
        eqs.update_passport(db, eq, form, user)
    except eqs.EquipmentError as exc:
        db.rollback()
        return Response(status_code=422, headers=_toast_headers(str(exc), "error"))
    db.commit()
    note_text, kind_toast = _export_note(db, eq)
    return _pane(request, db, user, level, eq, "passport",
                 headers=_toast_headers("Паспорт збережено." + note_text, kind_toast))


@router.post("/equipment/new")
def post_equipment_new(request: Request, kind: str = Form(""), name: str = Form(""),
                       db: Session = Depends(get_db)):
    """Паспорт без зв'язку з KuubMill (Limu, піч, якої тут немає)."""
    try:
        user, _level = _gate(request, db, eqs.ADMIN)
    except _Stop as stop:
        return stop.response
    try:
        eq = eqs.create_manual(db, kind=kind, name=name, user=user)
    except eqs.EquipmentError as exc:
        request.session["toast_flash"] = {"message": str(exc), "kind": "error"}
        return RedirectResponse("/equipment", status_code=303)
    db.commit()
    request.session["toast_flash"] = {"message": f"Додано «{eq.name}». Заповніть паспорт.", "kind": "success"}
    return RedirectResponse(f"/equipment/{eq.id}?tab=passport", status_code=303)


# ── Доступ і тека дубля (адмін KuubMill) ────────────────────────────────────


@router.post("/equipment/access", response_class=HTMLResponse)
def post_access(request: Request, user_id: int = Form(...), level: str = Form(""),
                back: int = Form(0), db: Session = Depends(get_db)):
    try:
        user, my_level = _gate(request, db, eqs.ADMIN)
        _kuubmill_admin(request, db, user)
    except _Stop as stop:
        return stop.response
    target = db.get(User, user_id)
    if target is None or level not in eqs.LEVEL_WORDS:
        return Response(status_code=422, headers=_toast_headers("Невідомий користувач або рівень.", "error"))
    eqs.set_level(db, target.id, eqs.LEVEL_WORDS[level])
    db.commit()
    clear_global_badge_cache()
    label = eqs.LEVELS.get(eqs.LEVEL_WORDS[level], "немає доступу")
    eq = db.get(Equipment, back) if back else None
    return _pane(request, db, user, my_level, eq, "access", headers=_toast_headers(
        f"{target.full_name or target.username}: {label.lower()}."))


@router.post("/equipment/dir", response_class=HTMLResponse)
def post_journal_dir(request: Request, journal_dir: str = Form(""), back: int = Form(0),
                     db: Session = Depends(get_db)):
    """Тека дубля журналу. Порожньо = типова тека в даних KuubMill. Шлях
    зберігається лише після вдалої проби запису: тека, в яку не пишеться,
    мовчки лишила б журнал без дубля."""
    try:
        user, my_level = _gate(request, db, eqs.ADMIN)
        _kuubmill_admin(request, db, user)
    except _Stop as stop:
        return stop.response
    path = journal_dir.strip()
    ok, detail = eqs.probe_dir(path)
    eq = db.get(Equipment, back) if back else None
    if not ok:
        return _pane(request, db, user, my_level, eq, "access",
                     headers=_toast_headers(f"У теку не пишеться — шлях не збережено: {detail}", "error"))
    set_setting(db, eqs.DIR_KEY, path)
    db.commit()
    return _pane(request, db, user, my_level, eq, "access",
                 headers=_toast_headers(f"Тека дубля: {detail}"))
