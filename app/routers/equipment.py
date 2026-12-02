"""Екран «Обладнання» (`/equipment`): паспорти, журнал, регламент ТО, архів файлів (Ф1–Ф3).

План і рішення власника — `EQUIPMENT_BRIEF.md` (§11 головний), макет —
`design/equipment-passport-mock.html`. Домен — `app/services/equipment.py`;
тут лише HTTP.

Доступ поіменно, три рівні (`equipment.LEVELS`): перегляд — бачить паспорти,
журнал і регламент; записи — додає й править записи (правка = нова версія) і
тисне «✓ Виконано»; адмін — паспорт, нове обладнання, видалення записів,
регламент (пункти, підтвердження чернеток). Ф3 додає між ними «файли» (додає й
качає копії, крім ліцензій) і «ліцензії» (ще й ліцензії; кожне скачування — у
журнал). Шляхи сховищ і вхідної теки — лише адмін KuubMill з довіреної адреси,
після проби запису; правило зберігання — адмін розділу. Видавати рівні й міняти теку дубля може
лише адмін KuubMill з довіреної адреси: це керування доступом і запис у
довільну теку, не облік.

Фрагменти:
  * `#eqp-pane`   — паспорт обраного обладнання (вкладки «Журнал робіт»,
                    «Регламент ТО», «Паспорт», «Доступ»); у відповідь їдуть
                    out-of-band список `#eqp-list` і банер `#eqp-attn`, щоб
                    підсвітка, лічильники й нагадування не відставали;
  * `#eqp-drawer` — бокова панель «Новий запис» / «Змінити запис».
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Optional

from fastapi import APIRouter, Depends, File, Form, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request

from app.machine_portraits import portrait_version
from app.models import Equipment, EquipmentFile, MaintenanceEntry, MaintenancePlan, StorageTarget, User
from app.platform_windows import open_folder_in_explorer
from app.routers.deps import (
    clear_global_badge_cache,
    get_current_user,
    get_db,
    is_trusted_request,
    login_redirect,
    open_folder_response,
    templates,
)
from app.routers import deps as _deps
from app.routers.section_gate import admin_banner, blocked_response
from app.services import equipment as eqs
from app.services import equipment_agent_copy as eqac
from app.services import equipment_agent_defaults as eqd
from app.services import equipment_files as eqf
from app.services import equipment_manuals as eqm
from app.services import equipment_plan as eqp
from app.services import equipment_runtime as eqrt
from app.settings_store import get_setting, set_setting

router = APIRouter()

SECTION = "equipment"
TABS = ("journal", "plan", "files", "manuals", "passport", "storage", "access")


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


def _plan(db: Session, plan_id: int) -> MaintenancePlan:
    plan = db.get(MaintenancePlan, plan_id)
    if plan is None:
        raise _Stop(Response(status_code=404, headers=_toast_headers("Такого пункту немає.", "error")))
    return plan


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
    if (tab not in TABS or (tab == "access" and getattr(user, "role", None) != eqs.KUUBMILL_ADMIN)
            or (tab == "storage" and not eqs.allows(level, eqs.ADMIN))):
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
        "attn": eqp.attention(db),
        "attn_rows": eqp.attention_rows(db),
        "storage_alerts": eqf.storage_alerts(db),
        "can_files": eqs.allows(level, eqs.FILES),
        "can_licenses": eqs.allows(level, eqs.LICENSES),
    }
    if eq is None:
        return ctx
    machines, furnaces = eqs._names(db)
    name = eqs.display_name(eq, machines, furnaces)
    entries = eqs.current_entries(db, eq.id)
    plan_items = eqp.statuses(db, eq)
    all_plans = eqp.plans_of(db, eq.id, active=None)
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
        "plan_items": plan_items,
        "plan_off": [p for p in all_plans if not p.active],
        "plan_titles": {p.id: p.title for p in all_plans},
        "plan_drafts": sum(1 for s in plan_items if s.tone == "draft"),
        "next_ts": eqp.next_due(plan_items),
        "counter": eqrt.counter(db, eq),
        "measures": eqp.MEASURES,
        "measure_names": eqp.allowed_measures(eq),
        "performer_name": lambda entry: eqp.performer_name(db, entry),
    })
    if tab == "files":
        views = eqf.file_views(db, eq.id, with_licenses=eqs.allows(level, eqs.LICENSES))
        ctx.update({
            "file_groups": eqf.by_category(views),
            "file_count": len(views),
            "categories": {k: v for k, v in eqf.CATEGORIES.items()
                           if k not in eqf.SHARED_CATEGORIES
                           and (k != eqf.LICENSES or eqs.allows(level, eqs.LICENSES))},
            "storages": eqf.storages(db),
            "replica_states": eqf.STATES,
            "inbox": eqf.inbox_items(db) if eqs.allows(level, eqs.FILES) else [],
            "inbox_dir": str(eqf.inbox_root(db) or ""),
            "max_upload_gb": eqf.MAX_UPLOAD_BYTES // 1024 ** 3,
            "size_text": eqf.size_text,
        })
        if eq.machine_id and eqs.allows(level, eqs.FILES):
            ctx.update(_agent_ctx(request, db, user, level, eq))
    if tab == "plan":
        op = next((v for v in eqm.manuals_for(db, eq, level) if v.manual.kind == "operator" and v.ready), None)
        ctx.update({"plan_manual": op.manual if op else None, "manual_page": eqm.page_of})
    if tab == "manuals":
        model, software = eqm.machine_profile(db, eq)
        ctx.update({
            "manuals": eqm.manuals_for(db, eq, level),
            "manual_model": dict(eqm.model_choices()).get(model, model),
            "manual_model_key": model,
            "manual_software": eqm.SOFTWARES.get(software, "") if software else "",
            "manual_kinds": eqm.KINDS,
            "manual_softwares": eqm.SOFTWARES,
            "manual_languages": eqm.LANGUAGES,
            "manual_models": eqm.model_choices(),
            "manual_library": eqm.library(db, level) if eqs.allows(level, eqs.ADMIN) else [],
            "models_of": eqm.models_of,
            "storages": eqf.storages(db),
            "inbox_dir": str(eqf.inbox_root(db) or ""),
            "size_text": eqf.size_text,
        })
    if tab == "storage":
        ctx.update({
            "all_storages": eqf.storages(db, enabled_only=False),
            "roles": eqf.ROLES,
            "inbox_dir": str(eqf.inbox_root(db) or ""),
            "keep": eqf.keep_versions(db),
            "retention": eqf.retention_preview(db),
            "categories": eqf.CATEGORIES,
            "equipment_names": {e.id: eqs.display_name(e, machines, furnaces) for e in db.scalars(select(Equipment))},
            "can_paths": getattr(user, "role", None) == eqs.KUUBMILL_ADMIN and is_trusted_request(request, db),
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
    plans = [p for p in eqp.plans_of(db, eq.id, active=None)
             if p.active or str(p.id) == str((values or {}).get("plan_id") or "")]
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
        "plans": plans,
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
        # Значення від лічильника лишається «не вручну», поки його не змінили.
        "runtime_auto": ("" if entry.runtime_value is None or entry.runtime_manual
                         else f"{entry.runtime_value:g}"),
        "plan_id": entry.plan_id,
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


# ── Посібники виробника ─────────────────────────────────────────────────────
# Оголошені ДО `/equipment/{eq_id}`: «manuals» — не номер обладнання.


def _manual(db: Session, manual_id: int, level: str) -> tuple:
    found = eqm.manual(db, manual_id)
    if found is None:
        raise _Stop(Response(status_code=404, headers=_toast_headers("Такого посібника немає.", "error")))
    if not eqm.can_see(found[0], level):
        raise _Stop(Response(status_code=403, headers=_toast_headers(
            "Сервісні посібники — рівень «Файли».", "error")))
    return found


def _back_pane(request: Request, db: Session, user: User, level: str, eq_id: Optional[int], *,
               headers: Optional[dict] = None) -> HTMLResponse:
    eq = db.get(Equipment, eq_id) if eq_id else None
    return _pane(request, db, user, level, eq, "manuals", headers=headers)


def _manual_meta(form: Any, prefix: str = "") -> eqm.Meta:
    def one(key: str) -> str:
        value = form.get(prefix + key)
        return str(value) if value is not None else ""

    models = form.getlist(prefix + "models") if hasattr(form, "getlist") else form.get(prefix + "models", [])
    return eqm.clean_meta({"title": one("title"), "models": list(models), "software": one("software"),
                           "kind": one("kind"), "language": one("language") or "en", "edition": one("edition"),
                           "page_offset": one("page_offset")})


@router.get("/equipment/manuals/{manual_id}", response_class=HTMLResponse)
def get_manual_view(request: Request, manual_id: int, page: int = 0, eq: int = 0, db: Session = Depends(get_db)):
    """Перегляд посібника — вбудований переглядач PDF браузера на всю сторінку,
    одразу на сторінці `page` (так пункт регламенту веде на свою сторінку)."""
    try:
        user, level = _gate(request, db)
        manual, file = _manual(db, manual_id, level)
    except _Stop as stop:
        return stop.response
    back = db.get(Equipment, eq) if eq else None
    labels = dict(eqm.model_choices())
    return templates.TemplateResponse(request, "equipment_manual.html", {
        "user": user, "topbar_active": "equipment", "section_banner": admin_banner(db, user, SECTION),
        "manual": manual, "file": file, "page": max(page, 0), "back": back,
        "pdf_page": eqm.pdf_page(manual, page) if page > 0 else 0,
        "models_text": ", ".join(labels.get(m, m) for m in eqm.models_of(manual)),
        "kinds": eqm.KINDS, "softwares": eqm.SOFTWARES,
        "ready": eqf.download_path(db, file) is not None, "size_text": eqf.size_text,
    })


@router.get("/equipment/manuals/{manual_id}/pdf")
def get_manual_pdf(request: Request, manual_id: int, db: Session = Depends(get_db)):
    """Сам PDF — inline (браузер показує, а не качає)."""
    try:
        user, level = _gate(request, db)
        _manual_row, file = _manual(db, manual_id, level)
    except _Stop as stop:
        return stop.response
    path = eqf.download_path(db, file)
    if path is None:
        return Response("Жодної звіреної копії зараз не видно — сховища недоступні або файл ще копіюється.",
                        status_code=409, media_type="text/plain; charset=utf-8")
    eqf.note_download(db, file, user, request.client.host if request.client else "?")
    db.commit()
    return FileResponse(path, filename=file.name, media_type="application/pdf", content_disposition_type="inline")


@router.post("/equipment/manuals/upload", response_class=HTMLResponse)
def post_manual_upload(
    request: Request, upload: UploadFile = File(...), eq_id: int = Form(0),
    title: str = Form(""), models: list[str] = Form([]), software: str = Form(""), kind: str = Form(""),
    language: str = Form("en"), edition: str = Form(""), page_offset: str = Form("0"),
    db: Session = Depends(get_db),
):
    """Додати посібник — рівень «адмін» розділу; файл іде в сховища Ф3."""
    try:
        user, level = _gate(request, db, eqs.ADMIN)
    except _Stop as stop:
        return stop.response
    try:
        meta = eqm.clean_meta({"title": title or (upload.filename or "").rsplit(".", 1)[0], "models": models,
                               "software": software, "kind": kind, "language": language, "edition": edition,
                               "page_offset": page_offset})
        manual = eqm.add_upload(db, name=upload.filename or "", stream=upload.file, meta=meta, user=user)
    except eqm.ManualError as exc:
        db.rollback()
        return _back_pane(request, db, user, level, eq_id, headers=_toast_headers(str(exc), "error"))
    db.commit()
    return _back_pane(request, db, user, level, eq_id, headers=_toast_headers(
        f"«{manual.title}» додано. Друга копія — у фоні."))


@router.get("/equipment/manuals/import/candidates", response_class=HTMLResponse)
def get_manual_import(request: Request, eq_id: int = 0, db: Session = Depends(get_db)):
    """«Розібрати вхідну теку»: пропозиція моделі, типу, мови й редакції — на
    підтвердження людиною; нічого не реєструє."""
    try:
        _user, _level = _gate(request, db, eqs.ADMIN)
    except _Stop as stop:
        return stop.response
    return templates.TemplateResponse(request, "_equipment_manual_import.html", {
        "request": request, "eq_id": eq_id, "candidates": eqm.import_candidates(db),
        "inbox_dir": str(eqf.inbox_root(db) or ""), "kinds": eqm.KINDS, "softwares": eqm.SOFTWARES,
        "languages": eqm.LANGUAGES, "model_choices": eqm.model_choices(), "size_text": eqf.size_text,
    })


@router.post("/equipment/manuals/import", response_class=HTMLResponse)
async def post_manual_import(request: Request, db: Session = Depends(get_db)):
    """Підтверджені рядки розбору → облік; перенос і дві копії — воркер Ф3."""
    form = await request.form()

    def work() -> Response:
        try:
            user, level = _gate(request, db, eqs.ADMIN)
        except _Stop as stop:
            return stop.response
        eq_id = int(str(form.get("eq_id") or 0) or 0)
        picked = [str(v) for v in form.getlist("pick")]
        if not picked:
            return _back_pane(request, db, user, level, eq_id, headers=_toast_headers(
                "Не позначено жодного файла.", "error"))
        added, problems = 0, []
        for index in picked:
            item = str(form.get(f"item_{index}") or "")
            try:
                meta = _manual_meta(form, f"m{index}_")
                eqm.register_import(db, item, meta, user)
                added += 1
            except eqm.ManualError as exc:
                problems.append(str(exc))
        if problems and not added:
            db.rollback()
            return _back_pane(request, db, user, level, eq_id, headers=_toast_headers("; ".join(problems)[:400], "error"))
        db.commit()
        tail = f" Не взято: {'; '.join(problems)}"[:300] if problems else ""
        return _back_pane(request, db, user, level, eq_id, headers=_toast_headers(
            f"Прийнято посібників: {added}. Перенос у сховища й друга копія — у фоні.{tail}",
            "warning" if problems else "success"))

    return await run_in_threadpool(work)


@router.post("/equipment/manuals/{manual_id}/edit", response_class=HTMLResponse)
def post_manual_edit(
    request: Request, manual_id: int, eq_id: int = Form(0),
    title: str = Form(""), models: list[str] = Form([]), software: str = Form(""), kind: str = Form(""),
    language: str = Form("en"), edition: str = Form(""), page_offset: str = Form("0"),
    db: Session = Depends(get_db),
):
    try:
        user, level = _gate(request, db, eqs.ADMIN)
        manual, _file = _manual(db, manual_id, level)
    except _Stop as stop:
        return stop.response
    try:
        meta = eqm.clean_meta({"title": title, "models": models, "software": software, "kind": kind,
                               "language": language, "edition": edition, "page_offset": page_offset})
    except eqm.ManualError as exc:
        return _back_pane(request, db, user, level, eq_id, headers=_toast_headers(str(exc), "error"))
    eqm.update(db, manual, meta)
    db.commit()
    return _back_pane(request, db, user, level, eq_id, headers=_toast_headers(f"«{manual.title}» збережено."))


@router.post("/equipment/manuals/{manual_id}/remove", response_class=HTMLResponse)
def post_manual_remove(request: Request, manual_id: int, eq_id: int = Form(0), db: Session = Depends(get_db)):
    """Прибрати з бібліотеки; файл у сховищах лишається (видно без KuubMill)."""
    try:
        user, level = _gate(request, db, eqs.ADMIN)
        manual, _file = _manual(db, manual_id, level)
    except _Stop as stop:
        return stop.response
    title = manual.title
    eqm.remove(db, manual, user)
    db.commit()
    return _back_pane(request, db, user, level, eq_id, headers=_toast_headers(f"«{title}» прибрано з бібліотеки."))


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
    values: dict = {
        "kind": "planned", "started_at": now.strftime("%Y-%m-%dT%H:%M"),
        "performer_id": user.id, "state": "closed",
    }
    # Напрацювання підставляє лічильник (бриф §4.2); змінене руками стане «вручну».
    snap = eqrt.snapshot(db, eq, now)
    if snap is not None:
        values.update({"runtime_value": f"{snap[0]:g}", "runtime_auto": f"{snap[0]:g}",
                       "runtime_unit": snap[1]})
    return _drawer(request, db, eq, values=values)


def _form(**fields: str) -> dict[str, str]:
    return {key: (value or "") for key, value in fields.items()}


def _checked_input(db: Session, form: dict[str, str], eq: Equipment) -> eqs.EntryInput:
    data = eqs.entry_input(form, eq)
    if data.plan_id is not None:
        plan = db.get(MaintenancePlan, data.plan_id)
        if plan is None or plan.equipment_id != eq.id:
            raise eqs.EquipmentError("Пункт регламенту не цього обладнання.")
    return data


@router.post("/equipment/{eq_id}/entries", response_class=HTMLResponse)
def post_entry_new(
    request: Request,
    eq_id: int,
    kind: str = Form(""), title: str = Form(""), description: str = Form(""),
    started_at: str = Form(""), ended_at: str = Form(""),
    downtime_h: str = Form(""), downtime_m: str = Form(""),
    runtime_value: str = Form(""), runtime_unit: str = Form(""),
    performer_id: str = Form(""), parts: str = Form(""), state: str = Form("closed"),
    plan_id: str = Form(""), runtime_auto: str = Form(""),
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
                 performer_id=performer_id, parts=parts, state=state,
                 plan_id=plan_id, runtime_auto=runtime_auto)
    try:
        data = _checked_input(db, form, eq)
    except eqs.EquipmentError as exc:
        return _drawer(request, db, eq, values=form, error=str(exc))
    eqs.add_entry(db, eq, data, user)
    db.commit()
    clear_global_badge_cache()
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
    plan_id: str = Form(""), runtime_auto: str = Form(""),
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
                 performer_id=performer_id, parts=parts, state=state,
                 plan_id=plan_id, runtime_auto=runtime_auto)
    try:
        data = _checked_input(db, form, eq)
        eqs.edit_entry(db, old, data, user)
        db.commit()
        clear_global_badge_cache()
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
    clear_global_badge_cache()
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


# ── Регламент ТО (Ф2) ───────────────────────────────────────────────────────


def _plan_pane(request: Request, db: Session, user: User, level: str, eq: Equipment,
               message: str, kind: str = "success") -> HTMLResponse:
    # Бейдж рейки й банер мусять одразу побачити зміну строків.
    clear_global_badge_cache()
    return _pane(request, db, user, level, eq, "plan", headers=_toast_headers(message, kind))


def _plan_form(title: str, measure: str, interval: str, warn_before: str,
               instruction: str, start_on: str) -> dict[str, str]:
    return _form(title=title, measure=measure, interval=interval, warn_before=warn_before,
                 instruction=instruction, start_on=start_on)


@router.post("/equipment/{eq_id}/plans/starters", response_class=HTMLResponse)
def post_plan_starters(request: Request, eq_id: int, db: Session = Depends(get_db)):
    """Стартові пункти на тип обладнання — ЧЕРНЕТКОЮ (власник 01.12.26)."""
    try:
        user, level = _gate(request, db, eqs.ADMIN)
        eq = _equipment(db, eq_id)
    except _Stop as stop:
        return stop.response
    added = eqp.add_starters(db, eq, user)
    db.commit()
    if not added:
        return _plan_pane(request, db, user, level, eq, "Пункти вже є — стартові не додаю.", "warning")
    return _plan_pane(request, db, user, level, eq,
                      f"Додано {added} пункт(ів) чернеткою. Поправте інтервали й підтвердіть — до того вони не нагадують.")


@router.post("/equipment/{eq_id}/plans", response_class=HTMLResponse)
def post_plan_new(
    request: Request, eq_id: int,
    title: str = Form(""), measure: str = Form("days"), interval: str = Form(""),
    warn_before: str = Form(""), instruction: str = Form(""), start_on: str = Form(""),
    db: Session = Depends(get_db),
):
    try:
        user, level = _gate(request, db, eqs.ADMIN)
        eq = _equipment(db, eq_id)
    except _Stop as stop:
        return stop.response
    try:
        data = eqp.plan_input(_plan_form(title, measure, interval, warn_before, instruction, start_on), eq)
    except eqp.PlanError as exc:
        return Response(status_code=422, headers=_toast_headers(str(exc), "error"))
    eqp.create_plan(db, eq, data, user)
    db.commit()
    return _plan_pane(request, db, user, level, eq, f"Пункт «{data['title']}» додано.")


@router.post("/equipment/{eq_id}/plans/confirm-all", response_class=HTMLResponse)
def post_plan_confirm_all(request: Request, eq_id: int, db: Session = Depends(get_db)):
    try:
        user, level = _gate(request, db, eqs.ADMIN)
        eq = _equipment(db, eq_id)
    except _Stop as stop:
        return stop.response
    count = sum(1 for plan in eqp.plans_of(db, eq.id) if eqp.confirm(plan, user))
    db.commit()
    return _plan_pane(request, db, user, level, eq, f"Підтверджено пунктів: {count}. Тепер вони нагадують.")


@router.post("/equipment/plans/{plan_id}", response_class=HTMLResponse)
def post_plan_edit(
    request: Request, plan_id: int,
    title: str = Form(""), measure: str = Form("days"), interval: str = Form(""),
    warn_before: str = Form(""), instruction: str = Form(""), start_on: str = Form(""),
    db: Session = Depends(get_db),
):
    try:
        user, level = _gate(request, db, eqs.ADMIN)
        plan = _plan(db, plan_id)
        eq = _equipment(db, plan.equipment_id)
    except _Stop as stop:
        return stop.response
    try:
        data = eqp.plan_input(_plan_form(title, measure, interval, warn_before, instruction, start_on), eq)
    except eqp.PlanError as exc:
        return Response(status_code=422, headers=_toast_headers(str(exc), "error"))
    eqp.update_plan(db, plan, data, user)
    db.commit()
    return _plan_pane(request, db, user, level, eq, f"Пункт «{plan.title}» збережено.")


@router.post("/equipment/plans/{plan_id}/confirm", response_class=HTMLResponse)
def post_plan_confirm(request: Request, plan_id: int, db: Session = Depends(get_db)):
    try:
        user, level = _gate(request, db, eqs.ADMIN)
        plan = _plan(db, plan_id)
        eq = _equipment(db, plan.equipment_id)
    except _Stop as stop:
        return stop.response
    eqp.confirm(plan, user)
    db.commit()
    return _plan_pane(request, db, user, level, eq, f"«{plan.title}» підтверджено — тепер нагадує.")


@router.post("/equipment/plans/{plan_id}/active", response_class=HTMLResponse)
def post_plan_active(request: Request, plan_id: int, active: str = Form(""), db: Session = Depends(get_db)):
    """Вимкнути / повернути пункт. Слово `on`/`off`, бо порожнє = «поля не було» (§14)."""
    try:
        user, level = _gate(request, db, eqs.ADMIN)
        plan = _plan(db, plan_id)
        eq = _equipment(db, plan.equipment_id)
    except _Stop as stop:
        return stop.response
    if active not in ("on", "off"):
        return Response(status_code=422, headers=_toast_headers("Невідома дія.", "error"))
    eqp.set_active(plan, active == "on", user)
    db.commit()
    return _plan_pane(request, db, user, level, eq,
                      f"«{plan.title}» {'повернуто' if active == 'on' else 'вимкнено'}.")


@router.post("/equipment/plans/{plan_id}/done", response_class=HTMLResponse)
def post_plan_done(request: Request, plan_id: int, db: Session = Depends(get_db)):
    """«✓ Виконано»: один клік = готовий запис журналу (бриф §4.2)."""
    try:
        user, level = _gate(request, db, eqs.WRITE)
        plan = _plan(db, plan_id)
        eq = _equipment(db, plan.equipment_id)
    except _Stop as stop:
        return stop.response
    if not plan.active:
        return Response(status_code=409, headers=_toast_headers("Пункт вимкнено.", "error"))
    entry = eqp.mark_done(db, plan, eq, user)
    db.commit()
    note, kind_toast = _export_note(db, eq)
    return _plan_pane(request, db, user, level, eq,
                      f"Записано: «{plan.title}» (запис №{entry.root_id}). Деталі — у журналі, «Змінити»." + note,
                      kind_toast)


# ── Файли й копії (Ф3) ──────────────────────────────────────────────────────


def _file(db: Session, file_id: int) -> EquipmentFile:
    file = db.get(EquipmentFile, file_id)
    if file is None or file.removed_at is not None:
        raise _Stop(Response(status_code=404, headers=_toast_headers("Такого файлу немає.", "error")))
    return file


def _file_gate(request: Request, db: Session, file: Optional[EquipmentFile] = None,
               category: str = "") -> tuple[User, str]:
    """Файли — рівень «файли»; ліцензії — рівень «ліцензії» і лише з довіреної адреси."""
    user, level = _gate(request, db, eqs.FILES)
    if (file is not None and file.category == eqf.LICENSES) or category == eqf.LICENSES:
        if not eqs.allows(level, eqs.LICENSES):
            raise _Stop(Response(status_code=403, headers=_toast_headers(
                "Ліцензії й ключі — окремий рівень доступу «Ліцензії».", "error")))
        if not is_trusted_request(request, db):
            raise _Stop(Response(status_code=403, headers=_toast_headers(
                "Ліцензії — лише з довіреної адреси.", "error")))
    return user, level


@router.post("/equipment/{eq_id}/files", response_class=HTMLResponse)
def post_file_upload(
    request: Request, eq_id: int,
    upload: UploadFile = File(...), category: str = Form(""), note: str = Form(""),
    before_update: str = Form(""),
    db: Session = Depends(get_db),
):
    """Звичайний `def`: запис файлу йде в пулі потоків, не на event loop."""
    try:
        eq = _equipment(db, eq_id)
        user, level = _file_gate(request, db, category=category)
    except _Stop as stop:
        return stop.response
    try:
        file = eqf.store_upload(db, eq, name=upload.filename or "", category=category, note=note,
                                before_update=before_update == "yes", stream=upload.file, user=user)
    except eqf.FileError as exc:
        db.rollback()
        return _pane(request, db, user, level, eq, "files", headers=_toast_headers(str(exc), "error"))
    db.commit()
    return _pane(request, db, user, level, eq, "files", headers=_toast_headers(
        f"«{file.name}» збережено в основне сховище. Друга копія — у фоні, до звірки файл «копіюється»."))


@router.post("/equipment/{eq_id}/inbox", response_class=HTMLResponse)
def post_file_inbox(
    request: Request, eq_id: int,
    item: str = Form(""), category: str = Form(""), note: str = Form(""), before_update: str = Form(""),
    db: Session = Depends(get_db),
):
    try:
        eq = _equipment(db, eq_id)
        user, level = _file_gate(request, db, category=category)
    except _Stop as stop:
        return stop.response
    try:
        file = eqf.register_inbox(db, eq, item_name=item, category=category, note=note,
                                  before_update=before_update == "yes", user=user)
    except eqf.FileError as exc:
        db.rollback()
        return _pane(request, db, user, level, eq, "files", headers=_toast_headers(str(exc), "error"))
    db.commit()
    return _pane(request, db, user, level, eq, "files", headers=_toast_headers(
        f"«{file.name}» прийнято. Перенос і дві копії — у фоні; великий файл — хвилини."))


@router.get("/equipment/files/{file_id}/download")
def get_file_download(request: Request, file_id: int, db: Session = Depends(get_db)):
    try:
        file = _file(db, file_id)
        user, _level = _file_gate(request, db, file)
    except _Stop as stop:
        return stop.response
    path = eqf.download_path(db, file)
    if path is None:
        return Response("Жодної звіреної копії зараз не видно — сховища недоступні або файл ще копіюється.",
                        status_code=409, media_type="text/plain; charset=utf-8")
    eqf.note_download(db, file, user, request.client.host if request.client else "?")
    db.commit()
    return FileResponse(path, filename=file.name, media_type="application/octet-stream")


@router.post("/equipment/files/{file_id}/verify", response_class=HTMLResponse)
def post_file_verify(request: Request, file_id: int, db: Session = Depends(get_db)):
    try:
        file = _file(db, file_id)
        user, level = _file_gate(request, db, file)
        # Спільний файл (посібник моделі) обладнання не має — панель «Посібники».
        eq = _equipment(db, file.equipment_id) if file.equipment_id is not None else None
    except _Stop as stop:
        return stop.response
    eqf.verify_now(db, file, user)
    db.commit()
    return _pane(request, db, user, level, eq, "files" if eq is not None else "manuals", headers=_toast_headers(
        "Звірку обох копій замовлено — результат за хвилину-дві."))


@router.post("/equipment/files/{file_id}/open")
def post_file_open(request: Request, file_id: int, db: Session = Depends(get_db)):
    """«Відкрити теку»: з цього ПК — Провідник, з мережі — шлях для копіювання."""
    try:
        file = _file(db, file_id)
        _file_gate(request, db, file)
    except _Stop as stop:
        return stop.response
    path = eqf.download_path(db, file)
    if path is None:
        return Response(status_code=409, headers=_toast_headers("Звіреної копії зараз не видно.", "error"))
    return open_folder_response(request, db, path.parent, opener=open_folder_in_explorer,
                                log_label="equipment file")


# ── Автокопія агентом (Ф4) ──────────────────────────────────────────────────


def _agent_ctx(request: Request, db: Session, user: User, level: str, eq: Equipment, *,
               preview: Optional[dict] = None, error: str = "") -> dict:
    ac = eqac.view(db, eq)
    ac.update({
        "preview": preview,
        "error": error,
        "can_run": eqs.allows(level, eqs.ADMIN),
        "can_paths": getattr(user, "role", None) == eqs.KUUBMILL_ADMIN and is_trusted_request(request, db),
    })
    return {"agent_copy": ac, "size_text": eqf.size_text}


def _agent_block(request: Request, db: Session, user: User, level: str, eq: Equipment, *,
                 preview: Optional[dict] = None, error: str = "", headers: Optional[dict] = None) -> HTMLResponse:
    ctx = {"request": request, "eq": eq, **_agent_ctx(request, db, user, level, eq, preview=preview, error=error)}
    response = templates.TemplateResponse(request, "_equipment_agent_copy.html", ctx)
    for key, value in (headers or {}).items():
        response.headers[key] = value
    return response


@router.get("/equipment/{eq_id}/agent-copy", response_class=HTMLResponse)
def get_agent_copy(request: Request, eq_id: int, was: int = 0, db: Session = Depends(get_db)):
    """Блок автокопії; поки копія йде, він опитує себе. Щойно скінчилась —
    уся панель (з'явився новий файл у списку)."""
    try:
        eq = _equipment(db, eq_id)
        user, level = _gate(request, db, eqs.FILES)
    except _Stop as stop:
        return stop.response
    if was and not eqac.is_running(eq.id):
        cfg = eqac.config_of(db, eq.id)
        note = cfg.last_note if cfg else ""
        failed = cfg is not None and cfg.last_state in ("error", "wait")
        return _pane(request, db, user, level, eq, "files", headers={
            "HX-Retarget": "#eqp-pane", "HX-Reswap": "innerHTML",
            **_toast_headers(f"Автокопія: {note}" if note else "Автокопія завершилась.",
                             "error" if failed else "success"),
        })
    return _agent_block(request, db, user, level, eq)


@router.post("/equipment/{eq_id}/agent-copy", response_class=HTMLResponse)
def post_agent_copy(request: Request, eq_id: int, folders: str = Form(""), with_certs: str = Form(""),
                    interval_days: int = Form(eqac.DEFAULT_INTERVAL), enabled: str = Form(""),
                    db: Session = Depends(get_db)):
    """Теки й розклад — лише адмін KuubMill з довіреної адреси (це теки на ПК верстата).
    Галочки шлють `yes`; форма завжди шле всі поля разом."""
    try:
        eq = _equipment(db, eq_id)
        user, level = _gate(request, db, eqs.ADMIN)
        _kuubmill_admin(request, db, user)
    except _Stop as stop:
        return stop.response
    try:
        cfg = eqac.save_config(db, eq, enabled=enabled == "yes", folders_raw=folders,
                               with_certs=with_certs == "yes", interval_days=interval_days, user=user)
    except eqac.CopyError as exc:
        db.rollback()
        return _agent_block(request, db, user, level, eq, error=str(exc))
    db.commit()
    return _agent_block(request, db, user, level, eq, headers=_toast_headers(
        "Автокопію збережено: " + ("за розкладом, не під час фрезерування." if cfg.enabled else "лише кнопкою.")))


@router.post("/equipment/{eq_id}/agent-copy/preview", response_class=HTMLResponse)
def post_agent_copy_preview(request: Request, eq_id: int, db: Session = Depends(get_db)):
    """«Що ввійде»: агент лише перелічує файли, вмісту не читає."""
    try:
        eq = _equipment(db, eq_id)
        user, level = _gate(request, db, eqs.ADMIN)
        _kuubmill_admin(request, db, user)
    except _Stop as stop:
        return stop.response
    cfg = eqac.config_of(db, eq.id)
    folders = eqac.folders_of(cfg)
    if not folders:
        return _agent_block(request, db, user, level, eq, error="Тек для копії не задано.")
    try:
        found = eqac.preview(eqac.target_for(db, eq), folders, with_certs=bool(cfg and cfg.with_certs),
                             skip_ext=(cfg.skip_ext if cfg else "") or "")
    except eqac.CopyError as exc:
        return _agent_block(request, db, user, level, eq, error=str(exc))
    return _agent_block(request, db, user, level, eq, preview=found)


@router.post("/equipment/{eq_id}/agent-copy/defaults", response_class=HTMLResponse)
def post_agent_copy_defaults(request: Request, eq_id: int, db: Session = Depends(get_db)):
    """«Підставити типові»: агент перелічує файли, KuubMill впізнає систему
    верстата й записує лише наявні теки (те саме, що робить воркер сам)."""
    try:
        eq = _equipment(db, eq_id)
        user, level = _gate(request, db, eqs.ADMIN)
        _kuubmill_admin(request, db, user)
    except _Stop as stop:
        return stop.response
    try:
        found = eqac.detect(db, eq)
        eqac.apply_defaults(db, eq, found, user=user)
    except eqac.CopyError as exc:
        db.rollback()
        return _agent_block(request, db, user, level, eq, error=str(exc))
    db.commit()
    return _agent_block(request, db, user, level, eq, headers=_toast_headers(
        f"Типові теки ({found.title}): {len(found.folders)}, раз на {eqd.DEFAULT_INTERVAL_DAYS} дн."))


@router.post("/equipment/{eq_id}/agent-copy/run", response_class=HTMLResponse)
def post_agent_copy_run(request: Request, eq_id: int, db: Session = Depends(get_db)):
    """«Копіювати зараз» — окремим потоком; блок далі опитує себе сам."""
    try:
        eq = _equipment(db, eq_id)
        user, level = _gate(request, db, eqs.ADMIN)
    except _Stop as stop:
        return stop.response
    if not eqac.folders_of(eqac.config_of(db, eq.id)):
        return _agent_block(request, db, user, level, eq, error="Тек для копії не задано.")
    # Фабрика сесій — з модуля deps у момент виклику (тести підміняють саме її).
    started = eqac.start(lambda: _deps.SessionLocal(), eq.id, user.id)
    return _agent_block(request, db, user, level, eq, headers=_toast_headers(
        "Копію почато: агент читає теки, KuubMill звіряє й кладе в сховища." if started
        else "Копія вже йде.", "success" if started else "error"))


# ── Сховища, вхідна тека, правило зберігання ───────────────────────────────


def _storage_pane(request: Request, db: Session, user: User, level: str, back: int,
                  message: str, kind: str = "success") -> HTMLResponse:
    eq = db.get(Equipment, back) if back else None
    return _pane(request, db, user, level, eq, "storage", headers=_toast_headers(message, kind))


@router.post("/equipment/storage", response_class=HTMLResponse)
def post_storage(request: Request, storage_id: int = Form(0), name: str = Form(""), path: str = Form(""),
                 role: str = Form("mirror"), back: int = Form(0), db: Session = Depends(get_db)):
    """Нове сховище або зміна — лише адмін KuubMill, лише після проби запису."""
    try:
        user, level = _gate(request, db, eqs.ADMIN)
        _kuubmill_admin(request, db, user)
    except _Stop as stop:
        return stop.response
    storage = db.get(StorageTarget, storage_id) if storage_id else None
    try:
        saved = eqf.save_storage(db, storage=storage, name=name, path=path, role=role, user=user)
    except eqf.FileError as exc:
        db.rollback()
        return _storage_pane(request, db, user, level, back, str(exc), "error")
    db.commit()
    return _storage_pane(request, db, user, level, back,
                         f"Сховище «{saved.name}» збережено: запис перевірено. Копії доженуться у фоні.")


@router.post("/equipment/storage/{storage_id}/check", response_class=HTMLResponse)
def post_storage_check(request: Request, storage_id: int, back: int = Form(0), db: Session = Depends(get_db)):
    try:
        user, level = _gate(request, db, eqs.ADMIN)
    except _Stop as stop:
        return stop.response
    storage = db.get(StorageTarget, storage_id)
    if storage is None:
        return Response(status_code=404, headers=_toast_headers("Такого сховища немає.", "error"))
    # Кнопка адміна — дія людини: тека й позначка створюються наново.
    ok = eqf.recheck_storage(storage, repair=True)
    db.commit()
    return _storage_pane(request, db, user, level, back,
                         f"«{storage.name}»: {'запис працює' if ok else 'недоступне — ' + storage.last_probe_detail}",
                         "success" if ok else "error")


@router.post("/equipment/storage/{storage_id}/enabled", response_class=HTMLResponse)
def post_storage_enabled(request: Request, storage_id: int, enabled: str = Form(""), back: int = Form(0),
                         db: Session = Depends(get_db)):
    """Вимкнути / увімкнути. Слово `on`/`off`: порожнє = «поля не було» (§14).
    Вимкнення нічого не стирає — файли лишаються на місці."""
    try:
        user, level = _gate(request, db, eqs.ADMIN)
        _kuubmill_admin(request, db, user)
    except _Stop as stop:
        return stop.response
    storage = db.get(StorageTarget, storage_id)
    if storage is None or enabled not in ("on", "off"):
        return Response(status_code=422, headers=_toast_headers("Невідоме сховище або дія.", "error"))
    storage.enabled = enabled == "on"
    if storage.enabled:
        eqf.ensure_replicas(db)
    db.commit()
    return _storage_pane(request, db, user, level, back,
                         f"«{storage.name}» {'увімкнено' if storage.enabled else 'вимкнено — файли на ньому лишились'}.")


@router.post("/equipment/inbox-dir", response_class=HTMLResponse)
def post_inbox_dir(request: Request, inbox_dir: str = Form(""), back: int = Form(0), db: Session = Depends(get_db)):
    try:
        user, level = _gate(request, db, eqs.ADMIN)
        _kuubmill_admin(request, db, user)
    except _Stop as stop:
        return stop.response
    ok, detail = eqf.probe_inbox(inbox_dir)
    if not ok:
        return _storage_pane(request, db, user, level, back, f"У теку не пишеться — не збережено: {detail}", "error")
    set_setting(db, eqf.INBOX_KEY, inbox_dir.strip())
    db.commit()
    return _storage_pane(request, db, user, level, back, f"Вхідна тека: {detail}")


@router.post("/equipment/retention/keep", response_class=HTMLResponse)
def post_retention_keep(request: Request, keep: str = Form(""), back: int = Form(0), db: Session = Depends(get_db)):
    try:
        user, level = _gate(request, db, eqs.ADMIN)
    except _Stop as stop:
        return stop.response
    try:
        value = eqf.set_keep_versions(db, keep)
    except eqf.FileError as exc:
        return Response(status_code=422, headers=_toast_headers(str(exc), "error"))
    db.commit()
    return _storage_pane(request, db, user, level, back,
                         f"Тримати {value} останніх версій кожної категорії. Нічого не прибрано — лише кнопкою нижче.")


@router.post("/equipment/retention/apply", response_class=HTMLResponse)
def post_retention_apply(request: Request, file_id: list[int] = Form(default=[]), back: int = Form(0),
                         db: Session = Depends(get_db)):
    """Прибрати ПОКАЗАНІ адміну версії з усіх сховищ (бриф §2 п.4, §5).
    Звичайний `def`: видалення з шари йде в пулі потоків."""
    try:
        user, level = _gate(request, db, eqs.ADMIN)
    except _Stop as stop:
        return stop.response
    removed, problems = eqf.apply_retention(db, file_id, user)
    db.commit()
    message = f"Прибрано версій: {removed}."
    if problems:
        message += " Не прибрано: " + "; ".join(problems[:3])
    return _storage_pane(request, db, user, level, back, message, "warning" if problems else "success")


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
