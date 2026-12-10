"""Піч перестала відповідати під час спікання (власник 20.11.26).

Піч живиться від батареї резервного живлення, і батарея може сісти посеред
спікання. Тоді табло печі (VNC) просто мовчить. Правило:

* останній кадр, на якому піч ще відповідала, показував RUN;
* відтоді піч не відповідає щонайменше `OFFLINE_AFTER_SECONDS` (власник: 1 хв;
  кадр раз на 6 с, тож короткий збій мережі сюди не долітає);
* → запис `FurnaceOutage` і повідомлення на всіх екранах CRM, доки хтось не
  натисне «Зрозуміло». Коли піч знову відповіла — у записі час повернення.

Мовчання печі й обрив мережі ззовні однакові, тому текст каже «не відповідає»,
а не «вимкнулась». Статус WAIT (піч не пече) повідомлення не дає ніколи: ніч,
вимкнена на вихідні піч — нормальний стан.

Аварія на табло й обрив циклу (11.12.26, після обриву «Бочки» 09.12: червоне
вікно «СЛИШКОМ БОЛЬШАЯ ТЕМПЕРАТУРА», потім «ДАТЧИК ПОВРЕЖДЕН», цикл став на
289-й хвилині з 561, а KuubMill мовчав) — ті самі записи з причиною:

* `alarm` — червоне вікно поверх табло (`furnace_ocr.read_alarm`) на двох
  кадрах щонайменше `ALARM_CONFIRM_SECONDS`; закривається, коли вікно зникло;
* `aborted` — RUN змінився на WAIT, коли до кінця програми за правим
  лічильником лишалось ≥ `ABORT_MIN_REMAINING_SECONDS`. Звичайний кінець
  програми — лічильник біля нуля; у спокої він показує повну тривалість
  наступної програми, тому дивимось на ОСТАННІЙ кадр RUN, а не на WAIT.

Кожен новий запис ще й іде в Telegram (кому ввімкнено 🔔) і у власне вікно
KuubMill поверх програм — уночі в цеху екрана CRM ніхто не бачить.

Хто бачить — `feature_access` (доступ від адміна + власний перемикач у
Кабінеті). Знімає будь-хто, у кого повідомлення є: воно спільне.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import furnace_ocr
from app.furnace_ocr import STATUS_RUN, STATUS_WAIT
from app.models import FurnaceOutage, FurnaceReading, User
from app.services import feature_access

logger = logging.getLogger(__name__)

FEATURE = feature_access.BY_KEY["furnace_power"]

OFFLINE_AFTER_SECONDS = 60.0
# Стан печі, який давно не оновлювався (піч прибрали з налаштувань, воркер
# стоїть), — не привід для повідомлення: ми не знаємо, що з нею.
STALE_STATE_SECONDS = 120.0
# Після рестарту пам'яті немає — останній відомий статус береться з бази, але
# лише свіжий: програма стояла годину — що робила піч, невідомо.
DB_FALLBACK_MAX_AGE = timedelta(minutes=15)

REASON_SILENT = ""
REASON_ALARM = "alarm"
REASON_ABORTED = "aborted"
# Червоне вікно мусить протриматись на двох кадрах (кадр раз на 6 с).
ALARM_CONFIRM_SECONDS = 10.0
# Обрив: до кінця програми лишалось щонайменше стільки. Звичайний кінець —
# останній кадр RUN за хвилину до нуля (рядок у базі щохвилини).
ABORT_MIN_REMAINING_SECONDS = 10 * 60
# Останній кадр RUN з лічильником давніший — що було між ними, невідомо.
ABORT_MAX_GAP = timedelta(minutes=5)

_KNOWN = (STATUS_RUN, STATUS_WAIT)


@dataclass
class _Seen:
    at: datetime          # останній кадр, на якому піч відповідала
    status: str           # останній ВПЕВНЕНИЙ статус (RUN/WAIT)
    temp_c: Optional[int] = None
    # Правий лічильник (залишок програми) на останньому кадрі RUN і час кадру.
    run_remaining: Optional[int] = None
    run_at: Optional[datetime] = None


_last: dict[str, _Seen] = {}
_db_checked: set[str] = set()
_alarm_first: dict[str, tuple[str, datetime]] = {}
# Обрив, побачений на одному кадрі WAIT: (останній RUN, скільки лишалось, перший WAIT).
_abort_pending: dict[str, tuple[_Seen, int, datetime]] = {}
_lock = threading.Lock()


def reset_memory() -> None:
    """Для тестів і зміни адреси печі."""
    with _lock:
        _last.clear()
        _db_checked.clear()
        _alarm_first.clear()
        _abort_pending.clear()


def _from_db(db: Session, key: str, now: datetime) -> Optional[_Seen]:
    row = db.scalars(
        select(FurnaceReading)
        .where(FurnaceReading.host == key, FurnaceReading.error.is_(None),
               FurnaceReading.status.in_(_KNOWN))
        .order_by(FurnaceReading.captured_at.desc())
        .limit(1)
    ).first()
    if row is None or now - row.captured_at > DB_FALLBACK_MAX_AGE:
        return None
    seen = _Seen(at=row.captured_at, status=row.status, temp_c=row.temp_c)
    if row.status == STATUS_RUN:
        seen.run_remaining, seen.run_at = row.remaining_seconds, row.captured_at
    return seen


def _fmt_left(seconds: int) -> str:
    hours, rest = divmod(max(0, int(seconds)), 3600)
    return f"{hours}:{rest // 60:02d}"


def _aborted_left(seen: Optional[_Seen], status: str, at: datetime) -> Optional[int]:
    """Скільки лишалось до кінця програми, якщо RUN → WAIT — обрив; інакше None."""
    if seen is None or seen.status != STATUS_RUN or status != STATUS_WAIT:
        return None
    if seen.run_remaining is None or seen.run_at is None or at - seen.run_at > ABORT_MAX_GAP:
        return None
    left = seen.run_remaining - int((at - seen.run_at).total_seconds())
    return left if left >= ABORT_MIN_REMAINING_SECONDS else None


def _note_ok(db: Session, key: str, state: Any, name: str = "") -> None:
    at = state.captured_at
    status = state.status
    alarm = getattr(getattr(state, "reading", None), "alarm", None)
    remaining = getattr(state, "remaining_seconds", None)
    with _lock:
        seen = _last.get(key)
        need_db = seen is None and key not in _db_checked
        if need_db:
            _db_checked.add(key)
    if need_db:
        seen = _from_db(db, key, at)
    left = _aborted_left(seen, status, at)
    with _lock:
        if status in _KNOWN:
            new = _Seen(at=at, status=status, temp_c=state.temp_c)
            if status == STATUS_RUN and remaining is not None:
                new.run_remaining, new.run_at = remaining, at
            elif status == STATUS_RUN and seen is not None:
                new.run_remaining, new.run_at = seen.run_remaining, seen.run_at
            _last[key] = new
        elif seen is not None:
            # Кадр є, статус не впевнений (сигнали розійшлись) — піч жива,
            # статус лишається попередній.
            seen.at = at
            if state.temp_c is not None:
                seen.temp_c = state.temp_c
            _last.setdefault(key, seen)
    open_rows = db.scalars(
        select(FurnaceOutage).where(FurnaceOutage.furnace_key == key, FurnaceOutage.recovered_at.is_(None),
                                    FurnaceOutage.reason == REASON_SILENT)
    ).all()
    if open_rows:
        for row in open_rows:
            row.recovered_at = at
        db.commit()
        logger.info("Піч %s знову відповідає (%s)", key, at.strftime("%H:%M:%S"))
    # Обрив — лише коли WAIT протримався два кадри (один хибно прочитаний кадр
    # не тривога); RUN між ними скасовує.
    with _lock:
        if left is not None and seen is not None and seen.run_at is not None:
            _abort_pending[key] = (seen, left, at)
            confirmed = None
        elif status == STATUS_RUN:
            _abort_pending.pop(key, None)
            confirmed = None
        else:
            pending = _abort_pending.get(key)
            confirmed = None
            if pending is not None and status == STATUS_WAIT \
                    and (at - pending[2]).total_seconds() >= ALARM_CONFIRM_SECONDS:
                confirmed = _abort_pending.pop(key)
    if confirmed is not None:
        _note_aborted(db, key, name, confirmed[0], confirmed[1], confirmed[2])
    _note_alarm(db, key, name, alarm, at, state.temp_c)


def left_at_stop(db: Session, key: str, at: datetime) -> Optional[int]:
    """Скільки лишалось до кінця програми, коли піч стала о `at` (за останнім
    рядком RUN у базі); None — звичайний кінець або невідомо. Для Telegram:
    обрив не можна оголошувати як «цикл завершено — можна відкривати»."""
    row = db.scalars(
        select(FurnaceReading)
        .where(FurnaceReading.host == key, FurnaceReading.error.is_(None), FurnaceReading.captured_at <= at,
               FurnaceReading.status == STATUS_RUN)
        .order_by(FurnaceReading.captured_at.desc())
        .limit(1)
    ).first()
    if row is None:
        return None
    seen = _Seen(at=row.captured_at, status=STATUS_RUN, run_remaining=row.remaining_seconds,
                 run_at=row.captured_at)
    return _aborted_left(seen, STATUS_WAIT, at)


def _note_aborted(db: Session, key: str, name: str, seen: _Seen, left: int, at: datetime) -> None:
    started = seen.run_at or seen.at
    exists = db.scalars(
        select(FurnaceOutage.id).where(FurnaceOutage.furnace_key == key, FurnaceOutage.started_at == started)
    ).first()
    if exists is not None:
        return  # той самий момент уже записано (піч мовчала й повернулась у WAIT)
    row = FurnaceOutage(furnace_key=key, furnace_name=name or key, started_at=started, detected_at=at,
                        recovered_at=at, last_temp_c=seen.temp_c, reason=REASON_ABORTED,
                        detail=f"до кінця лишалось {_fmt_left(left)}")
    db.add(row)
    db.commit()
    logger.warning("Піч %s: цикл обірвано о %s — до кінця програми лишалось %s (%s °C)",
                   name or key, at.strftime("%H:%M:%S"), _fmt_left(left),
                   seen.temp_c if seen.temp_c is not None else "?")
    announce(db, row)


def _note_alarm(db: Session, key: str, name: str, alarm: Optional[str], at: datetime,
                temp_c: Optional[int]) -> None:
    open_row = db.scalars(
        select(FurnaceOutage).where(FurnaceOutage.furnace_key == key, FurnaceOutage.recovered_at.is_(None),
                                    FurnaceOutage.reason == REASON_ALARM)
    ).first()
    if alarm is None:
        with _lock:
            _alarm_first.pop(key, None)
        if open_row is not None:
            open_row.recovered_at = at
            db.commit()
            logger.info("Піч %s: червоне вікно на табло закрито (%s)", name or key, at.strftime("%H:%M:%S"))
        return
    with _lock:
        first = _alarm_first.setdefault(key, (alarm, at))
    if (at - first[1]).total_seconds() < ALARM_CONFIRM_SECONDS:
        return
    if open_row is not None:
        # «Предупреждение» переросло в «Ошибка» — нова новина.
        if alarm != open_row.detail and alarm == furnace_ocr.ALARM_ERROR:
            open_row.detail = alarm
            if temp_c is not None:
                open_row.last_temp_c = temp_c
            db.commit()
            logger.warning("Піч %s: на табло тепер «%s»", name or key, alarm)
            announce(db, open_row)
        return
    row = FurnaceOutage(furnace_key=key, furnace_name=name or key, started_at=first[1], detected_at=at,
                        last_temp_c=temp_c, reason=REASON_ALARM, detail=alarm)
    db.add(row)
    db.commit()
    logger.warning("Піч %s: червоне вікно «%s» на табло з %s (%s °C)", name or key, alarm,
                   first[1].strftime("%H:%M:%S"), temp_c if temp_c is not None else "?")
    announce(db, row)


def _note_silent(db: Session, key: str, name: str, now: datetime) -> Optional[FurnaceOutage]:
    with _lock:
        seen = _last.get(key)
        need_db = seen is None and key not in _db_checked
        if need_db:
            _db_checked.add(key)
    if need_db:
        seen = _from_db(db, key, now)
        if seen is not None:
            with _lock:
                _last.setdefault(key, seen)
    if seen is None or seen.status != STATUS_RUN:
        return None
    if (now - seen.at).total_seconds() < OFFLINE_AFTER_SECONDS:
        return None
    exists = db.scalars(
        select(FurnaceOutage.id).where(FurnaceOutage.furnace_key == key, FurnaceOutage.started_at == seen.at)
    ).first()
    if exists is not None:
        return None
    row = FurnaceOutage(furnace_key=key, furnace_name=name or key, started_at=seen.at,
                        detected_at=now, last_temp_c=seen.temp_c)
    db.add(row)
    db.commit()
    logger.warning("Піч %s не відповідає з %s під час спікання (%s °C) — повідомлення в CRM",
                   name or key, seen.at.strftime("%H:%M:%S"), seen.temp_c if seen.temp_c is not None else "?")
    announce(db, row)
    return row


def message_of(row: FurnaceOutage) -> tuple[str, str]:
    """Заголовок і рядок — для Telegram і вікна KuubMill. Вікно вміщує по
    рядку (≈32 знаки заголовка), тому головне — першим і коротко."""
    name = row.furnace_name or row.furnace_key
    temp = f", {row.last_temp_c} °C" if row.last_temp_c is not None else ""
    if row.reason == REASON_ALARM:
        return (f"{name}: «{row.detail}» на табло",
                f"Аварія з {row.started_at:%H:%M}{temp} — подивіться на піч і роботи в ній")
    if row.reason == REASON_ABORTED:
        return (f"{name}: цикл обірвано",
                f"Стала о {row.detected_at:%H:%M}, {row.detail}{temp} — роботи могли не допектись")
    return (f"{name} не відповідає",
            f"З {row.started_at:%H:%M} під час спікання{temp} — батарея живлення або мережа")


def announce(db: Session, row: FurnaceOutage) -> None:
    """Новий запис → Telegram (кому ввімкнено 🔔) і вікно KuubMill поверх
    програм. Збій сповіщення не зупиняє опитування печей."""
    title, body = message_of(row)
    try:
        from app.services import telegram_bot

        if telegram_bot.bot_enabled(db):
            text = f"{telegram_bot.KMILL_PREFIX} · 🚨 <b>{telegram_bot._e(title)}</b>\n{telegram_bot._e(body)}"
            telegram_bot.broadcast(db, event_key=f"furnace-power:{row.id}:{row.detail}", kind="furnace_alarm",
                                   text=text, now=datetime.now(), ttl=timedelta(hours=12))
            db.commit()
    except Exception:  # noqa: BLE001 — запис у CRM уже є
        logger.exception("Піч %s: повідомлення в Telegram не поставилось", row.furnace_name)
        db.rollback()
    try:
        from app.services import desktop_popup as dp

        if dp.supported() and dp.load_settings(db).enabled:
            threading.Thread(target=_popup, args=(title, body), name="kuubmill-furnace-popup",
                             daemon=True).start()
    except Exception:  # noqa: BLE001
        logger.exception("Піч %s: вікно KuubMill не показалось", row.furnace_name)


def _popup(title: str, body: str) -> None:
    try:
        from app.services import desktop_popup as dp

        dp.get_popup_ui().show("furnace", 1, title, body, "/furnaces")
    except Exception:  # noqa: BLE001
        logger.exception("Піч: вікно KuubMill не показалось")


def tick(db: Session, states: Optional[dict[str, Any]] = None, now: Optional[datetime] = None) -> None:
    """Прохід із воркера печей, ПІСЛЯ опитування. Ніколи не кидає: повідомлення
    не має права зупинити опитування печей."""
    if states is None:
        from app.services import furnace as furnace_service

        states = furnace_service.states_snapshot()
    moment = now or datetime.now()
    for key, state in states.items():
        try:
            attempted = state.attempted_at
            if attempted is None or (moment - attempted).total_seconds() > STALE_STATE_SECONDS:
                continue
            if state.error is None and state.captured_at is not None:
                _note_ok(db, key, state, getattr(state.target, "name", "") or key)
            elif state.error is not None:
                _note_silent(db, key, getattr(state.target, "name", "") or key, moment)
        except Exception:  # noqa: BLE001 — не зупиняти опитування печей
            logger.exception("Піч %s: перевірка зв'язку під час спікання не вдалася", key)
            db.rollback()


# ── показ ───────────────────────────────────────────────────────────────────


@dataclass
class Notice:
    id: int
    name: str
    started_at: datetime
    recovered_at: Optional[datetime]
    last_temp_c: Optional[int]
    reason: str = REASON_SILENT
    detail: str = ""

    @property
    def is_open(self) -> bool:
        return self.recovered_at is None

    def minutes(self, now: datetime) -> int:
        end = self.recovered_at or now
        return max(1, round((end - self.started_at).total_seconds() / 60))


def notices(db: Session) -> list[Notice]:
    rows = db.scalars(
        # Те, що ще триває, — першим.
        select(FurnaceOutage).where(FurnaceOutage.acked_at.is_(None))
        .order_by(FurnaceOutage.recovered_at.is_not(None), FurnaceOutage.started_at)
    ).all()
    return [Notice(id=r.id, name=r.furnace_name or r.furnace_key, started_at=r.started_at,
                   recovered_at=r.recovered_at, last_temp_c=r.last_temp_c, reason=r.reason or "",
                   detail=r.detail or "") for r in rows]


def notices_for(db: Session, user: Optional[User]) -> list[Notice]:
    if not feature_access.is_on(user, FEATURE):
        return []
    return notices(db)


def acknowledge(db: Session, user: Optional[User], outage_id: int, now: Optional[datetime] = None) -> bool:
    row = db.get(FurnaceOutage, outage_id)
    if row is None:
        return False
    if row.acked_at is None:
        row.acked_at = now or datetime.now()
        row.acked_by_id = getattr(user, "id", None)
        db.commit()
        logger.info("Повідомлення «піч %s не відповідала» знято: %s", row.furnace_name,
                    getattr(user, "username", "?"))
    return True


# ── звірка на історії (MCP) ─────────────────────────────────────────────────


def replay(db: Session, days: int, now: Optional[datetime] = None) -> dict[str, Any]:
    """Що правило сказало б за минулі дні — з рядків `furnace_readings`.

    Рядок помилки пишеться ОДРАЗУ на першій невдачі (далі раз на 15 хв), а
    успішний — щохвилини, тож обрив під час RUN видно як «RUN → помилка».
    Тривалість — до наступного успішного рядка (з точністю до хвилини)."""
    moment = now or datetime.now()
    since = moment - timedelta(days=days)
    rows = db.scalars(
        select(FurnaceReading).where(FurnaceReading.captured_at >= since)
        .order_by(FurnaceReading.host, FurnaceReading.captured_at)
    ).all()
    found: list[dict[str, Any]] = []
    cuts: list[dict[str, Any]] = []
    ends = 0
    last_run: dict[str, FurnaceReading] = {}
    silent_wait = 0
    last_ok: dict[str, FurnaceReading] = {}
    pending: dict[str, FurnaceReading] = {}
    for row in rows:
        key = row.host
        if row.error is None:
            start = pending.pop(key, None)
            if start is not None:
                ok = last_ok.get(key)
                if ok is not None and ok.status == STATUS_RUN:
                    gap = (row.captured_at - ok.captured_at).total_seconds()
                    if gap >= OFFLINE_AFTER_SECONDS:
                        found.append({"піч": key, "з": ok.captured_at.strftime("%d.%m %H:%M:%S"),
                                      "до": row.captured_at.strftime("%d.%m %H:%M:%S"),
                                      "хв": round(gap / 60), "°C": ok.temp_c, "після": row.status})
                else:
                    silent_wait += 1
            if row.status == STATUS_RUN:
                last_run[key] = row
            elif row.status == STATUS_WAIT and key in last_run:
                run = last_run.pop(key)
                seen = _Seen(at=run.captured_at, status=STATUS_RUN, run_remaining=run.remaining_seconds,
                             run_at=run.captured_at)
                left = _aborted_left(seen, STATUS_WAIT, row.captured_at)
                if left is None:
                    ends += 1
                else:
                    cuts.append({"піч": key, "останній_RUN": run.captured_at.strftime("%d.%m %H:%M:%S"),
                                 "WAIT": row.captured_at.strftime("%d.%m %H:%M:%S"),
                                 "лишалось": _fmt_left(left), "°C": run.temp_c})
            if row.status in _KNOWN:
                last_ok[key] = row
            continue
        if key not in pending:
            pending[key] = row
    for key, start in pending.items():
        ok = last_ok.get(key)
        if ok is not None and ok.status == STATUS_RUN:
            found.append({"піч": key, "з": ok.captured_at.strftime("%d.%m %H:%M:%S"), "до": None,
                          "хв": round((moment - ok.captured_at).total_seconds() / 60), "°C": ok.temp_c,
                          "після": None})
    return {
        "днів": days,
        "повідомлень_було_б": len(found),
        "обривів_поза_спіканням": silent_wait,
        "обриви_під_час_спікання": found,
        "обриви_циклу": cuts,
        "звичайних_кінців_циклу": ends,
        "пояснення": "Повідомлення — коли останній кадр перед мовчанням показував RUN і піч мовчала ≥ 1 хв. "
                     "Обрив у WAIT (ніч, вимкнена піч) повідомлення не дає. Обрив циклу — RUN → WAIT, коли до кінця "
                     "програми лишалось ≥ 10 хв (за останнім рядком RUN); аварію на табло (червоне вікно) "
                     "з бази не видно — лише наживо.",
    }
