"""Черга робіт — основний екран, за яким оператор проводить 90% часу.

Показує всі незавершені роботи обох джерел (лабораторія і пошта) незалежно
від дня, з фільтрами-чіпами, смужкою днів і бічною панеллю стану синку.

Тут же ручні дії над самою синхронізацією: пауза, разовий синк і одноразовий
імпорт усієї історії таблиці.
"""

import json
from typing import Annotated
from urllib.parse import parse_qs, urlsplit

from fastapi import APIRouter, Depends, Form, HTTPException, Query
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload
from starlette.requests import Request

from app import perf, sync_control
from app.models import Order
from app.order_folder import (
    attach_export_folder_uris,
    attach_job_code_folder_uris,
)
from app.routers.section_gate import blocked_response
from app.routers.deps import (
    get_current_user,
    is_trusted_request, TRUSTED_ONLY_DETAIL,
    toast_response,
    login_redirect,
    get_db,
    templates,
)
from app.services.system_load import snapshot as system_load_snapshot
from app.services.config_state import sheets_configured
from app.services.order_dates import parse_sheet_tab
from app.services.sum3d_capture import scan_projects as scan_sum3d_projects
from app.settings_store import get_sum3d_projects_path
from app.services.focus import focused_ids, recently_taken_ids
from app.services.queue import queue_sync_summary
# Уся доменна збірка екрана черги переїхала в сервіс (CLAUDE.md §14).
# `live_sync_status` лишається доступним і як атрибут ЦЬОГО модуля: його
# використовує роут /sheets/state нижче, а app/routers/deps.py імпортує його
# саме звідси.
from app.services.queue_view import (
    build_queue_view,
    live_sync_status,
)
from app.services import sheet_stuck_writes
from app.sheet_sync_service import (
    SheetSyncError,
    header_mismatch_pending,
    mass_vanish_pending,
    pop_import_flash,
    start_background_import,
    summary_message,
    sync_google_sheets,
    tab_year_typo,
)
from app.statuses import STATUSES
from app.sync_control import SYNC_SPEED_PRESETS

router = APIRouter()


