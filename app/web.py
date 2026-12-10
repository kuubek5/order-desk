from contextlib import asynccontextmanager
from dataclasses import dataclass, field
import asyncio
import logging
from datetime import date, datetime
import os
import time
from uuid import uuid4
from pathlib import Path
from threading import (
    Event,
    Thread,
)
from time import monotonic
from typing import Callable

from fastapi import (
    Depends,
    FastAPI,
)
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text as sa_text
from sqlalchemy.orm import Session
from urllib.parse import urlsplit

from starlette.concurrency import run_in_threadpool
from starlette.middleware.sessions import SessionMiddleware
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import Request

from app.business_day import business_today, set_rollover
from app.__version__ import VERSION
from app.config import (
    DATA_DIR,
    DB_PATH,
    SESSION_SECRET_KEY,
)
from app.db import SessionLocal, db_file, engine
from app.schema import ensure_schema
from app.services.health_snapshot import check_after_update
from app import log_throttle, perf
from app.backup_mirror import mirror_snapshot
from app.daily_backup import ensure_daily_snapshot
from app.monthly_backup import ensure_monthly_snapshot
from app.export_scanner import list_export_client_names_cached
from app import decisions_store, sync_control
from app.services import decision_learn, decision_observer, disc_choice, disc_watch, outage_journal, stats_forecast
from app.sync_control import (
    MAIL_SYNC_INITIAL_DELAY_SECONDS,
    MAIL_SYNC_INTERVAL_SECONDS,
    SHEET_SYNC_INITIAL_DELAY_SECONDS,
    SHEET_SYNC_INTERVAL_SECONDS,
    hot_extra_days as _hot_extra_days,
)
from app.sync_heartbeat import (
    STALE_HEARTBEAT_MULTIPLIER,
    heartbeats as sync_heartbeats,
    record_heartbeat as _record_sync_heartbeat,
)
from app.services.config_state import (
    imap_configured as _imap_configured,
    sheets_configured as _sheets_configured,
)
from app.sync_control import get_sync_speed
from app import license as license_module
from app.license import get_license_status
from app.mail_sync_service import (
    run_sync_owned_session as _run_mail_sync_owned_session,
    MailSyncBusyError,
    MailSyncError,
)
from app.material_catalog import (
    backfill_orders,
    ensure_seeded,
)
from app.runtime import data_dir, resource_path
from app.routers.auth import router as auth_router
from app.routers.clients import router as clients_router
from app.routers.suggest import router as suggest_router
from app.routers.handout import HANDOUT_DAY_WINDOW
from app.routers.handout import router as handout_router
from app.routers.settings import router as settings_router
from app.routers.mail import router as mail_router
from app.routers.orders import router as orders_router
from app.routers.queue import router as queue_router
from app.routers.archive import router as archive_router
from app.routers.stats import router as stats_router
from app.routers.vyrobitok import router as vyrobitok_router
from app.routers.stl import router as stl_router
from app.routers.shift import router as shift_router
from app.routers.discs import router as discs_router
from app.routers.equipment import router as equipment_router
from app.routers.tools import router as tools_router
from app.routers.disc_hint import router as disc_hint_router
from app.routers.material_guard import router as material_guard_router
from app.routers.furnace_power import router as furnace_power_router
from app.routers.screens import router as screens_router
from app.routers.furnace import router as furnace_router
from app.routers.machines import router as machines_router
from app.routers.power import router as power_router
from app.routers.feedback import router as feedback_router
from app.routers.diag import router as diag_router
from app.routers.mcp import router as mcp_router
from app.routers.sync_journal import router as sync_journal_router
from app.routers.learning import mine_now as _learning_mine_now, router as learning_router
from app.routers.order_trace import router as order_trace_router
from app.routers.whats_wrong import router as whats_wrong_router
from app.routers.palette import router as palette_router
from app.services.furnace import (
    POLL_INTERVAL_SECONDS as FURNACE_POLL_INTERVAL_SECONDS,
    is_configured as _furnaces_configured,
    poll_all as _poll_furnaces,
    prune_readings as _prune_furnace_readings,
)
from app.services.machines import (
    POLL_INTERVAL_SECONDS as MACHINE_POLL_INTERVAL_SECONDS,
    is_configured as _machines_configured,
    poll_all as _poll_machines,
    prune_machine_link_events as _prune_machine_link_events,
    prune_machine_readings as _prune_machine_readings,
)
from app.services.selection_journal import resolve_actual as _selection_resolve_actual
from app.services.furnace_rediscover import tick as _furnace_rediscover_tick
from app.services.furnace_power import tick as _furnace_power_tick
from app.services.machine_rediscover import tick as _machine_rediscover_tick
from app.services.cam_blanks import sync_blanks as _sync_cam_blanks
from app.settings_store import get_setting
from app.services.journal_prune import prune_journals
from app.shift_images import prune_shift_images
from app.mail_spool import DEFAULT_PRUNE_AFTER_DAYS, prune_spool
from app.models import SyncLog
from app.settings_store import get_mail_attachments_path
from app.routers.deps import templates
from app.services.order_dates import parse_sheet_tab as _parse_sheet_tab
from app.services.handout import (
    handout_client_matches as _handout_client_matches,
    handout_day_options as _handout_day_options,
    handout_eligible_orders as _handout_eligible_orders,
    handout_not_before as _handout_not_before,
    handout_select_day as _handout_select_day,
    matched_folders as _matched_folders,
    scan_export_for_clients as _scan_export_for_clients,
    scan_export_latest_for_clients as _scan_export_latest_for_clients,
)
from app.services.mail_row_retry import retry_pending_mail_rows
from app.services.sheet_stuck_writes import observe as _observe_stuck_writes
from app.services.sheet_stuck_writes import reset as _reset_stuck_writes
from app.services.sheet_writeback import (
    retry_pending_fills,
    retry_pending_sum3d,
    flush_field_batch_now,
    sheet_writeback_pool as _sheet_writeback_pool,
    warm_sheet_writeback as _warm_sheet_writeback,
)
from app.settings_store import (
    get_day_rollover_time,
    get_export_folder_path,
    get_imap_login,
    get_imap_password,
    get_sheet_backup_enabled,
    get_sheet_backup_interval_hours,
    get_sum3d_projects_path,
    get_technician_files_path,
)
from app.sheet_backup import snapshot_all_tabs
from app.order_folder import warm_tech_listing
from app.services.sum3d_capture import warm_projects as warm_sum3d_projects
from app.sheet_sync_service import (
    SheetSyncBusyError,
    SheetSyncError,
    sync_hot_tab,
    sync_sheets_background,
)
from app.services.mail_probe import MAIL_PROBE_INTERVAL_SECONDS, InboxProbe
from app.services.system_load import sample as _sample_system_load
from app.services.vyrobitok import freeze_due_days
from app.update_check import _update_check_worker

logger = logging.getLogger(__name__)
# Автоматизація Провідника Windows винесена в app/platform_windows.py
# (Крок 2 розбиття web.py). Імпортуємо під старими іменами, щоб роути й
# тести (які монкіпатчать web._open_folder_in_explorer) працювали без змін.


def _mail_sync_tick(db: Session) -> None:
    """One background IMAP sync attempt: gated on IMAP being configured
    (an unconfigured sync is not attempted, and correctly stays "не
    налаштовано" rather than touching the heartbeat). Records a
    SyncHeartbeat for success or either well-known failure mode
    (MailSyncBusyError / MailSyncError); any other exception is left to
    propagate to _mail_sync_worker's own generic handler below, which
    records its own failure heartbeat — same three-way dispatch the
    original inline try/except used, just factored out so it is directly
    callable from tests without threads/Event. See SyncHeartbeat's
    docstring for why this exists alongside SyncLog.

    `db` is used only for the configured-gate read; the sync itself runs on
    a session it owns (see _run_mail_sync_owned_session) so a watchdog
    timeout can't leave this per-tick session in the zombie's hands.
    """
    if not _imap_configured(db):
        return
    try:
        _run_mail_sync_owned_session(trigger="background")
    except MailSyncBusyError:
        _record_sync_heartbeat("mail", status="skipped")
        return
    except MailSyncError as exc:
        logger.warning("Background mail sync failed: %s", exc)
        _record_sync_heartbeat("mail", status="error", error_message=str(exc))
        outage_journal.note_failure(db, kind="mail", message=str(exc))
        return
    _record_sync_heartbeat("mail", status="ok")
    outage_journal.note_recovery(db, kind="mail")


def _mail_sync_worker(stop_event: Event) -> None:
    """Poll IMAP without occupying the web request loop or delaying shutdown."""
    if stop_event.wait(MAIL_SYNC_INITIAL_DELAY_SECONDS):
        return

    probe = InboxProbe()
    try:
        while not stop_event.is_set():
            try:
                with SessionLocal() as db:
                    _mail_sync_tick(db)
            except Exception:
                logger.exception("Unexpected background mail sync failure")
                _record_sync_heartbeat(
                    "mail", status="error", error_message="Неочікувана помилка синхронізації пошти"
                )

            _wait_for_next_mail_sync(stop_event, probe)
    finally:
        probe.close()


def _wait_for_next_mail_sync(stop_event: Event, probe: InboxProbe) -> None:
    """Чекати наступного повного синку пошти — або нового листа, якщо раніше.

    Повний синк, як і досі, раз на MAIL_SYNC_INTERVAL_SECONDS. Між ними раз на
    MAIL_PROBE_INTERVAL_SECONDS одна команда до сервера (`mail_probe`): прийшов
    лист — синк одразу, і він з'являється в CRM за пів хвилини, а не за дві
    (власник 03.11.26: «в ukr.net видно одразу, у нас — лише що щось прийшло»).
    """
    deadline = monotonic() + MAIL_SYNC_INTERVAL_SECONDS
    while True:
        left = deadline - monotonic()
        if left <= 0 or stop_event.wait(min(MAIL_PROBE_INTERVAL_SECONDS, left)):
            return
        if monotonic() >= deadline:
            return
        if _mail_probe_says_new(probe):
            logger.info("Пошта: у Вхідних новий лист — синк одразу, не чекаючи розкладу")
            return


def _mail_probe_says_new(probe: InboxProbe) -> bool:
    try:
        with SessionLocal() as db:
            if not _imap_configured(db):
                probe.close()
                return False
            login, password = get_imap_login(db) or "", get_imap_password(db) or ""
    except Exception:
        logger.exception("Пошта: швидка перевірка не прочитала налаштування")
        return False
    return probe.changed(login, password)


def _sheet_sync_tick(db: Session) -> None:
    """One background Google Sheets sync attempt — same gate/dispatch/testing
    rationale as _mail_sync_tick above, for SheetSyncBusyError / SheetSyncError."""
    if not _sheets_configured(db):
        return
    try:
        sync_sheets_background(db)
    except SheetSyncBusyError:
        _record_sync_heartbeat("sheet", status="skipped")
        return
    except SheetSyncError as exc:
        logger.warning("Background sheet sync failed: %s", exc)
        _record_sync_heartbeat("sheet", status="error", error_message=str(exc))
        # Пульс зеленіє на першому ж успіху, тож без цього сліду від обриву не
        # лишалось нічого: журнал порожній, і питання «що не доїхало вночі»
        # відповіді не мало.
        outage_journal.note_failure(db, kind="sheet", message=str(exc))
        return
    _record_sync_heartbeat("sheet", status="ok")
    outage_journal.note_recovery(db, kind="sheet")


def _sheet_hot_tick(db: Session, *, neighbours: bool = True) -> None:
    """One fast-lane attempt at the current day's tab (sync_hot_tab). Errors
    are logged but do NOT flip the heartbeat to error: this runs every ~15s,
    and a transient proxy blip here would flap the UI state that the full
    sync (with its retries and audit trail) is the real owner of."""
    if not _sheets_configured(db):
        return
    try:
        summary = sync_hot_tab(
            db,
            extra_days=_hot_extra_days() if neighbours else None,
            neighbours=neighbours,
        )
    except SheetSyncError as exc:
        logger.warning("Hot-tab sheet sync failed: %s", exc)
        return
    if summary is None:
        # Замок зайнятий (іде повний синк), вкладки ще немає, або гальмо квоти
        # пропустило тік. Це не помилка — але й не «ок»: під час довгого
        # імпорту історії пульс протухав, і оператор бачив хибну тривогу
        # посеред успішної операції (синк M-10).
        _record_sync_heartbeat("sheet", status="skipped")
        return
    _record_sync_heartbeat("sheet", status="ok")
    if summary.created or summary.updated or summary.deleted:
        logger.info(
            "Hot-tab sync %s: created %d, updated %d, deleted %d",
            summary.tab_names[0],
            summary.created,
            summary.updated,
            summary.deleted,
        )