@router.get("/", response_class=HTMLResponse)
def get_queue(
    request: Request,
    period: str = "today",
    # Відкриття черги без фільтра (рейка, вхід, пряма адреса) — одразу «Можна
    # брати» (власник 29.09.26). Чип «Усі» шле ready=all явно, тож вибір
    # оператора цим не перебивається; дії з рядками повертають через
    # back_to_queue з тими самими фільтрами.
    ready: str = "can_take",
    source: str = "all",
    overdue: str = "0",
    # «Мої зараз»: mine=1 лишає в таблиці лише мій робочий набір. Назва саме
    # `mine`, бо `focus` у цьому роуті ВЖЕ зайнятий — ним «Останні дії»
    # передають id рядка, на який треба проскролити. Значення мусить
    # потрапити і в rows_qs, інакше перший же 15-секундний тік полла
    # поверне приховані рядки назад.
    mine: str = "",
    # `date` (query key) can't be the python parameter name — it would
    # shadow the `date` class imported at module level and used throughout
    # this function (`date.today()` etc). `Annotated` keeps the *default*
    # value a plain `""`/`None` (not a `Query(...)` sentinel object), so
    # calling `get_queue(...)` directly in tests — the established pattern
    # in this file, see tests/test_mail_queue_backend.py — still works
    # without going through FastAPI's request-parsing layer.
    date_param: Annotated[str, Query(alias="date")] = "",
    date_page: int | None = None,
    sort: str = "",
    # `dir` (query key) is kept off the python parameter name so it doesn't
    # shadow the `dir()` builtin anywhere in this function's body — same
    # spirit as the `date`/`date_param` split above.
    sort_dir: Annotated[str, Query(alias="dir")] = "asc",
    # `partial=rows` returns only the queue-rows fragment (for the 15s HTMX
    # poll that keeps the table in step with the sheet without a full reload).
    partial: str = "",
    # Order id the page should scroll to and highlight once loaded — set by the
    # «Останні дії» popup when the action it points at lives on another day tab
    # or behind different filters, so the jump survives the navigation.
    focus: str = "",
    # Скільки рядків малювати: «Показати ще» під таблицею шле більший limit
    # (сторінка рядків — app/services/queue_view.py, QUEUE_ROWS_PAGE).
    limit: int | None = None,
    db: Session = Depends(get_db),
):
    """Тонкий роут: розібрати рядок запиту, покликати сервіс, віддати шаблон.

    Уся доменна частина екрана (перевірка фільтрів, вибірка, бакети днів,
    сортування, шпильки «мої зараз», KPI, смужка днів) живе в
    `app/services/queue_view.py::build_queue_view` — CLAUDE.md §14: що бачить
    Request, те роутер; решта — сервіс.
    """
    user = get_current_user(request, db)
    if user is None:
        return login_redirect(request)

    # Розділ може бути зачинений адміністратором (Налаштування → Доступ до
    # розділів): не-адмін бачить екран-блокатор, адмін — сам розділ.
    blocked = blocked_response(request, db, user, "queue")
    if blocked is not None:
        return blocked

    # Зміна фільтра приходить як boosted-запит смуги (_queue_sidebar, hx-boost):
    # віддаємо ЛЕГКИЙ фрагмент (partial="filters") — #queue-rows + OOB смуга й
    # лічильники, без важких віджетів, — щоб перемикання вкладок було швидким.
    # Сортування/полл/«показати ще» шлють partial="rows" явно й сюди не падають.
    # `request` у прямих викликах get_queue з тестів — легка заглушка без
    # `.headers` (див. коментар про date_param вище), тому доступ через getattr.
    _headers = getattr(request, "headers", None)
    effective_partial = partial
    if not partial and _headers is not None and _headers.get("hx-boosted") == "true":
        effective_partial = "filters"

    # Фаза-залишок: побудова МІНУС вкладені `sql`/`share:*`. Без неї
    # «Slow request: GET / took 1.3s [sql 0.05с …]» не казав, де решта —
    # у нашому коді чи поза ним (25.09.26).
    with perf.residual("queue:python"):
        view = build_queue_view(
            db,
            user,
            period=period,
            ready=ready,
            source=source,
            overdue=overdue,
            mine=mine,
            date_param=date_param,
            date_page=date_page,
            sort=sort,
            sort_dir=sort_dir,
            partial=effective_partial,
            focus=focus,
            limit=limit,
        )

    # Флеші — єдине, що лишилось на цьому боці: вони живуть у сесії ЗАПИТУ,
    # тобто на HTTP-рівні, і сервіс про неї не знає. Знімаємо їх ЛИШЕ на
    # повному рендері: 15-секундний полл (partial="rows") зʼїв би повідомлення
    # раніше, ніж оператор дійшов би до сторінки, на якій воно має з'явитись.
    # Флеші знімаємо ЛИШЕ на повному рендері. Полл (partial="rows") зʼїв би їх
    # раніше часу; легкий свап фільтрів (partial="filters") — теж не повна
    # сторінка, тож флеш має дочекатись справжнього переходу.
    if not effective_partial:
        view.context["sync_flash"] = request.session.pop("sync_flash", None)
        view.context["toast_flash"] = request.session.pop("toast_flash", None)

    return templates.TemplateResponse(request, view.template, view.context)


@router.post("/sync-speed", response_class=HTMLResponse)
def set_sync_speed(request: Request, preset: str = Form(""), db: Session = Depends(get_db)):
    """Switch the global sync-speed preset (queue side panel's segmented
    control). Global on purpose: the hot lane is one worker for the whole
    process, so the fastest interest wins for everyone. Unknown preset values
    degrade to no-op (same spirit as the queue's filter params)."""
    if get_current_user(request, db) is None:
        raise HTTPException(status_code=401, detail="увійдіть в систему")
    sync_control.set_speed_preset(preset)
    return templates.TemplateResponse(
        request,
        "_sync_speed_seg.html",
        {
            "sync_speed": SYNC_SPEED_PRESETS,
            "sync_speed_active": sync_control.get_speed_preset(),
        },
    )


# Скільки знайдених рядків малювати за раз. Пошук легко ловить сотні робіт
# (наприклад «29» у номері наряду), і сторінка на сотню рядків важила під
# 400 КБ — на цеховому ПК це помітна пауза заради списку, у якому дивляться
# перші кілька рядків. «Показати ще» додає таку саму порцію.
SEARCH_ROWS_PAGE = 50
SEARCH_ROWS_MAX = 1000


def clamp_search_limit(limit) -> int:
    try:
        value = int(limit) if limit not in (None, "") else SEARCH_ROWS_PAGE
    except (TypeError, ValueError):
        return SEARCH_ROWS_PAGE
    return max(SEARCH_ROWS_PAGE, min(value, SEARCH_ROWS_MAX))


@router.get("/search", response_class=HTMLResponse)
def get_search(
    request: Request,
    q: str = "",
    limit: str = "",
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    if user is None:
        return login_redirect(request)

    results = []
    query_term = (q or "").strip()

    found_total = 0
    shown_limit = clamp_search_limit(limit)
    if query_term:
        # Пошук по чотирьох полях: клієнт, наряд, шлях-ID, Sum3D.
        #
        # Відбір іде у два кроки. Спершу з бази беруться ЛИШЕ ці чотири поля
        # плюс id — рядків у базі тисячі, і матеріалізувати їх усі як обʼєкти
        # ORM заради порівняння підрядка було найдорожчим тут. Потім повні
        # роботи дочитуються лише для тих id, що потрапили на сторінку.
        #
        # Порівняння лишається в Python, а не стає SQL LIKE, свідомо: `lower()`
        # у SQLite розуміє тільки латиницю, і «Середюк» перестав би знаходитись
        # з малої літери — а це половина імен у таблиці (ревʼю 07.09.26, P.3).
        query_lower = query_term.lower()
        matched_ids = [
            row.id
            for row in db.execute(
                select(
                    Order.id,
                    Order.client_name,
                    Order.work_order_no,
                    Order.job_code,
                    Order.sum3d_id,
                    # Технік — те, що підказка в шапці обіцяла завжди, а
                    # шукати за ним не вміли ні тут, ні в палітрі (07.09.26).
                    Order.technician_name,
                ).order_by(Order.id.desc())
            )
            if any(
                field and query_lower in field.lower()
                for field in (
                    row.client_name,
                    row.work_order_no,
                    row.job_code,
                    row.sum3d_id,
                    row.technician_name,
                )
            )
        ]
        found_total = len(matched_ids)
        page_ids = matched_ids[:shown_limit]
        if page_ids:
            by_id = {
                order.id: order
                for order in db.scalars(
                    select(Order)
                    .options(selectinload(Order.material))
                    .where(Order.id.in_(page_ids))
                )
            }
            results = [by_id[i] for i in page_ids if i in by_id]

        # Attach folder info for display
        attach_export_folder_uris(db, results)
        attach_job_code_folder_uris(db, results)

    return templates.TemplateResponse(
        request,
        "search.html",
        {
            "query": query_term,
            "results": results,
            "focused_ids": focused_ids(db, user),
            "taken_ids": recently_taken_ids(db),
            "found_total": found_total,
            "more_count": max(0, found_total - len(results)),
            "next_limit": shown_limit + SEARCH_ROWS_PAGE,
            "user": user,
            "statuses": STATUSES,
        },
    )


def back_to_queue(request: Request) -> str:
    """Path+query of the queue page the request came from, for post-action
    redirects that must keep the operator's active filters. Falls back to "/"
    when there's no usable Referer. Scheme and host are discarded, so only a
    local path is ever returned (no open-redirect surface); a Referer pointing
    outside the queue root ("/") is ignored too."""
    referer = request.headers.get("referer")
    if not referer:
        return "/"
    parts = urlsplit(referer)
    if parts.path not in ("", "/"):
        return "/"
    return "/" + (f"?{parts.query}" if parts.query else "")


def synced_day_tabs(request: Request) -> set[str]:
    """The explicit sidebar day (?date=dd.mm.yy) the sync was launched from,
    as a set of sheet-tab titles to force-include. Empty when there's no valid
    date filter — the default three-day window then applies unchanged."""
    referer = request.headers.get("referer")
    if not referer:
        return set()
    date_values = parse_qs(urlsplit(referer).query).get("date", [])
    return {value for value in date_values if parse_sheet_tab(value) is not None}


@router.post("/sync/pause")
def toggle_sync_pause(request: Request, db: Session = Depends(get_db)):
    """Pause or resume ALL Google Sheet traffic (read AND write) from the web.

    The same switch the tray menu flips (app/sync_control.py) — one process, one
    flag. Admin-only: an accidental pause silently stops the queue from tracking
    the sheet, so it isn't an operator-level toggle. Returns to the queue with a
    toast; a banner there keeps an active pause visible so it's never forgotten."""
    user = get_current_user(request, db)
    if user is None:
        return login_redirect(request)
    if user.role != "адмін":
        raise HTTPException(status_code=403, detail="лише для адміністратора")

    sync_control.set_paused(not sync_control.is_paused())
    paused = sync_control.is_paused()
    request.session["sync_flash"] = {
        "kind": "info",
        "message": (
            "Синхронізацію таблиці призупинено — система не читає й не пише таблицю."
            if paused
            else "Синхронізацію відновлено — читаю свіжу таблицю."
        ),
    }
    return RedirectResponse("/", status_code=303)


@router.post("/sheets/sync")
def sync_sheets(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if user is None:
        return login_redirect(request)
    if user.role != "адмін":
        raise HTTPException(status_code=403, detail="лише для адміністратора")

    if sync_control.is_paused():
        request.session["sync_flash"] = {
            "kind": "info",
            "message": "Синхронізацію призупинено. Зніміть паузу, щоб синхронізувати.",
        }
        return RedirectResponse("/", status_code=303)

    # If the operator triggered the sync while viewing a specific day (the
    # sidebar "Дні" strip sets ?date=dd.mm.yy), force-include that tab so a
    # manual sync of an older day reconciles deletions there too — the periodic
    # window (yesterday/today/tomorrow) never revisits old tabs on its own.
    include_tabs = synced_day_tabs(request)

    try:
        summary = sync_google_sheets(db, include_tabs=include_tabs)
    except SheetSyncError as exc:
        request.session["sync_flash"] = {"kind": "error", "message": str(exc)}
    else:
        request.session["sync_flash"] = {
            "kind": "success",
            "message": summary_message(summary),
        }
    # Return to the exact queue view the operator synced from (period/ready/
    # source/date/sort filters live in the query string) instead of resetting
    # to bare "/". Only the path+query of a same-app Referer is used — scheme/
    # host are dropped, so this can't become an open redirect.
    return RedirectResponse(back_to_queue(request), status_code=303)


@router.post("/sheets/import-history")
def import_sheet_history(request: Request, db: Session = Depends(get_db)):
    """One-off «import the WHOLE sheet»: pull EVERY dated tab, not just the
    periodic today±1 window, so the queue's day-strip gains every historical
    day the sheet holds (arrows then page through them). Deliberately manual —
    it's a heavier run (one proxy read per tab) that the operator asks for once;
    the background sync stays fast. Admin + loopback, same gate as the queue's
    plain sync button.

    Runs in a background thread (start_background_import) so the request returns
    at once — the multi-minute proxy read used to hang the tab with no feedback.
    The operator keeps working while the queue's status dot pulses «синхронізує…»
    (the 3s /sheets/state poll), and the result lands as a toast when done."""
    user = get_current_user(request, db)
    if user is None:
        return login_redirect(request)
    if user.role != "адмін":
        raise HTTPException(status_code=403, detail="лише для адміністратора")
    if not is_trusted_request(request, db):
        raise HTTPException(status_code=403, detail=TRUSTED_ONLY_DETAIL)

    if start_background_import():
        request.session["sync_flash"] = {
            "kind": "success",
            "message": "Імпорт історії почато. Стежте за індикатором синхронізації "
            "— результат зʼявиться, коли завершиться.",
        }
    else:
        request.session["sync_flash"] = {
            "kind": "info",
            "message": "Імпорт історії вже виконується.",
        }
    return RedirectResponse("/", status_code=303)


@router.post("/sheets/reconcile-deletions")
def reconcile_sheet_deletions(request: Request, db: Session = Depends(get_db)):
    """Підтверджена звірка масового видалення. Звичайний синк має запобіжник:
    коли за один тік «зникає» >25% рядків вкладки, він вважає це поганим
    читанням і НЕ архівує (бойовий інцидент: тік помилково зняв 17 живих
    робіт). Але обірване читання й справжнє масове видалення з одного читання
    не розрізнити, тож коли оператор СВІДОМО видалив пачку рядків у таблиці,
    ця дія обходить поріг (force_reconcile) і таки прибирає їх із черги в Архів.
    Помилка самозагоюється: рядок, що насправді лишився в таблиці, повернеться
    наступним синком через 10 хв. Admin + loopback, як і решта дій синку."""
    user = get_current_user(request, db)
    if user is None:
        return login_redirect(request)
    if user.role != "адмін":
        raise HTTPException(status_code=403, detail="лише для адміністратора")
    if not is_trusted_request(request, db):
        raise HTTPException(status_code=403, detail=TRUSTED_ONLY_DETAIL)

    # Знімаємо поріг ЛИШЕ для вкладок, чиї видалення запобіжник зараз тримає —
    # саме їх показує банер і саме їх підтверджує оператор. Раніше сюди йшов
    # булевий прапорець, і одна підтверджена вкладка залишала без захисту весь
    # прогін: сусідній день, прочитаний обрізано, летів в Архів (аудит 05.09.26,
    # синк H-4).
    held_tabs = set(mass_vanish_pending().keys())
    if not held_tabs:
        request.session["sync_flash"] = {
            "kind": "info",
            "message": "Немає притриманих видалень — звіряти нічого.",
        }
        return RedirectResponse("/", status_code=303)

    try:
        summary = sync_google_sheets(db, trigger="manual", force_reconcile_tabs=held_tabs)
    except SheetSyncError as exc:
        request.session["sync_flash"] = {"kind": "error", "message": str(exc)}
    else:
        request.session["sync_flash"] = {
            "kind": "success",
            "message": f"Звірку завершено: прибрано {summary.deleted} видалених рядків у Архів. "
            + summary_message(summary),
        }
    return RedirectResponse("/", status_code=303)


@router.get("/sheets/state", response_class=HTMLResponse)
def sheet_sync_state(request: Request, db: Session = Depends(get_db)):
    """Tiny self-polling fragment (_sync_indicator.html) for the queue's Google
    Sheets status dot — refreshed every few seconds so «syncing now» is visible
    live without the heavy full get_queue body running on that cadence.

    When a background import has just finished, its one-shot result is popped
    here and attached as an HX-Trigger toast, so the operator learns the outcome
    even though the work ran off-request."""
    user = get_current_user(request, db)
    if user is None:
        # Logged-out poll: swap in a NON-polling wrapper so the 3s poll STOPS
        # (a 204 makes HTMX keep the old element and keep hammering this route
        # forever). The next full navigation re-adds the live indicator.
        return HTMLResponse('<span class="tl-sync-live"></span>')

    context = {
        "user": user,
        "sync_status": live_sync_status(db),
        "sheets_configured": sheets_configured(db),
        "peeks": {"sync": queue_sync_summary(db)},
        # Кружок здоровʼя синку в рейці їде «зайцем» у цій же відповіді
        # (hx-swap-oob), бо полл сюди й так ходить кожні 3 с — окремий полл на
        # кружок подвоїв би запити на кожному екрані. Лише адміну: у оператора
        # пункт «Журнал синку» не рендериться, і htmx лаявся б у консоль на
        # ненайдену ціль OOB-свапу.
        "oob_dot": user.role == "адмін",
    }
    response = templates.TemplateResponse(request, "_sync_indicator.html", context)
    flash = pop_import_flash()
    if flash:
        response.headers["HX-Trigger"] = json.dumps(
            {"toast": {"message": flash["message"], "kind": flash["kind"]},
             "refresh-queue": True}
        )
    return response


@router.get("/sum3d/tray", response_class=HTMLResponse)
def sum3d_tray(request: Request, db: Session = Depends(get_db)):
    """Self-polling мono-лоток захоплених Sum3D ID для шапки черги (хід 1).

    Сканує теку проєктів Sum3D (Cam-work, налаштування sum3d_projects_path) і
    показує найновіші ID, щоб оператор не переписував їх вручну. Читання-лише.
    Порожній шлях/тека → порожня обгортка (полл лишається, з'явиться щойно
    вкажуть шлях і виникнуть проєкти)."""
    user = get_current_user(request, db)
    if user is None:
        # Розлогінений полл — зупинити (непорожня НЕ-полльна відповідь).
        return HTMLResponse('<span class="sum3d-tray-off"></span>')
    projects = scan_sum3d_projects(get_sum3d_projects_path(db))
    return templates.TemplateResponse(
        request, "_sum3d_tray.html", {"user": user, "sum3d_projects": projects}
    )


@router.get("/sheets/mass-vanish", response_class=HTMLResponse)
def sheet_mass_vanish_banner(request: Request, db: Session = Depends(get_db)):
    """Self-polling banner fragment (_mass_vanish_banner.html) — makes the
    «schema masove vydalennya» warning appear/disappear LIVE (every 15s) instead
    of only on a full page reload. Reads in-memory state only (mass_vanish_pending
    + the user), no DB beyond auth, so the extra poll is cheap."""
    user = get_current_user(request, db)
    if user is None:
        return HTMLResponse("")
    return templates.TemplateResponse(
        request,
        "_mass_vanish_banner.html",
        {
            "user": user,
            "mass_vanish": mass_vanish_pending(),
            "header_mismatch": header_mismatch_pending(),
        },
    )


@router.get("/sheets/tab-typo", response_class=HTMLResponse)
def sheet_tab_typo_banner(request: Request, db: Session = Depends(get_db)):
    """Сьогоднішня вкладка з помилкою в році (07.12.26) — смуга на кожному
    екрані (`base.html`, `#tabtypo-slot`). Лише стан у памʼяті синку."""
    if get_current_user(request, db) is None:
        return HTMLResponse("")
    return templates.TemplateResponse(
        request, "_tab_year_typo.html", {"typo": tab_year_typo()}
    )


# Скільки «Записати зараз» чекає на таблицю, перш ніж відповісти. Роут
# звичайний `def` (threadpool), тож event loop від цього не стоїть; запис, що
# не встиг, лишається в пулі й дійде сам.
_RETRY_NOW_WAIT_SECONDS = 25.0


def _write_failures_response(
    request: Request, user, toast: dict | None = None, *,
    db: Session | None = None, triggers: dict | None = None,
):
    from app.services.sheet_row_actions import banner_extras

    items = sheet_stuck_writes.failed_sheet_writes()
    response = templates.TemplateResponse(
        request,
        "_sheet_write_failures.html",
        {
            "user": user,
            "write_failures": items,
            **(banner_extras(db, items) if db is not None else {}),
        },
    )
    payload: dict = dict(triggers or {})
    if toast:
        payload["toast"] = toast
    if payload:
        response.headers["HX-Trigger"] = json.dumps(payload)
    return response


@router.get("/sheets/write-failures", response_class=HTMLResponse)
def sheet_write_failures_banner(request: Request, db: Session = Depends(get_db)):
    """Самополл-банер «не дійшло в таблицю» (_sheet_write_failures.html) — на
    черзі й на видачі. Лише стан у памʼяті сторожа, БД — тільки на вхід."""
    user = get_current_user(request, db)
    if user is None:
        return HTMLResponse("")
    return _write_failures_response(request, user, db=db)


def _row_action_reply(request: Request, user, db: Session, origin: str, toast: dict, *,
                      refresh_queue: bool = False):
    """Відповідь дії над роботою без рядка. З банера — свіжий банер у
    #sheet-writes-slot + тост (+ перечитати чергу, коли робота зникла з неї).
    З паспорта (``origin=passport``) — лише тост: паспорт сам перемальовується
    за мить (order_detail.html), щоб тост устиг прочитатись."""
    triggers = {"refresh-queue": True} if refresh_queue else None
    if origin == "passport":
        return toast_response(toast["message"], kind=toast["kind"])
    return _write_failures_response(request, user, toast, db=db, triggers=triggers)


@router.post("/sheets/write-failures/{order_id}/archive", response_class=HTMLResponse)
def sheet_write_failure_archive(
    request: Request, order_id: int, origin: str = Form(""), db: Session = Depends(get_db),
):
    """«Рядок видалено свідомо — прибрати з CRM» (`sheet_row_actions`).

    Те саме, що «Видалити з черги» (архів, історія лишається, «Крок назад»
    поверне), але таблицю НЕ чіпає: рядка вже немає, а за його номером може
    стояти чужа робота. Права — як у видалення: будь-хто, хто увійшов."""
    from app.services import sheet_row_actions
    from app.services.mail_merge import merged_letter_count

    user = get_current_user(request, db)
    if user is None:
        return HTMLResponse("", status_code=401)
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="роботу не знайдено")
    if sync_control.is_paused():
        return _row_action_reply(request, user, db, origin, {
            "kind": "info",
            "message": "Синк на паузі — зніміть паузу, і тоді прибирайте: на паузі «Крок назад» не працює.",
        })
    if order.archived_at is not None:
        sheet_stuck_writes.forget_order(order.id)
        return _row_action_reply(request, user, db, origin, {
            "kind": "info", "message": "Робота вже в архіві.",
        })
    merged = merged_letter_count(db, [order.id]).get(order.id, 0)
    message = sheet_row_actions.archive_rowless(db, order, user, merged_letters=merged)
    return _row_action_reply(
        request, user, db, origin, {"kind": "success", "message": message}, refresh_queue=True,
    )


@router.post("/sheets/write-failures/{order_id}/rewrite-row", response_class=HTMLResponse)
def sheet_write_failure_rewrite_row(
    request: Request, order_id: int, origin: str = Form(""), db: Session = Depends(get_db),
):
    """«Записати рядок наново» — поштова робота, чий рядок зник ВИПАДКОВО.

    Звичайний `def` (threadpool): чекаємо пул запису коротко, як «Записати
    зараз», щоб тост сказав правду. Сам запис — наявний повтор рядків пошти
    (`mail_row_retry`): спершу «нічий» рядок, лише потім дописування."""
    from concurrent.futures import wait as wait_futures

    from app.services import sheet_row_actions
    from app.services.mail_row_retry import retry_pending_mail_rows_now
    from app.sheets import quota_is_tight

    user = get_current_user(request, db)
    if user is None:
        return HTMLResponse("", status_code=401)
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="роботу не знайдено")
    if sync_control.is_paused():
        return _row_action_reply(request, user, db, origin, {
            "kind": "info", "message": "Синк на паузі — у таблицю зараз не пишемо. Зніміть паузу й спробуйте ще раз.",
        })
    if quota_is_tight():
        return _row_action_reply(request, user, db, origin, {
            "kind": "warning", "message": "Google просить зачекати (забагато запитів) — спробуйте за хвилину.",
        })
    if not sheet_row_actions.can_rewrite_row(order):
        return _row_action_reply(request, user, db, origin, {
            "kind": "info",
            "message": "Записати рядок наново можна лише поштовій роботі, чийого рядка в таблиці немає.",
        })
    sheet_row_actions.start_rewrite_row(db, order, user)
    futures = retry_pending_mail_rows_now(db, {order.id})
    db.commit()
    _, not_done = wait_futures(futures, timeout=_RETRY_NOW_WAIT_SECONDS)
    db.commit()
    db.refresh(order)
    sheet_stuck_writes.observe(db)
    if not_done:
        toast = {"kind": "info", "message": "Таблиця відповідає повільно — рядок допишеться у фоні, банер оновиться сам."}
    elif order.row_number is not None:
        from app.parser import HEADER_ROWS

        toast = {
            "kind": "success",
            "message": f"{sheet_row_actions.who(order)}: рядок {order.row_number + HEADER_ROWS} у вкладці {order.sheet_tab} — робота знову в таблиці.",
        }
    else:
        toast = {
            "kind": "error",
            "message": f"{sheet_row_actions.who(order)}: рядок поки не записано — повтор іде сам, причина в банері.",
        }
    return _row_action_reply(request, user, db, origin, toast, refresh_queue=True)