def _retry_pending_sum3d_tick(db: Session) -> None:
    """Дописати в таблицю Sum3D, що не дійшов із черги (Order.sum3d_pending).

    Тут, а не окремим потоком: тік синку вже знає про паузу, а записи однаково
    йдуть на єдиний воркер write-back. Збій повтору не має зупиняти синк."""
    if not _sheets_configured(db):
        return
    try:
        retry_pending_sum3d(db)
    except Exception:
        logger.exception("Повторний запис Sum3D у таблицю не поставлено")


def _retry_pending_fills_tick(db: Session) -> None:
    """Домалювати в таблиці заливку рядка, що не дійшла (Order.fill_pending).

    Поруч із повтором Sum3D і з тієї самої причини: тік синку вже знає про
    паузу, а записи однаково йдуть на єдиний воркер write-back. Збій повтору не
    має зупиняти синк."""
    if not _sheets_configured(db):
        return
    try:
        retry_pending_fills(db)
    except Exception:
        logger.exception("Повторне фарбування рядків не поставлено")


def _retry_pending_mail_rows_tick(db: Session) -> None:
    """Дописати рядок-нотатку поштової роботи, що не ліг у таблицю
    (Order.sheet_row_pending, app/services/mail_row_retry.py). Поруч із
    повторами Sum3D і заливки з тієї самої причини. Збій не зупиняє синк."""
    if not _sheets_configured(db):
        return
    try:
        retry_pending_mail_rows(db)
    except Exception:
        logger.exception("Повтор рядків поштових робіт не поставлено")


def _stuck_writes_tick(db: Session) -> None:
    """Запис у таблицю, що не дійшов, — звірка банера з позначками в БД і
    журнал на 5 хв (app/services/sheet_stuck_writes.py). Після повторів, щоб
    щойно дописане не рахувалось застряглим. Збій сторожа не зупиняє синк."""
    if not _sheets_configured(db):
        return
    try:
        _observe_stuck_writes(db)
    except Exception:
        logger.exception("Сторож застряглих записів у таблицю не спрацював")
        db.rollback()


def _sheet_sync_worker(stop_event: Event) -> None:
    """Poll Google Sheets without occupying the web request loop or delaying
    shutdown — same shape as _mail_sync_worker above. Table rows are entered
    by trusted internal staff (technologists/admins), not free-text clients,
    so unlike email there is no per-row guess to review before it becomes an
    Order: sync_tab already writes directly. Automating the periodic pull
    just removes the "someone has to remember to click Синхронізувати" step.

    Two-speed loop: the expensive full sync (worksheets listing + 3-day
    window) runs every SHEET_SYNC_INTERVAL_SECONDS; in between, the cheap
    hot-tab read of today's tab runs on the interval of the CURRENT speed
    preset (`sync_control.get_speed_preset()["hot"]`, which the tray menu and
    the queue's speed switch change), so current-day edits land almost live. Both run on THIS one thread, sharing
    its warm per-thread spreadsheet/worksheet cache (app/sheets.py)."""
    if stop_event.wait(SHEET_SYNC_INITIAL_DELAY_SECONDS):
        return

    next_full = 0.0  # first iteration always does a full sync
    # Сусідні гарячі вкладки (вчора + переглянуті дні) читаються РІДШЕ за
    # сьогоднішню: нова робота зʼявляється тільки в сьогоднішній, а сусідні
    # потрібні видачі, де секунди нічого не вирішують. Перший тік — широкий,
    # щоб після старту застосунку картина була повною одразу.
    next_wide = 0.0
    while not stop_event.is_set():
        speed = get_sync_speed()  # live: the UI switch changes the next tick
        # Paused: touch the sheet in neither direction. Keep looping (cheaply)
        # so resume takes effect within one tick; force a full sync on resume so
        # the first thing after a pause is a complete re-read of the table.
        if sync_control.is_paused():
            next_full = 0.0
            next_wide = 0.0
            # Пульс мусить показувати «мовчимо свідомо», а не «немає
            # відповіді»: без цього рядка через 3 хв паузи бічна панель писала
            # «⚠ немає відповіді від фонового процесу», хоча процес живий і
            # стоїть на прохання адміна (аудит 05.09.26, синк M-10). Статус
            # "skipped" саме для цього: рухає час спроби, не перебиваючи
            # попередній результат.
            _record_sync_heartbeat("sheet", status="skipped")
            # Записи на паузі не йдуть СВІДОМО — банер «не дійшло» тут
            # брехав би, а відлік після паузи має початись заново.
            _reset_stuck_writes()
            stop_event.wait(speed["hot"])
            continue
        run_full = monotonic() >= next_full
        try:
            with SessionLocal() as db:
                if run_full:
                    _sheet_sync_tick(db)
                    next_full = monotonic() + speed["full"]
                    # Повний синк уже перечитав і сусідні вкладки — вузький тік
                    # одразу після нього був би подвійною роботою.
                    next_wide = monotonic() + speed.get("wide", speed["hot"])
                else:
                    wide = monotonic() >= next_wide
                    _sheet_hot_tick(db, neighbours=wide)
                    if wide:
                        next_wide = monotonic() + speed.get("wide", speed["hot"])
                _retry_pending_sum3d_tick(db)
                _retry_pending_fills_tick(db)
                _retry_pending_mail_rows_tick(db)
                _stuck_writes_tick(db)
        except Exception:
            logger.exception("Unexpected background sheet sync failure")
            _record_sync_heartbeat(
                "sheet", status="error", error_message="Неочікувана помилка синхронізації таблиці"
            )
            if run_full:
                next_full = monotonic() + speed["full"]

        stop_event.wait(speed["hot"])


# Monthly DB snapshot: check this often whether last month's archive exists
# yet (see app/monthly_backup.py for why it's a poll, not a midnight cron —
# the lab PC is off at midnight). 6h means the archive appears within hours of
# the first launch in a new month, and the check is a single cheap file-exists
# the rest of the time.
MONTHLY_BACKUP_INTERVAL_SECONDS = 6 * 60 * 60
MONTHLY_BACKUP_INITIAL_DELAY_SECONDS = 30


def _monthly_backup_tick() -> None:
    """One archive-if-missing attempt. Never raises — a snapshot failure must
    not touch the running app; it just retries on the next tick."""
    try:
        created = ensure_monthly_snapshot(engine, DB_PATH)
        if created is not None:
            logger.info("Monthly backup written: %s", created.name)
            # Друга копія на іншому носії. Окремий try не потрібен —
            # mirror_snapshot не кидає, — але окрема сесія потрібна: цей тік
            # своєї не має. Порожній шлях дзеркала = миттєвий вихід.
            with SessionLocal() as db:
                mirror_snapshot(db, created, subdir="monthly")
                db.commit()
    except Exception:
        logger.exception("Monthly DB snapshot failed")
    # Щоденний знімок (DR-навчання 07.10.26): окремий try, щоб збій одного не
    # зупиняв інший. Дзеркало — те саме налаштування `backup_mirror_dir`.
    try:
        daily = ensure_daily_snapshot(engine, DB_PATH)
        if daily is not None:
            with SessionLocal() as db:
                mirror_snapshot(db, daily, subdir="daily")
                db.commit()
    except Exception:
        logger.exception("Daily DB snapshot failed")


def _monthly_backup_worker(stop_event: Event) -> None:
    """Create the previous month's DB snapshot at the first opportunity after
    the month rolls over, then idle-check every interval — same
    thread/shutdown shape as the sync workers above."""
    if stop_event.wait(MONTHLY_BACKUP_INITIAL_DELAY_SECONDS):
        return
    while not stop_event.is_set():
        _monthly_backup_tick()
        stop_event.wait(MONTHLY_BACKUP_INTERVAL_SECONDS)


# Заморозка днів «Виробітку». Тік частий і дешевий (кілька SELECT по власних
# таблицях, без мережі), бо має влучити близько до двох моментів доби: 07:30
# (кінець робочої доби — морозяться лабораторія й пошта) і 18:00 (морозиться
# СЛМ того ж дня). Догін вбудований у сам прохід: ПК стояв — перший тік після
# запуску закриє всі пропущені дні.
VYROBITOK_FREEZE_INTERVAL_SECONDS = 10 * 60
VYROBITOK_FREEZE_INITIAL_DELAY_SECONDS = 45


def _vyrobitok_freeze_tick() -> None:
    """Одна спроба заморозити дні, чий час настав. Ніколи не кидає."""
    try:
        with SessionLocal() as db:
            result = freeze_due_days(db)
    except Exception:
        logger.exception("Vyrobitok freeze failed")
        return
    if result["orders"] or result["slm"]:
        logger.info(
            "Виробіток заморожено: робіт %d, СЛМ %d", result["orders"], result["slm"]
        )


# Прогноз пишеться раз на робочий день. Півгодинний тік лише питає, чи вже записано:
# ПК міг бути вимкнений о 07:30, і тоді прогноз ляже, щойно програма запрацює.
STATS_FORECAST_INTERVAL_SECONDS = 30 * 60
STATS_FORECAST_INITIAL_DELAY_SECONDS = 180


def _stats_forecast_tick() -> None:
    """Одна спроба записати прогноз. Ніколи не кидає: без запису просто не буде журналу."""
    try:
        with SessionLocal() as db:
            written = stats_forecast.write_snapshot(db)
    except Exception:
        logger.exception("Stats forecast snapshot failed")
        return
    if written:
        logger.info("Прогноз статистики записано: %d значень", written)


def _stats_forecast_worker(stop_event: Event) -> None:
    if stop_event.wait(STATS_FORECAST_INITIAL_DELAY_SECONDS):
        return
    while not stop_event.is_set():
        _stats_forecast_tick()
        stop_event.wait(STATS_FORECAST_INTERVAL_SECONDS)


def _vyrobitok_freeze_worker(stop_event: Event) -> None:
    if stop_event.wait(VYROBITOK_FREEZE_INITIAL_DELAY_SECONDS):
        return
    while not stop_event.is_set():
        _vyrobitok_freeze_tick()
        stop_event.wait(VYROBITOK_FREEZE_INTERVAL_SECONDS)


# Скріншоти записок передачі зміни живуть 6 місяців (рішення власника), текст
# записки — назавжди. Раз на добу досить: різниця між «прибрано сьогодні» і
# «прибрано завтра» тут нульова, а тік — один SELECT і обхід невеликої теки.
SHIFT_IMAGES_PRUNE_INTERVAL_SECONDS = 24 * 60 * 60
SHIFT_IMAGES_PRUNE_INITIAL_DELAY_SECONDS = 90


def _shift_images_prune_tick() -> None:
    """Одна спроба прибирання. Ніколи не кидає — збій прибирання не має
    чіпати застосунок, наступний тік спробує знову."""
    try:
        db = SessionLocal()
        try:
            removed, freed = prune_shift_images(db)
            if removed:
                db.commit()
                logger.info(
                    "Прибрано скріншотів зміни: %s, звільнено %s байт", removed, freed
                )
            else:
                db.rollback()
        finally:
            db.close()
    except Exception:
        logger.exception("Прибирання скріншотів зміни не вдалось")

    # Журнали — тим самим тіком, а не окремим воркером: це те саме прибирання
    # за розкладом, просто інших таблиць, і зайвий фоновий потік коштував би
    # більше, ніж дає. Окремий try, бо збій одного прибирання не має скасувати
    # інше.
    #
    # `sync_logs` і `action_log` роками були оголошені такими, що чистяться
    # самі (`health_snapshot.SELF_PRUNING`), не маючи прибиральника взагалі.
    # Гірше за ріст було друге: SELF_PRUNING означає «зменшення тут нормальне»,
    # тож справжня втрата даних у цих таблицях не підняла б тривоги після
    # оновлення (аудит 08.09.26).
    # Спул пошти — тим самим добовим тіком (правило власника 29.09.26: файли
    # завершених листів — через 2 дні). Окремий try з тієї ж причини.
    try:
        with SessionLocal() as db:
            _prune_mail_spool(db)
    except Exception:
        logger.exception("Прибирання спулу пошти не вдалось")

    try:
        with SessionLocal() as db:
            removed_journals = prune_journals(db)
            if any(removed_journals.values()):
                db.commit()
            else:
                db.rollback()
    except Exception:
        logger.exception("Прибирання журналів не вдалось")