@router.post("/sheets/write-failures/{order_id}/forget", response_class=HTMLResponse)
def sheet_write_failure_forget(
    request: Request, order_id: int, kind: str = Form(""), origin: str = Form(""),
    db: Session = Depends(get_db),
):
    """«Забути про заливку» / «Не дописувати рядок»: зняти позначку «ще не в
    таблиці», робота лишається в CRM. Журнал дій, «Крок назад» поверне."""
    from app.services import sheet_row_actions

    user = get_current_user(request, db)
    if user is None:
        return HTMLResponse("", status_code=401)
    if kind not in sheet_row_actions.FLAG_BY_KIND:
        raise HTTPException(status_code=400, detail="невідомий вид позначки")
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="роботу не знайдено")
    if sync_control.is_paused():
        return _row_action_reply(request, user, db, origin, {
            "kind": "info",
            "message": "Синк на паузі — зніміть паузу: на паузі «Крок назад» не працює.",
        })
    message = sheet_row_actions.forget_pending(db, order, user, kind)
    if message is None:
        sheet_stuck_writes.forget_order(order.id, kinds=(kind,))
        return _row_action_reply(request, user, db, origin, {
            "kind": "info", "message": "Позначки вже немає — запис дійшов або її зняли.",
        })
    return _row_action_reply(request, user, db, origin, {"kind": "success", "message": message})


@router.post("/sheets/write-failures/retry", response_class=HTMLResponse)
def sheet_write_failures_retry(request: Request, db: Session = Depends(get_db)):
    """«Записати зараз»: негайний повтор усіх записів зі списку банера.

    Список береться з сервера, а не з форми: банер міг застаріти на 15 с, а
    повтор однаково перевіряє предикат «ще не в таблиці». Відповідь — свіжий
    банер і тост із тим, що вийшло."""
    from concurrent.futures import wait as wait_futures

    from app.services.mail_row_retry import retry_pending_mail_rows_now
    from app.services.sheet_writeback import retry_failed_writes_now
    from app.sheets import quota_is_tight

    user = get_current_user(request, db)
    if user is None:
        return HTMLResponse("", status_code=401)

    if sync_control.is_paused():
        return _write_failures_response(request, user, {
            "kind": "warning",
            "message": "Синк на паузі — у таблицю зараз не пишемо. Зніміть паузу, і запис піде сам.",
        }, db=db)
    if quota_is_tight():
        return _write_failures_response(request, user, {
            "kind": "warning",
            "message": "Google просить зачекати (забагато запитів) — спробуйте за хвилину, повтор іде й сам.",
        }, db=db)

    items = sheet_stuck_writes.failed_sheet_writes()
    if not items:
        return _write_failures_response(request, user, {
            "kind": "success", "message": "Усе вже в таблиці — записувати нічого.",
        }, db=db)

    futures = retry_failed_writes_now(
        db,
        {item.order_id for item in items if item.kind == "sum3d"},
        {item.order_id for item in items if item.kind == "fill"},
    )
    # Рядок-нотатка поштової роботи (MULTICALC_SAFETY_BRIEF.md п.1): спершу
    # пошук рядка, чия відповідь загубилась, і лише тоді дозапис.
    futures += retry_pending_mail_rows_now(
        db, {item.order_id for item in items if item.kind == "row"},
    )
    # Транзакцію запиту закриваємо ДО очікування: пул комітить позначки у
    # своїй сесії, і відкритий запис тут (вхід міг оновити сесію користувача)
    # тримав би блокування SQLite всі 25 с — «database is locked» у пулі.
    db.commit()
    _, not_done = wait_futures(futures, timeout=_RETRY_NOW_WAIT_SECONDS)
    # Свіжий погляд на позначки: записи комітили в своїх сесіях.
    db.commit()
    sheet_stuck_writes.observe(db)

    left = sheet_stuck_writes.failed_sheet_writes()
    if not_done:
        toast = {"kind": "warning", "message": "Таблиця відповідає повільно — запис ще йде, список оновиться сам."}
    elif not left:
        toast = {"kind": "success", "message": f"Записано в таблицю: {len(items)}."}
    else:
        # Що саме не дійшло — по кожній роботі, а не одна загальна причина:
        # 22.10.26 (#6472, рядок видалено свідомо) власник тиснув кнопку, і
        # нічого видимого не мінялось. Тепер і тост, і сам банер (позначка
        # «спробували о …», яку бачить і полл) кажуть, що повтор не допоміг.
        sheet_stuck_writes.note_manual_retry(left)
        left = sheet_stuck_writes.failed_sheet_writes()
        done = max(0, len(items) - len(left))
        toast = {
            "kind": "error",
            "message": f"Записано {done} з {len(items)}. Не дійшло: {_retry_failure_lines(left)}",
        }
    return _write_failures_response(request, user, toast, db=db)