def _prune_mail_spool(db) -> None:
    """Прибрати файли завершених листів зі спулу й лишити рядок у Журналі
    синку — щоб «куди поділись файли» мало відповідь."""
    root = Path(get_mail_attachments_path(db))
    removed, freed = prune_spool(db, root)
    if removed:
        mb = round(freed / (1024 * 1024), 1)
        db.add(SyncLog(
            direction="mail_spool", status="ok",
            message=f"спул пошти: прибрано тек {removed}, звільнено {mb} МБ "
                    f"(листи, завершені понад {DEFAULT_PRUNE_AFTER_DAYS} дні тому)",
        ))
        db.commit()


def _shift_images_prune_worker(stop_event: Event) -> None:
    if stop_event.wait(SHIFT_IMAGES_PRUNE_INITIAL_DELAY_SECONDS):
        return
    while not stop_event.is_set():
        _shift_images_prune_tick()
        stop_event.wait(SHIFT_IMAGES_PRUNE_INTERVAL_SECONDS)


# ── Сирі знімки вкладок Google-таблиці (app/sheet_backup.py) ─────────────────
# Страховка для відновлення самої Google-таблиці: дослівна CSV-копія кожної
# датованої вкладки, яку можна залити назад у Google. Період керується
# налаштуванням (sheet_backup_interval_hours, дефолт 6 год) і читається щоциклу,
# тож зміна на екрані діє з наступного кола. Стартова затримка більша за синкову
# розігрівку, щоб перший знімок ішов уже теплим клієнтом Sheets.
SHEET_BACKUP_INITIAL_DELAY_SECONDS = 120


def _sheet_backup_tick() -> None:
    """Одна спроба знімання. Ніколи не кидає — збій не має чіпати застосунок.
    Поважає паузу синку (пауза = не ходити в таблицю) і вимикач у налаштуваннях."""
    try:
        db = SessionLocal()
        try:
            if not get_sheet_backup_enabled(db):
                return
            if sync_control.is_paused():
                return  # пауза синку = жодних звернень до таблиці
            result = snapshot_all_tabs(db, DB_PATH)
            if result.error:
                logger.warning("Автознімок вкладок: %s", result.error)
            elif result.written or result.disappeared:
                logger.info(
                    "Автознімок вкладок: записано %d, зникло %d (%s)",
                    result.written, result.disappeared,
                    ", ".join(result.tabs) or "—",
                )
        finally:
            db.close()
    except Exception:
        logger.exception("Автоматичний знімок вкладок не вдався")


def _sheet_backup_worker(stop_event: Event) -> None:
    if stop_event.wait(SHEET_BACKUP_INITIAL_DELAY_SECONDS):
        return
    while not stop_event.is_set():
        _sheet_backup_tick()
        hours = 6
        try:
            db = SessionLocal()
            try:
                hours = get_sheet_backup_interval_hours(db)
            finally:
                db.close()
        except Exception:
            logger.exception("Не вдалося прочитати період знімання вкладок")
        stop_event.wait(hours * 3600)


# ── Telegram-бот ─────────────────────────────────────────────────────────────────────────────────────────────────────────────
# Два потоки, логіка обох — у app/services/telegram_bot.py:
#   • слухач — long polling меню (лише коли бот увімкнено);
#   • відправник — ЄДИНИЙ, хто шле в Telegram: сповіщення про пічки/Sisma з
#     черги TelegramOutbox і ретрай звернень зворотного зв'язку (раніше в
#     них був окремий воркер; тепер відправник один, черги — кожна своя).


def _telegram_inbound_worker(stop_event: Event) -> None:
    from app.routers.settings.connections import collect_support_report
    from app.services.telegram_bot import inbound_worker, set_report_builder

    # Кнопка «🩺 Стан системи» власника: звіт збирають проби з роутера
    # налаштувань, а сервіс бота роутери не імпортує — тож даємо йому функцію.
    set_report_builder(collect_support_report)
    inbound_worker(stop_event)


def _telegram_outbound_worker(stop_event: Event) -> None:
    from app.services.telegram_bot import outbound_worker

    outbound_worker(stop_event)


# ── Табло пічок для логістів ───────────────────────────────────────────────
# Окремий маленький веб-застосунок на порту 8010 у мережі цеху, лише перегляд
# (app/services/furnace_board.py). Сторож тримає його ввімкненим рівно тоді,
# коли його ввімкнено в налаштуваннях.


def _furnace_board_worker(stop_event: Event) -> None:
    from app.routers.furnace_board import create_board_app
    from app.services.furnace_board import board_worker

    board_worker(stop_event, create_board_app)


# ── Доступ до /mcp по мережі ────────────────────────────────────────────────
# Ще один окремий слухач (порт 8011), у якому є лише `POST /mcp` і нічого
# більше (app/services/mcp_gateway.py). Потрібен, щоб запит прийшов з ІНШОЇ
# машини через тунель, а головна CRM лишилась на 127.0.0.1: межа там токен, а
# не loopback. Вимкнено або токен не заданий — порт не слухається взагалі.


def _mcp_gateway_worker(stop_event: Event) -> None:
    from app.routers.mcp import create_mcp_app
    from app.services.mcp_gateway import gateway_worker

    gateway_worker(stop_event, create_mcp_app)


# ── Печі спікання ───────────────────────────────────────────────────────────
# Кадр табло раз на кілька секунд. Це ЧИТАННЯ і тільки читання: у застосунку
# немає коду, який шле печі байт вводу (див. app/furnace_vnc.py). Керування
# піччю свідомо лишається людині коло печі.
FURNACE_INITIAL_DELAY_SECONDS = 10.0
# Прибирання старих показань — раз на добу, разом із першим тіком нової доби.
FURNACE_PRUNE_INTERVAL_SECONDS = 24 * 60 * 60


def _furnace_tick(db: Session) -> None:
    """Один прохід по всіх налаштованих печах.

    Ґейт на «чи налаштовано» стоїть ТУТ, а не в poll_all: без нього кожні
    кілька секунд ходив би зайвий запит у налаштування на машині, де печей
    немає взагалі.
    """
    if not _furnaces_configured(db):
        return
    _poll_furnaces(db)
    # Піч замовкла під час спікання (батарея живлення, власник 20.11.26).
    _furnace_power_tick(db)
    _furnace_rediscover_tick(db)


def _furnace_worker(stop_event: Event) -> None:
    """Опитувати печі, не займаючи цикл запитів і не затримуючи вимкнення —
    та сама форма, що в синків пошти й таблиці вище.

    Помилка знімка (піч вимкнена на ніч, обірваний кабель) — нормальний стан і
    гаситься всередині poll_target; сюди долітає лише те, чого ми не
    передбачили, і воно не має вбивати потік.
    """
    if stop_event.wait(FURNACE_INITIAL_DELAY_SECONDS):
        return
    next_prune = 0.0
    while not stop_event.is_set():
        try:
            with SessionLocal() as db:
                _furnace_tick(db)
                if monotonic() >= next_prune:
                    _prune_furnace_readings(db)
                    next_prune = monotonic() + FURNACE_PRUNE_INTERVAL_SECONDS
        except Exception:
            logger.exception("Неочікуваний збій опитування печей")
        stop_event.wait(FURNACE_POLL_INTERVAL_SECONDS)


# Верстати — той самий контракт, що печі: читання і тільки читання екрана
# по VNC (app/furnace_vnc.py фізично не вміє слати ввід). Кадри рідші за
# пічні: framebuffer 1080p учетверо більший, а верстатів — до десяти.
MACHINE_INITIAL_DELAY_SECONDS = 15.0
# Прибирання старої історії показань — раз на добу, як у печей.
MACHINE_PRUNE_INTERVAL_SECONDS = 24 * 60 * 60


def _machine_worker(stop_event: Event) -> None:
    if stop_event.wait(MACHINE_INITIAL_DELAY_SECONDS):
        return
    next_prune = 0.0
    while not stop_event.is_set():
        try:
            with SessionLocal() as db:
                if _machines_configured(db):
                    _poll_machines(db)
                    # Верстат, що мовчить, міг отримати нову IP від роутера
                    # (28.10.26, 250i-Sec .58 → .113): шукаємо його агента в
                    # мережі ОКРЕМИМ потоком, знахідку пише наступний тік.
                    try:
                        _machine_rediscover_tick(db)
                    except Exception:
                        logger.exception("Пошук верстата за новою адресою впав")
                # Чистимо навіть коли верстатів зараз немає: історія могла
                # лишитись від попередньої конфігурації і має старіти так само.
                if monotonic() >= next_prune:
                    # Журнал підбору (22.11.26): фактичний диск дописується з
                    # показань ДО того, як чистка їх зітре (30 днів).
                    try:
                        _selection_resolve_actual(db)
                    except Exception:
                        db.rollback()
                        logger.exception("Журнал підбору: дописування фактичного диска впало")
                    _prune_machine_readings(db)
                    # Журнал обривів має власне, довше вікно (закономірність
                    # «щодня о тій самій порі» видно лише на довгому), але
                    # прибирається тим самим добовим проходом.
                    _prune_machine_link_events(db)
                    next_prune = monotonic() + MACHINE_PRUNE_INTERVAL_SECONDS
        except Exception:
            logger.exception("Неочікуваний збій опитування верстатів")
        stop_event.wait(MACHINE_POLL_INTERVAL_SECONDS)


# ── Нові диски (тека CAM) ───────────────────────────────────────────────────
# Тека дисків: `<матеріал>/<висота>/*.blk`. Створення диска = «взяв новий з
# архіву», тобто це готове замовлення на склад (екран «Нові диски»).
#
# Раз на пʼять хвилин, і цього з головою: диски зʼявляються нуль-десять разів
# на день. Читаємо ЛИШЕ імена — ні вмісту, ні розміру, ні дати файлу (дата
# файлу тут не джерело правди, її зсувають копіювання й антивірус).
BLANKS_INITIAL_DELAY_SECONDS = 25.0
BLANKS_POLL_INTERVAL_SECONDS = 5 * 60


def _blanks_tick(db: Session) -> None:
    """Один прохід. Шлях не заданий — не робимо нічого й не скаржимось:
    порожнє поле це штатне «стеження вимкнене»."""
    path = (get_setting(db, "cam_blanks_path") or "").strip()
    if not path:
        return
    result = _sync_cam_blanks(db, path)
    if result.missing:
        # Раз на годину, не на кожен тік: тека може лежати недоступною
        # цілий день, і лог не має цим захлинутись (app/log_throttle.py).
        skipped = log_throttle.due("cam-blanks-missing")
        if skipped is not None:
            logger.warning(
                "Нові диски: теки %s немає або вона недоступна — прохід пропущено "
                "(ще %d разів відтоді)", path, skipped,
            )
        return
    log_throttle.clear("cam-blanks-missing")
    if result.appeared or result.vanished:
        logger.info(
            "Заготовки: зʼявилось %d, зникло %d, у теці %d",
            result.appeared, result.vanished, result.present,
        )


def _blanks_worker(stop_event: Event) -> None:
    if stop_event.wait(BLANKS_INITIAL_DELAY_SECONDS):
        return
    while not stop_event.is_set():
        try:
            with SessionLocal() as db:
                _blanks_tick(db)
        except Exception:
            logger.exception("Неочікуваний збій читання теки заготовок")
        stop_event.wait(BLANKS_POLL_INTERVAL_SECONDS)


SYSTEM_LOAD_INITIAL_DELAY_SECONDS = 3.0
SYSTEM_LOAD_INTERVAL_SECONDS = 3.0


DESKTOP_POPUP_INITIAL_DELAY_SECONDS = 20
DESKTOP_POPUP_INTERVAL_SECONDS = 5


def _desktop_popup_worker(stop_event: Event) -> None:
    """Власне спливаюче вікно KuubMill (власник 05.10.26,
    `app/services/desktop_popup.py`). Раз на 5 с порівнює знімок «лабораторія
    можна брати» і «Вхідні» з попереднім; нова подія + увімкнено + правило
    присутності браузера → вікно поверх усіх програм. Знімок береться і при
    вимкненому вікні: інакше після ввімкнення вискочило б усе, що накопичилось.
    Лише Windows; tkinter не імпортується, поки вікно не знадобилось."""
    from app.services import desktop_popup as dp

    if not dp.supported():
        return
    if stop_event.wait(DESKTOP_POPUP_INITIAL_DELAY_SECONDS):
        return
    watcher = dp.PopupWatcher()
    while not stop_event.is_set():
        try:
            with SessionLocal() as db:
                settings = dp.load_settings(db)
                lab, mail = dp.snapshot(db)
            events = watcher.tick(lab, mail)
            if settings.enabled and events:
                presence = dp.current_presence()
                for ev in events:
                    shown = ev.kind in settings.events and dp.should_show(ev.kind, presence)
                    # Слід у лозі на кожну подію: «чому не спливло» інакше
                    # нічим не відповісти (kmill_log з дому).
                    logger.info(
                        "Спливаюче вікно: %s «%s» — %s (сторінка %s, видно %s, фокус %s)",
                        ev.kind, ev.title, "показано" if shown else "пропущено",
                        presence.page or "—", presence.visible, presence.focused,
                    )
                    if shown:
                        dp.get_popup_ui().show(ev.kind, ev.count, ev.title, ev.body, ev.path)
        except Exception:
            logger.exception("Спливаюче вікно KuubMill: збій проходу")
        stop_event.wait(DESKTOP_POPUP_INTERVAL_SECONDS)


MATERIAL_GUARD_INITIAL_DELAY_SECONDS = 25
MATERIAL_GUARD_INTERVAL_SECONDS = 15


def _material_guard_worker(stop_event: Event) -> None:
    """Сторож матеріалу у фоні (власник 10.12.26: «одразу миттєво повідомляє
    оператора»). Раз на 15 с перераховує картки (кеш черги завжди свіжий) і
    НОВУ картку показує власним вікном KuubMill поверх усіх програм — оператор
    у Sum3D черги не бачить, а прихована вкладка її не опитує. Лише коли
    сторож увімкнено хоч комусь і на цьому ПК увімкнено спливаюче вікно;
    правило присутності браузера тут НЕ діє — це тривога, не новина."""
    from app.services import desktop_popup as dp
    from app.services import material_guard as mg

    if stop_event.wait(MATERIAL_GUARD_INITIAL_DELAY_SECONDS):
        return
    shown: set[str] = set()
    while not stop_event.is_set():
        try:
            with SessionLocal() as db:
                fresh, visible = mg.watch_pass(db, shown)
                popup_on = dp.supported() and dp.load_settings(db).enabled
            if fresh:
                title, body = mg.popup_text(fresh, len(visible))
                logger.info(
                    "Сторож матеріалу: вікно %s — %d нових карток (усього %d)",
                    "показано" if popup_on else "вимкнено на цьому ПК", len(fresh), len(visible),
                )
                if popup_on:
                    dp.get_popup_ui().show("guard", len(visible), title, body, "/")
        except Exception:
            logger.exception("Сторож матеріалу: збій фонового проходу")
        stop_event.wait(MATERIAL_GUARD_INTERVAL_SECONDS)


def _system_load_worker(stop_event: Event) -> None:
    """Раз на кілька секунд міряти навантаження системи в пам'ять процесу.
    Перший `cpu_percent` віддає 0 (нема попереднього зрізу), тому семплер
    мусить тікати регулярно — саме тут, а не в момент запиту (там замір
    заблокував би обробник на інтервал). Дешево: без БД, без мережі."""
    if stop_event.wait(SYSTEM_LOAD_INITIAL_DELAY_SECONDS):
        return
    while not stop_event.is_set():
        try:
            _sample_system_load()
        except Exception:
            logger.exception("Неочікуваний збій заміру навантаження системи")
        stop_event.wait(SYSTEM_LOAD_INTERVAL_SECONDS)


# Перший прохід — майже одразу після старту (29.10.26; було 20 с, а в теки
# техніків 8 с). Після оновлення браузер повертається через 2 с після старту,
# і перші сторінки самі платили за холодну шару: черга 1.3 с і 2.3 с
# (`share:tech` 2.0 с, бойовий лог 0.21.85). Скан під тим самим локом, що й
# запит, тож ранній прогрів не дублює звернення, а лише починає раніше.
EXPORT_WARM_INITIAL_DELAY_SECONDS = 3.0
EXPORT_WARM_INTERVAL_SECONDS = 120.0


# Тека техніків і лоток Sum3D: TTL їхніх кешів короткі (готовність рядка мусить
# зʼявитись посеред зміни), а сам скан Synology коштує 4-5с холодного звернення
# (заміряно /diag/perf 04.09.26). Грійник тримає обидва кеші свіжими САМ, раз на
# ~20с, тож оператор завжди читає готове. Інтервал < TTL кешів (30с/45с) —
# запас, щоб кеш не встигав протухнути між тіками грійника.
FOLDER_WARM_INITIAL_DELAY_SECONDS = 0.5
FOLDER_WARM_INTERVAL_SECONDS = 20.0


def _folder_warm_tick(db: Session) -> None:
    """Один прохід прогріву теки техніків і лотка Sum3D. Кожен бік — окремо й
    беззвучно: недоступна одна шара не має заважати гріти другу."""
    try:
        warm_tech_listing(get_technician_files_path(db) or "")
    except Exception:  # noqa: BLE001 — прогрів не валить застосунок
        logger.debug("Прогрів теки техніків не вдався", exc_info=True)
    try:
        warm_sum3d_projects(get_sum3d_projects_path(db) or "")
    except Exception:  # noqa: BLE001
        logger.debug("Прогрів лотка Sum3D не вдався", exc_info=True)


def _folder_warm_worker(stop_event: Event) -> None:
    """Тримати кеші теки техніків і Sum3D теплими — щоб черга не платила за
    холодний скан мережевої шари під час кліку оператора. Той самий підхід, що
    в _export_warm_worker: платить фон, оператор отримує готове."""
    if stop_event.wait(FOLDER_WARM_INITIAL_DELAY_SECONDS):
        return
    while not stop_event.is_set():
        try:
            with SessionLocal() as db:
                _folder_warm_tick(db)
        except Exception:  # noqa: BLE001 — фоновий прогрів не валить застосунок
            logger.exception("Фоновий прогрів тек не вдався")
        if stop_event.wait(FOLDER_WARM_INTERVAL_SECONDS):
            return


def _export_warm_worker(stop_event: Event) -> None:
    """Тримати кеш обходу export теплим, щоб екран видачі відкривався одразу.

    Обхід сховища коштує рівно стільки, скільки коштує — виміряно 27.08.26 на
    бойовій шарі: 33 мс/запис послідовно, 8.5 мс у 16 потоків, а на екрані
    ~2525 записів. Питання лише в тому, ХТО за це платить. Досі платив
    оператор, який відкрив видачу (80с очікування). Тепер платить фон, а
    оператор отримує вже готове.

    Кеш сканера (`app/export_scanner.py`) віддає протухле одразу й оновлює
    його у фоні, тож інтервал більший за TTL — це не зайве очікування, а
    лише вік даних, і для тек із роботами він неістотний.

    Ключі кешу мусять збігатися з тими, що рахує сам екран, — тому обидва
    йдуть через ті самі помічники (`_handout_*`). Інакше прогрів наповнить
    кеш під іншим ключем, і на екрані нічого не зміниться."""
    if stop_event.wait(EXPORT_WARM_INITIAL_DELAY_SECONDS):
        return

    while not stop_event.is_set():
        try:
            with SessionLocal() as db:
                export_warm_once(db)
        except Exception:  # noqa: BLE001 — фоновий прогрів не валить застосунок
            logger.exception("Фоновий прогрів export не вдався")
        if stop_event.wait(EXPORT_WARM_INTERVAL_SECONDS):
            return