# Скільки робіт називати в тості поіменно; решта — «і ще N» (повний список —
# у банері під тостом).
_RETRY_TOAST_NAMED = 3


def _retry_failure_lines(left: list) -> str:
    """«Басараб 20.10.26 (синя заливка): рядок … — …» по кожній роботі.

    Для «рядок не підтверджено» окремо сказано, що повтор цього НЕ виправить:
    рядок роботи видалили або на його місці вже інша робота, і скільки не
    тисни — таблиця не зміниться, поки рядок не виправлено."""
    parts = []
    for item in left[:_RETRY_TOAST_NAMED]:
        where = f"{item.who} {item.tab}" if item.tab else item.who
        line = f"{where} ({item.kind_text}): {item.reason_text}"
        if item.reason == "row":
            line += (
                " — рядка цієї роботи в таблиці немає або на ньому вже інша "
                "робота, тож повтор цього не виправить"
            )
        parts.append(line)
    more = len(left) - _RETRY_TOAST_NAMED
    text = "; ".join(parts)
    if more > 0:
        text += f"; і ще {more}"
    return text + "."


@router.get("/system/load", response_class=HTMLResponse)
def system_load(request: Request, db: Session = Depends(get_db)):
    """Жива стрічка навантаження в шапці черги — власний полл (4 с).

    Читає ЛИШЕ стан у пам'яті (фоновий семплер web.py його оновлює): у момент
    запиту нічого не міряємо, бо `cpu_percent(interval=…)` заблокував би
    обробник. Обгортку віддаємо завжди — навіть коли ще немає першого заміру
    чи psutil відсутній: інакше елемент зник би з DOM разом зі своїм поллом."""
    if get_current_user(request, db) is None:
        raise HTTPException(status_code=401, detail="увійдіть в систему")
    return templates.TemplateResponse(
        request, "_system_load.html", {"request": request, "load": system_load_snapshot()}
    )