def export_warm_once(db: Session) -> int:
    """Один прохід прогріву. Повертає кількість прогрітих тек."""
    root = Path(get_export_folder_path(db))
    folder_names = list_export_client_names_cached(root)
    if not folder_names:
        return 0
    # business_today(), а НЕ date.today() — той самий день, що бачить екран
    # видачі. Розбіжність тут коштує дорого: між 00:00 і межею робочого дня
    # (07:30) прогрів рахував на день уперед, тож у його список днів потрапляв
    # ЗАЙВИЙ день, вікно з трьох днів зсувалось на один — і день, що стоїть
    # чіпом на екрані, лишався непрогрітим. Клік по ньому йшов у синхронний
    # обхід SMB прямо в запиті (скарга власника 03.09.26: «по числах ходжу
    # 3-5 секунд»), а третина роботи прогріву гріла день, якого на екрані
    # взагалі немає. Регресія переходу на робочий день (0.7.3): екран
    # перевели, прогрів проґавили.
    all_eligible = _handout_eligible_orders(db, business_today())
    day_options = _handout_day_options(all_eligible)
    # Гріємо ВСІ дні видимого вікна чіпів, а не лише дефолтний. Ключ кешу
    # обходу включає межу за датою (not_before), і вона своя в кожного дня —
    # тому прогрів одного дефолтного дня лишав сусідні чіпи холодними, і
    # кожен клік по «вчора» ішов у синхронний SMB-обхід прямо в запиті
    # (скарга власника 31.08.26: «довго переходить між вкладками»).
    # «Усі дні» гріємо окремо нижче й ЛИШЕ до EXPORT_WARM_ALL_DAYS_MAX_CLIENTS:
    # у серпні це був повний обхід сотень клієнтів (бойовий лог: 511 с), а
    # 30.09.26 — 36 клієнтів, і видача працює саме в цьому вигляді.
    default_day = _handout_select_day(day_options, "")
    if default_day is not None:
        size = min(HANDOUT_DAY_WINDOW, len(day_options))
        anchor = day_options.index(default_day)
        start = max(0, min(anchor - size // 2, len(day_options) - size))
        warm_days = day_options[start:start + size]
    else:
        warm_days = []

    started = time.monotonic()
    total_folders = 0
    total_rows = 0

    def _warm(eligible) -> None:
        nonlocal total_folders, total_rows
        not_before = _handout_not_before(eligible)
        client_names = {o.client_name for o in eligible if o.client_name}
        folders = _matched_folders(_handout_client_matches(db, client_names, folder_names))
        # Оновлюємо НАПЕРЕД, а не «якщо протухло»: інакше ключ доживав до TTL
        # між проходами, і протухле першим читав оператор (див. константу).
        scanned = _scan_export_for_clients(
            root, folders, not_before, refresh_older_than=EXPORT_WARM_REFRESH_AFTER_SECONDS,
        )
        # Той самий запасний шлях, що й на екрані — інакше перший, хто
        # відкриє видачу, платив би за нього сам.
        empty = {name: folder for name, folder in folders.items() if not scanned.get(name)}
        scanned.update(_scan_export_latest_for_clients(
            root, empty, refresh_older_than=EXPORT_WARM_REFRESH_AFTER_SECONDS,
        ))
        total_folders += len(folders)
        total_rows += sum(len(v) for v in scanned.values())

    for day in warm_days or [None]:
        eligible = all_eligible
        if day is not None:
            eligible = [o for o in eligible if _parse_sheet_tab(o.sheet_tab) == day]
        if not eligible:
            continue
        _warm(eligible)

    # «Усі дні» — вигляд, у якому видача насправді працює (бойовий лог
    # 30.09.26: 36 клієнтів, партії від 22.09). Його ключ кешу свій: межа за
    # датою рахується від найстаршого дня, а не від показаного. Без прогріву
    # він протухав раз на TTL (180 с), і першому рендеру після цього діставався
    # переобхід тек: 1.4–2.8 с замість 0.1–0.5 с — зранку приблизно кожна
    # сьома галочка «знайдено». Гріємо лише невеликий вигляд: у серпні «усі»
    # були 262 клієнти й 511 с обходу, і фоном кожні дві хвилини такого не
    # треба. Один день — той самий ключ, що вже прогрітий вище.
    all_names = {o.client_name for o in all_eligible if o.client_name}
    warmed_all = len(day_options) > 1 and len(all_names) <= EXPORT_WARM_ALL_DAYS_MAX_CLIENTS
    if warmed_all:
        _warm(all_eligible)

    logger.info(
        "Export prewarm: %d дн.%s, %d тек, %d записів, %.2fс",
        len(warm_days),
        " + усі дні" if warmed_all else "",
        total_folders,
        total_rows,
        time.monotonic() - started,
    )
    return total_folders


# Грійник оновлює свої ключі, старші за це, СИНХРОННО й наперед. Проходи йдуть
# раз на EXPORT_WARM_INTERVAL_SECONDS (120 с), тож на кожному проході ключ
# старший за 90 с і оновлюється — найстаріший ключ ~120 с + тривалість
# проходу, далеко під TTL кешу (180 с, app/export_scanner.py). Доти грійник
# лише ЧИТАВ кеш, ключ доживав до TTL між проходами, і протухле першим
# отримував оператор: 1.4–2.8 с на рендер видачі замість 0.1–0.5 с (бойовий
# лог 30.09.26). Ціна — обхід прогрітих тек раз на 2 хв замість ~4 хв, фоном.
EXPORT_WARM_REFRESH_AFTER_SECONDS = 90.0

# Скільки клієнтів у вигляді «усі дні» грійник ще бере на себе. Бойовий
# вигляд 30.09.26 — 36 клієнтів (~2 с обходу фоном); 262 клієнти серпня —
# це вже 511 с, тож поріг з великим запасом над першим і далеко під другим.
EXPORT_WARM_ALL_DAYS_MAX_CLIENTS = 80


FOLDER_BINDING_INITIAL_DELAY_SECONDS = 30.0
FOLDER_BINDING_INTERVAL_SECONDS = 60.0


def _folder_binding_worker(stop_event: Event) -> None:
    """Прив'язати свіжі клієнтські рядки до їхніх тек у export (власник
    26.09.26, `app/services/folder_binding.py`). Раз на хвилину: рядок чекає
    2 хв після появи, а пробуємо його 6 годин — кандидати тільки теки,
    старші за рядок, тож довше сканувати шару нема сенсу.

    НА ПАУЗІ (власник 27.09.26): у переліку воркерів нижче не зареєстрований,
    тож ця функція зараз не виконується. Прапорець `folder_binding.ENABLED`
    лишається другим запобіжником — щоб воркер, випадково повернений у
    перелік, не почав тихо писати в базу повз рішення власника."""
    from app.services.folder_binding import ENABLED, bind_pending

    if not ENABLED:
        return
    if stop_event.wait(FOLDER_BINDING_INITIAL_DELAY_SECONDS):
        return
    while not stop_event.is_set():
        try:
            with SessionLocal() as db:
                root = (get_export_folder_path(db) or "").strip()
                if root:
                    bind_pending(db, Path(root))
        except Exception:  # noqa: BLE001 — фонова прив'язка не валить застосунок
            logger.exception("Фонова прив'язка тек не вдалась")
        if stop_event.wait(FOLDER_BINDING_INTERVAL_SECONDS):
            return


EQUIPMENT_RUNTIME_INITIAL_DELAY_SECONDS = 90.0
EQUIPMENT_RUNTIME_INTERVAL_SECONDS = 300.0


def _equipment_runtime_worker(stop_event: Event) -> None:
    """Згорнути покази верстатів і печей у денні лічильники ТО (Ф2,
    `app/services/equipment_runtime.py`). Покази живуть 30 днів, а інтервал
    ТО — сотні годин, тому рахувати з них «на льоту» не можна. Лише читає
    покази й пише власну таблицю; до пристроїв не ходить."""
    from app.services.equipment_runtime import refresh

    if stop_event.wait(EQUIPMENT_RUNTIME_INITIAL_DELAY_SECONDS):
        return
    while not stop_event.is_set():
        try:
            with SessionLocal() as db:
                refresh(db)
        except Exception:  # noqa: BLE001 — лічильник ТО не валить застосунок
            logger.exception("Лічильники обладнання не оновлено")
        if stop_event.wait(EQUIPMENT_RUNTIME_INTERVAL_SECONDS):
            return


EQUIPMENT_FILES_INITIAL_DELAY_SECONDS = 120.0
EQUIPMENT_FILES_INTERVAL_SECONDS = 60.0


def _equipment_files_worker(stop_event: Event) -> None:
    """Архів обладнання (Ф3, `app/services/equipment_files.py`): проба сховищ,
    перенос із вхідної теки, копії на дзеркало зі звіркою sha256, тижнева
    перевірка цілісності. Довге копіювання переривається на зупинці
    (`.kmill-part` прибирається), недоступне сховище лише чекає."""
    from app.services import equipment_files

    if stop_event.wait(EQUIPMENT_FILES_INITIAL_DELAY_SECONDS):
        return
    while not stop_event.is_set():
        try:
            with SessionLocal() as db:
                equipment_files.refresh_storages(db)
                db.commit()
                equipment_files.replicate_once(db, should_stop=stop_event.is_set)
        except Exception:  # noqa: BLE001 — архів не валить застосунок
            logger.exception("Архів обладнання: прохід не вдався")
        if stop_event.wait(EQUIPMENT_FILES_INTERVAL_SECONDS):
            return


EQUIPMENT_AGENT_COPY_INITIAL_DELAY_SECONDS = 300.0
EQUIPMENT_AGENT_COPY_INTERVAL_SECONDS = 600.0


def _equipment_agent_copy_worker(stop_event: Event) -> None:
    """Автокопія тек програми верстата агентом (Ф4, `equipment_agent_copy`):
    верстатам без налаштування — типові теки за їхньою системою (власник
    02.12.26), далі ввімкнені копії, коли настав час і верстат не фрезерує.
    Агент лише читає; архів лягає в сховища Ф3."""
    from app.services import equipment_agent_copy

    if stop_event.wait(EQUIPMENT_AGENT_COPY_INITIAL_DELAY_SECONDS):
        return
    while not stop_event.is_set():
        try:
            equipment_agent_copy.auto_configure(SessionLocal, should_stop=stop_event.is_set)
        except Exception:  # noqa: BLE001 — типові теки не валять застосунок
            logger.exception("Автокопія агентом: типові теки не підставлено")
        try:
            equipment_agent_copy.run_due(SessionLocal, should_stop=stop_event.is_set)
        except Exception:  # noqa: BLE001 — копія верстата не валить застосунок
            logger.exception("Автокопія агентом: прохід не вдався")
        if stop_event.wait(EQUIPMENT_AGENT_COPY_INTERVAL_SECONDS):
            return


TOOL_WATCH_INITIAL_DELAY_SECONDS = 90.0


def _tool_watch_worker(stop_event: Event) -> None:
    """Спостерігач за фрезами нових CORiTEC (`tool_watch`, TOOL_CHANGE_PLAN.md,
    етап 0): раз на 5 хв знімок гнізд із бази SmartControl через агента (лише
    читання) і запис змін, що можуть бути заміною фрези."""
    from app.services import tool_watch

    if stop_event.wait(TOOL_WATCH_INITIAL_DELAY_SECONDS):
        return
    while not stop_event.is_set():
        try:
            tool_watch.run_once(SessionLocal)
        except Exception:  # noqa: BLE001 — спостерігач за фрезами не валить застосунок
            logger.exception("Фрези: прохід спостерігача не вдався")
        if stop_event.wait(tool_watch.INTERVAL_SECONDS):
            return


MAIL_LINKS_INITIAL_DELAY_SECONDS = 45.0
MAIL_LINKS_INTERVAL_SECONDS = 60.0


def _mail_links_worker(stop_event: Event) -> None:
    """Файли за посиланням (Google Диск, ukr.net) для відправників з
    автоскачуванням — у фоні (власник 09.11.26, `app/services/mail_link_fetch.py`).
    Раз на хвилину, по одному файлу; окремо від синку пошти, бо великий файл
    качається хвилинами, а синку дано 180 с."""
    from app.mail_sync_service import zombie_fetch_blocks_files
    from app.services.mail_link_fetch import fetch_pending_once

    if stop_event.wait(MAIL_LINKS_INITIAL_DELAY_SECONDS):
        return
    while not stop_event.is_set():
        try:
            with SessionLocal() as db:
                fetch_pending_once(
                    db, should_stop=stop_event.is_set, blocked=zombie_fetch_blocks_files
                )
        except Exception:  # noqa: BLE001 — фонове скачування не валить застосунок
            logger.exception("Фонове скачування файлів за посиланням не вдалось")
        if stop_event.wait(MAIL_LINKS_INTERVAL_SECONDS):
            return


def _agent_versions_worker(stop_event: Event) -> None:
    """Версія агента на кожному верстаті — рідко й окремо від опитування екранів
    (`app/services/agent_versions.py`): там зайва секунда старить кадри решти."""
    from app.services import agent_versions

    if stop_event.wait(agent_versions.FIRST_DELAY_SECONDS):
        return
    while not stop_event.is_set():
        try:
            with SessionLocal() as db:
                agent_versions.refresh_once(db)
        except Exception:  # noqa: BLE001 — довідкове опитування не валить застосунок
            logger.exception("Версії агентів верстатів не оновлено")
        if stop_event.wait(agent_versions.REFRESH_SECONDS):
            return


STL_HEIGHT_INITIAL_DELAY_SECONDS = 60.0
# Прохід займає ~0,6 с у власному потоці (лог цеху 05.11.26), а до бейджа технік
# чекав до 3 хв: майже вся затримка була саме в цій паузі.
STL_HEIGHT_INTERVAL_SECONDS = 30.0


def _stl_height_worker(stop_event: Event) -> None:
    """Висота конструкції з STL для чіпа черги (ідея №29, власник 03.11.26,
    `app/services/stl_height.py`). Раз на 30 с: лише свіжі роботи з цирконію/
    ПММА до фрезерування і лише ті, чиї файли змінились (відбиток), тож самі
    STL читаємо рідко, а за кожен прохід лише переглядаємо теки."""
    from app.services.stl_height import measure_pending
    from app.settings_store import get_technician_files_path

    if stop_event.wait(STL_HEIGHT_INITIAL_DELAY_SECONDS):
        return
    while not stop_event.is_set():
        try:
            with SessionLocal() as db:
                export_root = (get_export_folder_path(db) or "").strip()
                measure_pending(
                    db, get_technician_files_path(db),
                    Path(export_root) if export_root else None,
                )
        except Exception:  # noqa: BLE001 — фонова мірка не валить застосунок
            logger.exception("Фонова мірка висоти STL не вдалась")
        if stop_event.wait(STL_HEIGHT_INTERVAL_SECONDS):
            return


# Слід різання програм (`app/services/program_tracks.py`, власник 14.11.26).
# Локальні теки — двічі на секунду, швидким сторожем: старий верстат ЗАБИРАЄ `.iso` з `C:\\CAM-out\\…` до
# себе, і слід треба зняти раніше. Мережеві (теки нових верстатів) — раз на 5 с,
# кожна своїм потоком: вимкнений ПК верстата висить на таймаутах і не має
# затримувати ні локальні, ні сусідів.
PROGRAM_TRACKS_LOCAL_INTERVAL_SECONDS = 0.25
PROGRAM_TRACKS_NETWORK_INTERVAL_SECONDS = 5.0
PROGRAM_TRACKS_INITIAL_DELAY_SECONDS = 40.0


def _program_tracks_loop(stop_event: Event, *, network: bool, interval: float) -> None:
    from app import log_throttle
    from app.services import program_tracks

    if stop_event.wait(PROGRAM_TRACKS_INITIAL_DELAY_SECONDS):
        return
    try:
        while not stop_event.is_set():
            try:
                if network:
                    program_tracks.network_pass(SessionLocal)
                else:
                    # Двічі на секунду: нову програму треба ВІДКРИТИ раніше, ніж
                    # верстат її забере (власник 14.11.26). У базу сторож ходить
                    # раз на 5 хв, сам перегляд — лише перелік кількох тек.
                    program_tracks.watch_once(SessionLocal)
            except Exception:  # noqa: BLE001 — фоновий збирач не валить застосунок
                # Сторож крутиться двічі на секунду — помилку пишемо не частіше разу на годину.
                skipped = log_throttle.due(f"program-tracks-loop:{network}")
                if skipped is not None:
                    logger.exception("Збирач сліду програм не відпрацював (мережеві теки: %s; ще %d разів відтоді)",
                                     network, skipped)
            if stop_event.wait(interval):
                return
    finally:
        if not network:
            program_tracks.release_all()


def _program_tracks_worker(stop_event: Event) -> None:
    _program_tracks_loop(stop_event, network=False, interval=PROGRAM_TRACKS_LOCAL_INTERVAL_SECONDS)


def _program_tracks_net_worker(stop_event: Event) -> None:
    _program_tracks_loop(stop_event, network=True, interval=PROGRAM_TRACKS_NETWORK_INTERVAL_SECONDS)


# Розкладка іконок Sum3D (`app/services/sum3d_layout.py`, власник 16.11.26):
# лише читання CAMWINC.INI і списку процесів camwinc.exe, щоб знайти, після
# чого панелі «злітають». Раз на 5 с — час зміни файлу й перелік процесів.
SUM3D_LAYOUT_INTERVAL_SECONDS = 5.0
SUM3D_LAYOUT_INITIAL_DELAY_SECONDS = 30.0
SUM3D_LAYOUT_INSTALLS_REFRESH_SECONDS = 300.0


def _sum3d_layout_worker(stop_event: Event) -> None:
    from app import log_throttle
    from app.services import sum3d_install, sum3d_layout

    if stop_event.wait(SUM3D_LAYOUT_INITIAL_DELAY_SECONDS):
        return
    paths: list[str] = []
    refreshed = 0.0
    while not stop_event.is_set():
        try:
            if time.monotonic() - refreshed > SUM3D_LAYOUT_INSTALLS_REFRESH_SECONDS:
                with SessionLocal() as db:
                    paths = [item.path for item in sum3d_install.read_installs(db)]
                refreshed = time.monotonic()
            sum3d_layout.watch_once(paths)
        except Exception:  # noqa: BLE001 — сторож не валить застосунок
            skipped = log_throttle.due("sum3d-layout-loop")
            if skipped is not None:
                logger.exception("Сторож розкладки Sum3D не відпрацював (ще %d разів відтоді)", skipped)
        if stop_event.wait(SUM3D_LAYOUT_INTERVAL_SECONDS):
            return


BOARD_MODELS_INTERVAL_SECONDS = 30.0
BOARD_MODELS_INITIAL_DELAY_SECONDS = 90.0


def _board_models_worker(stop_event: Event) -> None:
    """3D-моделі робіт для табло цеху (`app/services/board_models.py`).

    Раз на 30 с, лише коли табло ввімкнене: спершу роботи на шпинделях, потім
    свіжі з Sum3D (наперед, щоб нова програма на верстаті не чекала збірки).
    Прохід обмежений у часі; недороблене бере наступний. Раз на годину —
    прибирання кешу моделей."""
    from app.services import board_models, furnace_board
    from app.settings_store import get_technician_files_path

    if stop_event.wait(BOARD_MODELS_INITIAL_DELAY_SECONDS):
        return
    last_prune = 0.0
    while not stop_event.is_set():
        try:
            with SessionLocal() as db:
                # Тека проєктів Sum3D — для повної назви програм CORiTEC.
                from app.services import sum3d_names
                from app.settings_store import get_sum3d_projects_path

                sum3d_names.configure(get_sum3d_projects_path(db))
                # Тека дисків — для справжнього диска на плитці (`sum3d_disc`).
                from app.services import sum3d_disc
                from app.settings_store import get_setting

                sum3d_disc.configure(get_setting(db, "cam_blanks_path"))
                # 3D вимкнене в Налаштуваннях — моделі не готуємо зовсім.
                if furnace_board.board_enabled(db) and board_models.read_3d(db)["on"]:
                    export_root = (get_export_folder_path(db) or "").strip()
                    board_models.warm_once(
                        db, get_technician_files_path(db),
                        Path(export_root) if export_root else None,
                    )
            if time.monotonic() - last_prune > 3600:
                board_models.prune_cache()
                last_prune = time.monotonic()
        except Exception:  # noqa: BLE001 — фонова збірка не валить застосунок
            logger.exception("Фонова збірка 3D-моделей табло не вдалась")
        if stop_event.wait(BOARD_MODELS_INTERVAL_SECONDS):
            return


def _power_schedule_worker(stop_event: Event) -> None:
    """Графік відключень світла для черги цеху (`power_schedule`): раз на
    10 хв, а поки живого знімка немає — раз на 2 хв. Черга не задана — запитів
    немає взагалі. Зміна черги в налаштуваннях будить прохід одразу (`wake`)."""
    from app.services import power_schedule

    if stop_event.wait(5.0):
        return
    while not stop_event.is_set():
        fresh = True
        try:
            with SessionLocal() as db:
                group = power_schedule.load_config(db)
            power_schedule.wake.clear()
            if group:
                fresh = power_schedule.refresh(group, power_schedule.http_fetch_json)
        except Exception:  # noqa: BLE001 — віджет не має валити застосунок
            logger.exception("Графік світла: прохід не вдався")
            fresh = False
        for _ in range(power_schedule.REFRESH_SECONDS if fresh else 120):
            if stop_event.wait(1.0) or power_schedule.wake.is_set():
                break


def _power_watch_worker(stop_event: Event) -> None:
    """Перерва перед стартом (світло, вимкнення ПК) — один раз; далі мітка
    «живий» раз на хвилину. Див. `app/services/power_watch.py`."""
    from app.services import power_watch

    try:
        with SessionLocal() as db:
            power_watch.check_on_start(db)
    except Exception:  # noqa: BLE001 — сторож не має валити застосунок
        logger.exception("Перерву перед стартом не розібрано")
    while not stop_event.wait(power_watch.BEAT_SECONDS):
        try:
            with SessionLocal() as db:
                power_watch.beat(db, datetime.now())
                db.commit()
        except Exception:  # noqa: BLE001
            logger.exception("Мітку «живий» не записано")


# Спостерігач журналу рішень: раз на хвилину порівнює стан листів і робіт із
# попереднім. Раз на добу (після 04:30, коли цех майже не працює) — копія
# журналу, сторож увімкнених правил і перерахунок кандидатів окремим процесом.
DECISIONS_INTERVAL_SECONDS = 60
DECISIONS_INITIAL_DELAY_SECONDS = 60
DECISIONS_NIGHT_HOUR = 4


def _decisions_nightly() -> None:
    folder = DATA_DIR / "backups" / "decisions"
    for what, action in (
        ("копія", lambda: decisions_store.snapshot(folder)),
        ("прибирання", decisions_store.prune),
        ("сторож правил", _decisions_pause_bad),
        ("кандидати", _learning_mine_now),
    ):
        try:
            action()
        except Exception:
            logger.exception("Журнал рішень: нічний крок «%s» не вдався", what)


def _decisions_pause_bad() -> None:
    with SessionLocal() as db:
        paused = decision_learn.pause_bad(db)
        if paused:
            db.commit()
            logger.warning("Навчання: вимкнено правил, які виправляють: %d", len(paused))
        changed = disc_choice.review(db)
        db.commit()
        if changed:
            logger.warning("Навчання: порядок дисків — %s", changed)


def _decisions_worker(stop_event: Event) -> None:
    if stop_event.wait(DECISIONS_INITIAL_DELAY_SECONDS):
        return
    night_done: date | None = None
    while not stop_event.is_set():
        try:
            with SessionLocal() as db:
                decision_observer.observe(db)
        except Exception:
            if log_throttle.due("decisions-observe") is not None:
                logger.exception("Журнал рішень: прохід спостерігача не вдався")
        try:
            with SessionLocal() as db:
                disc_watch.observe(db)
        except Exception:
            if log_throttle.due("disc-watch") is not None:
                logger.exception("Журнал рішень: вибори дисків не записано")
        now = datetime.now()
        if now.hour == DECISIONS_NIGHT_HOUR and night_done != now.date():
            night_done = now.date()
            _decisions_nightly()
        stop_event.wait(DECISIONS_INTERVAL_SECONDS)


@dataclass
class _BackgroundWorker:
    """Один фоновий daemon-потік і його вимикач. Раніше кожен воркер
    заводився в lifespan вручну п'ятьма однаковими блоками start/stop —
    легко було проґавити один при зупинці. Тепер це список, а не копіпаст:
    видно всі фонові процеси в одному місці, і додати новий (напр. майбутній
    моніторинг печей) — один рядок.

    Логіку самих воркерів НЕ чіпаємо — вона лишається у web.py; це лише
    впорядкування їхнього життєвого циклу (перший, найбезпечніший крок
    розбиття, див. ARCHITECTURE_PLAN.md)."""
    name: str
    target: Callable
    stop_event: Event = field(default_factory=Event)
    thread: Thread | None = None

    def start(self) -> None:
        self.thread = Thread(target=self._run, name=self.name, daemon=True)
        self.thread.start()

    def _run(self) -> None:
        """Вихід воркера без `stop()` — у лог (ревʼю 28.11.26). Перезапуску
        немає свідомо: лише слід. Раніше впалий воркер зникав мовчки, а
        опитування верстатів чи синк просто переставали йти без жодного рядка."""
        try:
            self.target(self.stop_event)
        except Exception:
            # Не перекидаємо далі: у зібраному exe stderr немає, і стандартний
            # threading.excepthook нікуди б цього не записав.
            logger.exception("Фонова задача %s впала й більше не працює", self.name)
            return
        if not self.stop_event.is_set():
            logger.info("Фонова задача %s завершилась сама (зупинки не було)", self.name)

    def stop(self, timeout: float = 1.0) -> None:
        self.stop_event.set()
        if self.thread is not None:
            self.thread.join(timeout=timeout)


def _quiet_benign_proactor_reset(loop, context: dict) -> None:
    """Обробник винятків event loop, який глушить ОДИН відомий нешкідливий
    випадок Windows і все інше віддає дефолту без змін.

    Коли браузер (чи будь-який клієнт) рве TCP-зʼєднання під час відповіді,
    подієвий цикл Windows (Proactor) кидає `ConnectionResetError [WinError
    10054]` уже після того, як зʼєднання зникло, — усередині власного колбека
    `_ProactorBasePipeTransport._call_connection_lost`. Дефолтний обробник
    asyncio пише це як `ERROR asyncio: Exception in callback ...`, хоча
    робити з ним нічого: відповідь віддавати нема кому, стан застосунку цілий.
    Бойовий лог 17–19.09.26 показав такі рядки в добовому звіті бота як
    «помилки», лякаючи червоним щоранку.

    Ми НЕ ховаємо помилки: звужуємо саме до цього транспортного колбека з
    саме `ConnectionResetError`. Будь-який інший виняток (у т.ч. інший
    `ConnectionResetError` не з цього колбека) іде в
    `loop.default_exception_handler` як раніше, тож справжні збої видно.
    """
    exc = context.get("exception")
    handle = context.get("handle")
    if isinstance(exc, ConnectionResetError) and "_call_connection_lost" in repr(handle):
        logger.debug("Клієнт розірвав зʼєднання під час відповіді (WinError 10054)")
        return
    loop.default_exception_handler(context)


@asynccontextmanager
async def lifespan(_: FastAPI):
    # Приглушити відомий нешкідливий шум event loop на Windows (обрив клієнта
    # під час відповіді) — ставиться на ЖИВИЙ цикл застосунку, той самий, що
    # обслуговує HTTP і кидає цей виняток. Решта винятків циклу логуються як
    # раніше (див. _quiet_benign_proactor_reset).
    try:
        asyncio.get_running_loop().set_exception_handler(_quiet_benign_proactor_reset)
    except Exception:  # noqa: BLE001 — обробник шуму не має блокувати старт
        logger.debug("Не вдалося поставити обробник винятків event loop", exc_info=True)
    # Схему доводить до голови міграцій `app.schema.ensure_schema` — той самий
    # код, що й у Windows-лаунчері. Раніше тут стояв голий `create_all`, який
    # створює відсутні таблиці, але НЕ додає колонку в наявну: база тихо
    # відставала від моделей до першої нової колонки, а тоді падав кожен запит
    # до тієї таблиці (03.09.26, `machines.agent_token_encrypted` — 500 на всьому
    # застосунку при зелених тестах). KUUBMILL_SCHEMA_MANAGED=1 означає, що
    # міграції вже прогнав лаунчер ДО імпорту застосунку.
    if os.environ.get("KUUBMILL_SCHEMA_MANAGED") != "1":
        ensure_schema(db_file, DATA_DIR / "backups")
    # Межа робочого дня (нічні зміни) — у памʼять процесу на старті.
    try:
        with SessionLocal() as _db:
            set_rollover(get_day_rollover_time(_db))
    except Exception:  # noqa: BLE001 — налаштування не мають блокувати старт
        logger.debug("Межу робочого дня не прочитано, лишається типова", exc_info=True)
    # Seed the material catalog and classify any still-unresolved orders once at
    # boot. Idempotent and cheap; covers both the create_all path (no migration
    # seed) and the first boot after the 0005 upgrade backfills existing rows.
    # Never let it block startup.
    with SessionLocal() as db:
        try:
            ensure_seeded(db)
            backfill_orders(db)
            db.commit()
        except Exception:
            db.rollback()
            logger.exception("Material catalog seed/backfill at startup failed")

    # Перша дія після міграцій: звірити базу зі знімком, знятим перед
    # встановленням оновлення. Мовчить, якщо оновлення не було.
    with SessionLocal() as db:
        try:
            check_after_update(db)
            db.commit()
        except Exception:
            db.rollback()
            logger.exception("Звірка стану після оновлення не виконалась")

    # Warm the sheet write-back worker's cache (open the spreadsheet once) so the
    # very first operator edit reflects in the sheet in ~3s instead of ~40s. Best
    # effort — skips silently if the sheet isn't configured or is unreachable.
    _sheet_writeback_pool.submit(_warm_sheet_writeback)

    # Журнал рішень (`decisions.db`). Збій тут не має права зупинити старт.
    try:
        decisions_store.configure(decisions_store.default_path())
    except Exception:
        logger.exception("Журнал рішень не ввімкнувся")

    workers = [
        _BackgroundWorker("order-desk-mail-sync", _mail_sync_worker),
        _BackgroundWorker("order-desk-sheet-sync", _sheet_sync_worker),
        _BackgroundWorker("order-desk-update-check", _update_check_worker),
        _BackgroundWorker("order-desk-monthly-backup", _monthly_backup_worker),
        _BackgroundWorker("kuubmill-sheet-backup", _sheet_backup_worker),
        _BackgroundWorker("order-desk-export-warm", _export_warm_worker),
        _BackgroundWorker("kuubmill-folder-warm", _folder_warm_worker),
        _BackgroundWorker("order-desk-shift-images-prune", _shift_images_prune_worker),
        _BackgroundWorker("order-desk-furnace", _furnace_worker),
        _BackgroundWorker("order-desk-machines", _machine_worker),
        _BackgroundWorker("kuubmill-telegram-out", _telegram_outbound_worker),
        _BackgroundWorker("kuubmill-telegram-in", _telegram_inbound_worker),
        _BackgroundWorker("kuubmill-furnace-board", _furnace_board_worker),
        _BackgroundWorker("kuubmill-mcp-gateway", _mcp_gateway_worker),
        _BackgroundWorker("kuubmill-system-load", _system_load_worker),
        _BackgroundWorker("kuubmill-cam-blanks", _blanks_worker),
        _BackgroundWorker("kuubmill-vyrobitok-freeze", _vyrobitok_freeze_worker),
        _BackgroundWorker("kuubmill-stats-forecast", _stats_forecast_worker),
        _BackgroundWorker("kuubmill-desktop-popup", _desktop_popup_worker),
        _BackgroundWorker("kuubmill-material-guard", _material_guard_worker),
        _BackgroundWorker("kuubmill-stl-height", _stl_height_worker),
        _BackgroundWorker("kuubmill-board-models", _board_models_worker),
        _BackgroundWorker("kuubmill-program-tracks", _program_tracks_worker),
        _BackgroundWorker("kuubmill-program-tracks-net", _program_tracks_net_worker),
        _BackgroundWorker("kuubmill-sum3d-layout", _sum3d_layout_worker),
        _BackgroundWorker("kuubmill-mail-links", _mail_links_worker),
        _BackgroundWorker("kuubmill-agent-versions", _agent_versions_worker),
        _BackgroundWorker("kuubmill-power-watch", _power_watch_worker),
        _BackgroundWorker("kuubmill-power-schedule", _power_schedule_worker),
        _BackgroundWorker("kuubmill-decisions", _decisions_worker),
        _BackgroundWorker("kuubmill-equipment-runtime", _equipment_runtime_worker),
        _BackgroundWorker("kuubmill-equipment-files", _equipment_files_worker),
        _BackgroundWorker("kuubmill-equipment-agent-copy", _equipment_agent_copy_worker),
        _BackgroundWorker("kuubmill-tool-watch", _tool_watch_worker),
    ]
    for w in workers:
        w.start()
    try:
        yield
    finally:
        # Дописати правки, що стоять у пачці (черга Sum3D). Без цього вони не
        # губляться — позначка `sum3d_pending` тримає їх, і фоновий повтор
        # допише при наступному запуску, — але чекати на перезапуск немає
        # причин, коли запис триває частку секунди.
        try:
            flush_field_batch_now(timeout=10.0)
        except Exception:
            logger.exception("Пачку правок не дописано на вимкненні")
        for w in workers:
            w.stop()
        decisions_store.shutdown()
        # Штатний вихід: наступний старт не прийме цю перерву за аварію.
        try:
            from app.services import power_watch

            with SessionLocal() as db:
                power_watch.mark_clean_exit(db, datetime.now())
                db.commit()
        except Exception:  # noqa: BLE001
            logger.exception("Мітку штатного виходу не записано")


def _mark_route_entry() -> None:
    """Скільки минуло від входу в застосунок до початку самого обробника.

    Це залежність на ВСІ роути, і вона відповідає на питання, якого раніше не
    можна було поставити: скільки з'їдає каркас до нашого коду. Сюди падає
    ланцюг middleware (сесія, ліцензія, no-store) і — головне — очікування
    вільного потоку в пулі: синхронні GET-сторінки виконуються не в event
    loop, а в threadpool, і поки фонові воркери (синк таблиці, опитування
    печей і верстатів) тримають потоки, запит оператора просто СТОЇТЬ. Без
    цього числа така затримка виглядала б як «повільна сторінка».
    """
    perf.mark_route_entry()


app = FastAPI(
    title="KuubMill",
    lifespan=lifespan,
    dependencies=[Depends(_mark_route_entry)],
    # KuubMill has no API clients — the schema only ever served as a free map of
    # every route and form field to anyone who reached the port without logging
    # in (audit 05.09.26, security M-5).
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)
app.add_middleware(
    SessionMiddleware,
    secret_key=SESSION_SECRET_KEY,
    # SameSite=Strict IS this app's CSRF defence: it drops cross-site POSTs, and
    # every mutation here is a POST. Loosening it to "lax" silently opens every
    # HTMX mutation to any page in the operator's browser — tests/test_security_hardening.py
    # guards this value on purpose.
    same_site="strict",
    # HTTP без TLS — і на петлі, і в мережі цеху («Робота з інших ПК»,
    # app/services/network_access.py): власник свідомо відкинув самопідписаний
    # сертифікат (12.09.26). Кука з `Secure` по http не поставилась би взагалі.
    https_only=False,
    max_age=8 * 60 * 60,
)


# ── Сторінки помилок ──────────────────────────────────────────────────────
# До цього їх не було: FastAPI віддавав голий «Internal Server Error» чорним
# текстом на білому — оператор біля верстата бачив зламаний застосунок без
# назви, без виходу назад і без натяку, що робити.
#
# Текст винятку у відповідь НЕ йде: він може містити шляхи, фрагменти рядків
# таблиці й імена клієнтів. У лог — так, на екран — ні.

_ERROR_COPY = {
    404: ("Сторінки немає", "Можливо, роботу вже прибрали з черги або посилання застаріло."),
    403: ("Доступ закрито", "Ця дія доступна лише адміністратору або лише з цього комп'ютера."),
    409: ("Уже оброблено", "Хтось встиг зробити це раніше — оновіть сторінку, щоб побачити свіжий стан."),
    500: ("Щось пішло не так", "Помилка на боці застосунку. Дані не втрачені — спробуйте ще раз."),
}


def _error_page(request: Request, code: int) -> Response:
    title, message = _ERROR_COPY.get(code, _ERROR_COPY[500])
    return templates.TemplateResponse(
        request,
        "error.html",
        {
            "code": code,
            "title": title,
            "message": message,
            "log_path": str(data_dir() / "logs" / "kuubmill.log"),
        },
        status_code=code,
    )


def _wants_html(request: Request) -> bool:
    """HTMX-фрагменти й API лишають звичайну JSON/текстову відповідь: сторінка
    помилки, вставлена в середину таблиці, зіпсувала б розмітку черги."""
    if request.headers.get("HX-Request"):
        return False
    return "text/html" in request.headers.get("accept", "")


@app.exception_handler(StarletteHTTPException)
async def http_error_handler(request: Request, exc: StarletteHTTPException):
    if exc.status_code in _ERROR_COPY and _wants_html(request):
        return _error_page(request, exc.status_code)
    return await http_exception_handler(request, exc)


@app.exception_handler(Exception)
async def unhandled_error_handler(request: Request, exc: Exception):
    logger.exception("Необроблена помилка на %s %s", request.method, request.url.path)
    if _wants_html(request):
        return _error_page(request, 500)
    raise exc


# Paths that must work with zero license, zero session, zero DB assumptions:
# /health is polled by the release-workflow smoke test (.github/workflows/release.yml)
# before any activation happens, and /static serves the CSS/JS the /license
# screen itself needs to render.
_LICENSE_EXEMPT_PATH_PREFIXES = ("/static/",)
_LICENSE_EXEMPT_PATHS = ("/health", "/license")


_MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


@app.middleware("http")
async def same_origin_guard(request: Request, call_next):
    """CSRF-стіна для мутацій + заборона фреймити нас із чужого origin.

    `SameSite=Strict` (нижче, SessionMiddleware) відсікає крос-САЙТОВІ POST-и,
    але site ігнорує порт: `http://127.0.0.1:8002` (dev) і `:8000` (прод) —
    один site, і кука оператора летить у POST з будь-якої локальної сторінки.
    Тому кожна мутація мусить приходити з НАШОГО origin (host:port):
      * є заголовок Origin — він має збігатись із Host;
      * Origin нема, але браузер каже Sec-Fetch-Site: cross-site/same-site —
        теж чужий (same-site = інший порт того самого хоста).
    Запити без обох заголовків (curl, тести, старі клієнти) проходять — це не
    браузер із чужою вкладкою. Ревʼю 07.09.26 (core/security HIGH-2).
    """
    if request.method in _MUTATING_METHODS:
        origin = request.headers.get("origin")
        host = request.headers.get("host", "")
        if origin is not None:
            if urlsplit(origin).netloc != host:
                return JSONResponse(
                    {"detail": "запит з іншого джерела відхилено"}, status_code=403
                )
        elif request.headers.get("sec-fetch-site") in ("cross-site", "same-site"):
            return JSONResponse(
                {"detail": "запит з іншого джерела відхилено"}, status_code=403
            )
    response = await call_next(request)
    # Картку роботи ми самі показуємо у власному iframe (слайдовер черги) —
    # тому SAMEORIGIN, не DENY. Origin тут враховує порт.
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    return response


@app.middleware("http")
async def no_store_html(request: Request, call_next):
    """Stop the browser caching dynamic HTML pages.

    Static assets already cache-bust via static_ver()'s ?v=<mtime>, but the
    TemplateResponse HTML itself carried no cache header, so after an app
    upgrade a browser could keep serving a stale page (e.g. mail triage with
    the old floating STL popup) until a hard refresh. HTML is per-session and
    changes constantly (queue, mail) — it must never be cached; static files
    (their own content-type, not text/html) are untouched and stay cacheable.
    """
    response = await call_next(request)
    content_type = response.headers.get("content-type", "")
    if content_type.startswith("text/html"):
        response.headers["Cache-Control"] = "no-store, must-revalidate"
    return response


def _read_license_status():
    db = SessionLocal()
    try:
        return get_license_status(db)
    finally:
        db.close()


@app.middleware("http")
async def license_gate(request: Request, call_next):
    """Block the entire application — even /setup and /login — without a valid license.

    НЕ найзовнішній, хоч так і було написано тут роками. `add_middleware`
    вставляє в початок списку, тож фактичний порядок ззовні всередину:
    ServerError → log_slow_requests → license_gate → no_store_html →
    SessionMiddleware → router. Важливий наслідок: цей гейт працює ДО
    SessionMiddleware, тобто `request.session` тут ще НЕ існує — не додавайте
    сюди читання сесії (ревʼю 07.09.26, K.9).

    Читає власну сесію БД, бо ін'єкція залежностей на рівні middleware
    недоступна.
    """
    path = request.url.path
    if path in _LICENSE_EXEMPT_PATHS or path.startswith(_LICENSE_EXEMPT_PATH_PREFIXES):
        return await call_next(request)

    # У розкладку окремою фазою: цей гейт стоїть на КОЖНОМУ запиті, відкриває
    # власну сесію й читає зашифроване значення — тобто коштує і бази, і
    # розшифрування. Раніше його час осідав у «total» як нічий.
    # 28.11.26: дійсний статус — з кешу (`license.cached_valid_status`), а
    # читання бази — у threadpool, не на event loop. 26.11.26 пул з'єднань
    # вичерпався, і цей гейт на кожному запиті чекав з'єднання 30 с просто в
    # потоці event loop: стояв увесь сервер, разом із /health (18 хв).
    with perf.span("license"):
        now = time.monotonic()
        cached = license_module.cached_valid_status(now)
        if cached is not None:
            status = cached
        else:
            status = await run_in_threadpool(_read_license_status)
            license_module.remember_status(status, now)

    if not status.valid:
        return RedirectResponse("/license", status_code=303)
    return await call_next(request)


@app.middleware("http")
async def log_slow_requests(request: Request, call_next):
    """Заміряти КОЖЕН запит і лишити слід, який можна прочитати з екрана.

    Раніше тут була лише попереджувальна лінія для запитів довших за секунду —
    сума без розкладки. Скаргу «перемикання між вкладками ~5 секунд» вона
    підтверджувала, але не пояснювала. Тепер той самий прохід збирає фази
    (`app.perf`), віддає їх заголовком `Server-Timing` і кладе пробу в
    кільцевий буфер для `/diag/perf`. Гучний рядок у логу лишається — але вже
    з розкладкою.
    """
    request_id = uuid4().hex[:12]
    recorder = perf.start(request_id)
    response = None
    try:
        response = await call_next(request)
        return response
    finally:
        # Той самий годинник, що й у фазах (perf_counter), інакше сума фаз і
        # загальний час міряються різними лінійками.
        duration = time.perf_counter() - recorder.started
        phases = dict(recorder.phases)
        perf.finish()
        # Статику й самий діагностичний екран не пишемо: перший — шум, другий
        # міряв би сам себе й витісняв корисні проби з буфера.
        path = request.url.path
        if not path.startswith("/static/") and not path.startswith("/diag/"):
            perf.record(
                method=request.method, path=path, query=request.url.query,
                status=getattr(response, "status_code", 0),
                server_seconds=duration, phases=phases, request_id=request_id,
            )
            headers = getattr(response, "headers", None)
            if headers is not None:
                headers["Server-Timing"] = perf.server_timing_header(phases, duration)
                headers["X-Perf-Id"] = request_id
        if duration >= 1.0:
            breakdown = ", ".join(
                f"{name} {value:.2f}с" for name, value in sorted(
                    phases.items(), key=lambda kv: -kv[1]
                ) if name != "rows"
            )
            logger.warning(
                "Slow request: %s %s took %.3fs%s",
                request.method, path, duration,
                f" [{breakdown}]" if breakdown else "",
            )


# Вимірювання стоїть ОСТАННІМ навмисно. Starlette розкручує middleware у
# зворотному порядку: доданий останнім — найзовнішній. Поки цей блок стояв
# вище, він опинявся ВСЕРЕДИНІ гейту ліцензії, і час самого гейту (власна
# сесія + розшифрування) не потрапляв ані у фази, ані в загальну суму —
# тобто інструмент мовчки не бачив частину шляху, який чекає оператор.
app.mount("/static", StaticFiles(directory=str(resource_path("app/static"))), name="static")


@app.get("/health", include_in_schema=False)
def health(response: Response) -> dict:
    """Чи застосунок ПРАЦЮЄ, а не лише чи відповідає порт.

    Раніше повертав `{"status": "ok", "version": ...}`, не торкаючись нічого.
    Наслідок: сторож після оновлення (`app/update_check.py`) пінгував відкритий
    порт і рапортував успіх навіть тоді, коли база була недоступна, а всі
    фонові процеси мертві (аудит 08.09.26).

    Тепер перевіряє те, від чого залежить робота цеху:

      * база відповідає на запит;
      * фонові синки не мовчать довше за свій дозволений інтервал.

    503 при проблемі — щоб сторож оновлення міг ВІДКОТИТИ, а не рапортувати
    «встановлено» на застосунку, який не працює.

    Звичайний `def`, не `async`: тепер тут є звернення до бази, а синхронний
    код на event loop блокує застосунок для всіх (див.
    tests/test_event_loop_hygiene.py). Секретів не віддає — лише версію,
    ознаки живості й вік мовчання.
    """
    checks: dict[str, str] = {}
    healthy = True

    try:
        with SessionLocal() as db:
            db.execute(sa_text("SELECT 1"))
        checks["db"] = "ok"
    except Exception as exc:  # noqa: BLE001 — проба не має падати, вона доповідає
        checks["db"] = f"error: {type(exc).__name__}"
        healthy = False

    now = datetime.now()
    for key, interval in (
        ("mail", MAIL_SYNC_INTERVAL_SECONDS),
        ("sheet", SHEET_SYNC_INTERVAL_SECONDS),
    ):
        hb = sync_heartbeats.get(key)
        if hb is None or hb.last_attempt_at is None:
            # Ще не було жодного тіку — це не поломка, а щойно запущений
            # застосунок. Мовчимо, а не червонимо.
            checks[key] = "starting"
            continue
        age = (now - hb.last_attempt_at).total_seconds()
        if age > interval * STALE_HEARTBEAT_MULTIPLIER:
            checks[key] = f"stale: {int(age)}s"
            healthy = False
        else:
            checks[key] = "ok"

    if not healthy:
        response.status_code = 503
    return {"status": "ok" if healthy else "degraded", "version": VERSION, "checks": checks}


# Вхід, ліцензія і кабінет оператора живуть в app/routers/auth.py.
app.include_router(auth_router)


# Черга робіт (основний екран) і ручні дії над синхронізацією живуть
# в app/routers/queue.py.
app.include_router(queue_router)


# Паспорт роботи, дії над нею, скасування і журнал живуть
# в app/routers/orders.py.
app.include_router(orders_router)


# Архів («Хроніка») живе в app/routers/archive.py.
app.include_router(archive_router)


# Екран видачі живе в app/routers/handout.py.
app.include_router(handout_router)


# STL-прев'ю живе в app/routers/stl.py. include_router стоїть саме тут, де
# ці роути й були оголошені, — порядок реєстрації в застосунку не змінюється.
app.include_router(stl_router)


# Статистика живе в app/routers/stats.py.
app.include_router(stats_router)


# Виробіток — місячний облік одиниць для ЗП — живе в app/routers/vyrobitok.py.
app.include_router(vyrobitok_router)


# Екран «Клієнти» живе в app/routers/clients.py.
app.include_router(clients_router)


# Підказки матеріалу/клієнта для форми «Додати роботу» (HTMX-фрагменти).
app.include_router(suggest_router)


# Налаштування (адмін) живуть у пакеті app/routers/settings/ — по модулю на
# тему; спільний router збирає __init__.py.
app.include_router(settings_router)


# Тріаж пошти й фільтри живуть в app/routers/mail.py.
app.include_router(mail_router)


# Дошка передачі зміни живе в app/routers/shift.py.
app.include_router(shift_router)


# Екран печей (тільки перегляд) живе в app/routers/furnace.py.
app.include_router(furnace_router)
# Верстати — живі кадри екранів RemiCORE, дзеркало пічного модуля.
app.include_router(machines_router)
# Віджет «Світло» в шапці CRM — власний хвилинний полл (app/routers/power.py).
app.include_router(power_router)
# «Нові диски» — узяті з архіву диски й замовлення на склад (замінив
# розділ налаштувань «Заготовки», 10.09.26).
app.include_router(discs_router)
# Обладнання (01.12.26, EQUIPMENT_BRIEF.md, етап Ф1): паспорти й журнал ТО.
app.include_router(equipment_router)
app.include_router(tools_router)
# Підказка диска в картці листа (12.11.26) — окремий ледачий запит.
app.include_router(disc_hint_router)
# Сторож матеріалу (18.11.26): червоні картки «замовлено ≠ фрезерується».
app.include_router(material_guard_router)
# Піч без зв'язку під час спікання (20.11.26): смуга на всіх екранах.
app.include_router(furnace_power_router)
# Скринька невідомих екранів — кадри, на яких читач печей і верстатів
# спіткнувся, і рядок-підпис від людини до них.
app.include_router(screens_router)
# Форма зворотного зв'язку — приймання звернень + адмін-стрічка «Вхідні».
app.include_router(feedback_router)
# Діагностика швидкодії. Middleware вимірювання пропускає /diag/, щоб екран
# не міряв сам себе й не витісняв корисні проби з буфера.
app.include_router(diag_router)
# Журнал синку (адмін): SyncLog стрічкою + кружок здоровʼя в рейці.
app.include_router(sync_journal_router)
# «Що не так» — проблеми людською мовою. Читає те, що вже пишуть інші
# підсистеми (журнал синку, журнал обривів, звірка після оновлення), і
# нічого не записує: друга правда про ту саму подію рано чи пізно
# розійшлась би з першою.
app.include_router(whats_wrong_router)
# «Де ця робота?» — розслідування по наряду. Читає базу і ЛОКАЛЬНІ копії
# вкладок (app/sheet_backup.py), тому відповідає навіть тоді, коли
# роботи в базі немає, і не витрачає квоту Google.
app.include_router(order_trace_router)
# Журнал рішень: «Навчання» (адмін) і «Чому так» у паспорті роботи.
app.include_router(learning_router)
# MCP по HTTP (`POST /mcp`) — структурований зріз стану для Claude Code на
# ЦІЙ машині. Лише читання, лише loopback; сесії оператора немає свідомо
# (див. app/routers/mcp.py).
app.include_router(mcp_router)
# Палітра команд (Ctrl+K): перелік екранів під роль + швидкий пошук робіт.
app.include_router(palette_router)
