"""Сторож матеріалу: замовлене ≠ те, що фрезерується (власник 18.11.26).

MATERIAL_GUARD_BRIEF.md. Червона картка в черзі, коли диск програми (з її
назви: матеріал, лінія, колір) не збігається з тим, що замовлено в роботі з
тим самим Sum3D ID. Другий шар — «лист ↔ вписане оператором»: клієнт написав
одне, оператор при прийнятті вписав інше (окремий перемикач).

**Якомога раніше.** Програми беремо там, де вони з'являються НАЙРАНІШЕ: журнал
Sum3D (`jobs_list.txt`: проєкт → диск, за хвилину після прорахунку, на будь-якому
верстаті — 02.12.26: наряди 42649 і 42662 прорахували A3 на A2, а в Tolik і Sec
теки програм не задано, тож сторож бачив їх лише з екрана, уже під час
фрезерування), кеш слідів `program_tracks` (збирач відкриває нову програму в
теці ще до того, як верстат її забере) і покази верстатів як запас. Вікно —
`RECENT_HOURS`.

**Хибна тривога гірша за мовчання** (звірка 7 днів 18.11.26: 20 розбіжностей,
з них 9 — висота в межах похибки усадки, 1 — збіг Sum3D ID з роботою 5 днів
тому). Тому: висоти тут немає зовсім; роботу шукаємо лише в день програми ±1;
порівнюємо лише те, що розібрано з ОБОХ боків (`disc_check.compare`).

**Погоджено** (`MaterialGuardAck`): для роботи (клієнт передумав по телефону) або
для ВСЬОГО диска (невірно названий диск — власник: Monolith «A4» x05). Лише
читання бази й кешу слідів, крім запису «Погоджено».
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import log_throttle
from app.models import EmailMessage, MaterialGuardAck, Order, User
from app.services import disc_check, feature_access
from app.services.order_dates import order_date

RECENT_HOURS = 24
CACHE_SECONDS = 20.0
# Хвіст журналу Sum3D: доба проєктів — сотні КБ навіть із довгими переліками деталей.
SUM3D_TAIL_BYTES = 1024 * 1024
# Журнали лежать на ПК CAM (на проді — локальний диск, 1 МБ хвоста): раз на 30 с,
# щоб від прорахунку на чужому диску до вікна оператора минало менше хвилини.
SUM3D_TTL_SECONDS = 30.0
# Прохід, що висить довше (SMB без таймауту), лишаємо зомбі й починаємо новий.
SUM3D_DEADLINE_SECONDS = 300.0
SUM3D_WHERE = "Sum3D"
# Вимикач джерела для тестів (conftest): справжній потік і `SessionLocal` у
# тестах інших модулів не потрібні.
SUM3D_SOURCE = True
LAYER_DISC = "disc"
LAYER_LETTER = "letter"
VIEWS = ("", "card")  # "" — банер над чергою (A), "card" — картка-порівняння (B)

_cache_lock = threading.Lock()
# Сирі картки (ДО «Погоджено») і коли їх пораховано. 0.0 — ще ніколи.
_cache: tuple[float, list["Alert"]] = (0.0, [])
# Запит слоту НЕ рахує картки (на проді 2–3 с на кожен опит черги, 09.12.26):
# застарілий кеш перераховує один фоновий потік, а запит віддає останнє
# пораховане. «Погоджено» фільтрується на кожному запиті — діє одразу.
REFRESH_IN_BACKGROUND = True   # conftest вимикає: у тестах — синхронно
REFRESH_DEADLINE_SECONDS = 120.0
_refresh_busy = False
_refresh_since = 0.0
_refresh_gen = 0
_last_timing: dict[str, float] = {}    # останній перерахунок по частинах, мс
_letter_memo: dict[tuple, Optional[tuple[str, str]]] = {}
_letter_memo_at = 0.0
LETTER_MEMO_SECONDS = 600.0            # правила картки листа могли змінитись — раз на 10 хв судимо наново
_sum3d_lock = threading.Lock()
_sum3d_cache: tuple[float, list[Any]] = (-SUM3D_TTL_SECONDS, [])
_sum3d_paths: dict[str, list[Any]] = {}   # останній вдалий хвіст кожного журналу
_sum3d_busy = False
_sum3d_since = 0.0                         # коли почався поточний прохід
_sum3d_gen = 0                             # номер проходу: зомбі не знімає чужий «зайнято»
logger = logging.getLogger(__name__)


@dataclass
class Alert:
    layer: str
    order_id: int
    client: str
    quantity: str
    ordered: str                      # як записано в роботі
    ordered_label: str                # «Emotions A3»
    actual: str                       # диск («16-Z-Nature-A3-x12») або що в листі
    actual_label: str
    reasons: list[str] = field(default_factory=list)
    disc_key: str = ""
    disc_family: str = ""             # матеріал диска («Цирконій»), порожньо — не з назви
    program: str = ""
    where: str = ""                   # верстат або «тека програм»
    seen_at: Optional[datetime] = None

    @property
    def key(self) -> str:
        return f"{self.layer}:{self.order_id}:{self.disc_key}"

    @property
    def disc_ack(self) -> str:
        """Що шле «Погодити весь диск»: матеріал + диск (`Цирконій|25-a1-x9`)."""
        return f"{self.disc_family}|{self.disc_key}" if self.disc_family else self.disc_key

    @property
    def title(self) -> str:
        return "Не той диск" if self.layer == LAYER_DISC else "Не той матеріал у листі"


# ── Що замовлено / що на диску ──────────────────────────────────────────────


def _label(text: Optional[str]) -> str:
    from app.services.disc_suggest import want_of

    want = want_of(text)
    label = want.label()
    return label or (text or "").strip()


def _line(text: Optional[str]) -> Optional[str]:
    from app.services.disc_suggest import want_of

    return want_of(text).line


def disc_reasons(disc: disc_check.ProgramDisc, order: Order) -> list[str]:
    """Розбіжності матеріалу, лінії й кольору (без висоти — див. модуль)."""
    from app.services.disc_suggest import LINES, lines_conflict

    verdict = disc_check.compare(disc, order)
    reasons = [r for r in verdict.issues if not r.startswith("висота")]
    wanted, got = _line(order.material_color), _line(disc.head)
    if wanted and got and lines_conflict(wanted, got):
        reasons.insert(0, f"лінія: замовлено {LINES[wanted][0]}, диск {LINES[got][0]}")
    return reasons


_CODE_PREFIX = re.compile(r"^[a-z]+\d+_(?=\d)")


def split_ack_key(stored: Optional[str]) -> tuple[str, str]:
    """Збережений ключ «весь диск» → (матеріал, диск). Новий формат —
    `Цирконій|25-a1-x9`; старий (до 11.12.26) — сира назва: матеріал беремо з
    коду (`pmma25_25-a1-x9` → ПММА), а без коду (`25-a1-x9`) він невідомий."""
    text = (stored or "").strip()
    if "|" in text:
        family, _, rest = text.partition("|")
        return family, canon_disc_key(rest)
    disc = disc_check.program_disc(f"0_{text}_2000-01-01_00-00-00.iso") if text else None
    return (disc.family or "") if disc else "", canon_disc_key(text)


def same_disc(fam_a: str, fam_b: str) -> bool:
    """Той самий фізичний диск за матеріалом: збіг або в обох невідомо.
    Невідомий з одного боку — НЕ той самий: заглушити чужий матеріал гірше,
    ніж показати зайву картку (рев'ю 11.12.26: ПММА x9 і цирконій x9)."""
    return fam_a == fam_b


def canon_disc_key(key: Optional[str]) -> str:
    """Один ключ на фізичний диск, звідки б не прийшла назва (10.12.26).

    Журнал Sum3D дає ім'я файлу диска (`zr20_20-monolith-a1-x20`,
    `pmma18_18-a2-x287`), а верстат — програму з позначкою, яка зливається з
    кодом матеріалу (`9ZR20_20-MONOLITH-A1-X20`, `21----pmma18_18-…`), тож
    `disc_check` бачив два різні диски: на одну роботу дві картки, і «Погодити
    весь диск» на одній не діяв на другу. Код матеріалу з висотою перед `_`
    відкидаємо — лишається `20-monolith-a1-x20`."""
    text = (key or "").strip().lower()
    text = re.sub(r"^\d+_", "", text)                        # позначка `0_`, `1_`
    text = re.sub(r"^[a-z]\d+_(?=[a-z]+\d+_\d)", "", text)   # склад `d98_` перед кодом
    text = re.sub(r"^[\d+-]+(?=[a-z]+\d+_\d)", "", text)      # позначка `9`, `21----`, `++++` перед кодом
    return _CODE_PREFIX.sub("", text)                         # код матеріалу з висотою `zr20_`


def orders_on_day(db: Session, disc: disc_check.ProgramDisc) -> list[Order]:
    """Роботи з тим самим Sum3D ID у день програми ±1. Sum3D ID — лише час
    доби (CLAUDE.md §14): ширше вікно ловило б чужу роботу (8241, 18.11.26)."""
    if disc.made_on is None:
        return []
    low, high = disc.made_on - timedelta(days=1), disc.made_on + timedelta(days=1)
    return [o for o in disc_check.orders_for(db, disc) if low <= order_date(o) <= high]


# ── Звідки програми ─────────────────────────────────────────────────────────


def _machine_names(db: Session) -> dict[str, str]:
    from app.models import Machine

    names: dict[str, str] = {}
    for host, port, name in db.execute(select(Machine.host, Machine.port, Machine.name)).all():
        names[f"{host}-{port}"] = name
        names.setdefault(host, name)
    return names


def _warn_sum3d(key: str, text: str, *args: Any) -> None:
    """WARNING через глушник: у проді рівень INFO, мовчати назовсім не можна."""
    skipped = log_throttle.due(f"material-guard:{key}")
    if skipped is not None:
        logger.warning("Сторож матеріалу: " + text + "%s — картки лише з тек і верстатів",
                       *args, f" (ще {skipped} разів відтоді)" if skipped else "")


def _load_sum3d(gen: int = 0) -> None:
    """Перечитати журнали Sum3D — ЛИШЕ у фоновому потоці. Журнали лежать на
    шарах CAM, і недоступна шара висить на таймауті SMB: у запиті слоту це
    тримало б потік і з'єднання з базою кожного оператора (QueuePool).

    Кожен журнал окремо: той, що не прочитався (шара відпала, `files()` його
    не бачить), лишає свій попередній хвіст — картки не блимають; його завдання
    самі вийдуть із вікна `RECENT_HOURS`."""
    global _sum3d_cache, _sum3d_busy
    jobs: Optional[list[Any]] = None
    try:
        from app.db import SessionLocal
        from app.services import disc_history

        with SessionLocal() as db:
            paths = disc_history.files(db)
        with _sum3d_lock:
            previous = dict(_sum3d_paths)
        fresh: dict[str, list[Any]] = {}
        for path in dict.fromkeys([*paths, *previous]):
            try:
                fresh[path] = disc_history.read_tail(path, SUM3D_TAIL_BYTES)
            except OSError as exc:
                if path in previous:
                    fresh[path] = previous[path]
                _warn_sum3d(f"sum3d:{path}", "журнал Sum3D у %s не прочитано (%s)", os.path.dirname(path), exc)
        jobs = sorted((job for part in fresh.values() for job in part), key=lambda j: j.at)
        with _sum3d_lock:
            _sum3d_paths.clear()
            _sum3d_paths.update(fresh)
    except Exception as exc:  # noqa: BLE001 — без журналу сторож працює на теках і верстатах
        _warn_sum3d("sum3d", "журнали Sum3D не прочитано (%s)", exc)
    finally:
        with _sum3d_lock:
            _sum3d_cache = (time.monotonic(), _sum3d_cache[1] if jobs is None else jobs)
            if gen == _sum3d_gen:
                _sum3d_busy = False


def _sum3d_jobs(block: bool = False) -> list[Any]:
    """Останній знімок журналів Sum3D, без очікування. Застарів (старший за
    `SUM3D_TTL_SECONDS`) — один фоновий потік перечитує, а запит бере те, що
    є: перше звернення після старту бачить порожньо, наступне (за 20 с) — журнал.
    Прохід висить довше `SUM3D_DEADLINE_SECONDS` — лишаємо його зомбі й
    починаємо новий (як `MAIL_SYNC_DEADLINE_SECONDS`)."""
    global _sum3d_busy, _sum3d_since, _sum3d_gen
    if not SUM3D_SOURCE:
        return []
    now = time.monotonic()
    gen = 0
    with _sum3d_lock:
        stamp, jobs = _sum3d_cache
        hung = _sum3d_busy and now - _sum3d_since >= SUM3D_DEADLINE_SECONDS
        start = (now - stamp >= SUM3D_TTL_SECONDS and not _sum3d_busy) or hung
        if start:
            _sum3d_busy, _sum3d_since = True, now
            _sum3d_gen += 1
            gen = _sum3d_gen
    if hung:
        _warn_sum3d("sum3d-hung", "прохід журналу Sum3D висить понад %d с, починаю новий",
                    int(SUM3D_DEADLINE_SECONDS))
    if start and block:
        # Фоновий воркер сторожа: читаємо тут же, щоб прохід бачив прорахунок,
        # зроблений щойно, а не знімок до нього (рев'ю 11.12.26).
        _load_sum3d(gen)
        with _sum3d_lock:
            return list(_sum3d_cache[1])
    if start:
        try:
            threading.Thread(target=_load_sum3d, args=(gen,), name="kuubmill-guard-sum3d", daemon=True).start()
        except RuntimeError as exc:  # не дали потоку — спробуємо на наступному запиті
            with _sum3d_lock:
                if gen == _sum3d_gen:
                    _sum3d_busy = False
            _warn_sum3d("sum3d-thread", "потік журналу Sum3D не запустився (%s)", exc)
    return list(jobs)


def sum3d_programs(jobs: list[Any], since: datetime) -> dict[str, tuple[str, datetime]]:
    """Проєкти Sum3D → назви програм `0_<диск>_<дата>_<час>.iso`.

    Префікс `0_` — як позначка верстата в `.iso` (`6_14-800-X35_…`): тоді
    `disc_check.program_disc` бере ключ диска з ТОГО САМОГО місця, і диск із `_`
    у назві (`pmma25_25-a1-x9`) дає той самий ключ, що й програма на верстаті —
    одна картка, «Погодити весь диск» діє на обидва джерела. Перерахунок на
    інший диск скасовує перший вибір (`disc_history.choices`); прорахунок без
    жодної деталі (обірваний) програмою не є."""
    from app.services import disc_history

    out: dict[str, tuple[str, datetime]] = {}
    for job in disc_history.choices(j for j in jobs if j.at >= since):
        if job.project and job.blank and job.items > 0:
            out[f"0_{job.blank}_{job.project}.iso"] = (SUM3D_WHERE, job.at)
    return out


def recent_programs(db: Session, now: datetime, *, tracks_dir: Optional[Path] = None,
                    sum3d_jobs: Optional[list[Any]] = None,
                    hours: float = RECENT_HOURS) -> dict[str, tuple[str, datetime]]:
    """Назва програми → (де, коли вперше бачили) за `RECENT_HOURS`.

    Журнал Sum3D — найраніше (хвилина після прорахунку); кеш слідів — програма в
    теці ще до верстата; покази верстатів — запас (програма, якої збирач не
    бачив). Програма Sum3D і та сама програма з верстата звуться по-різному
    (`14-800-x35_…` проти `6_14-800-X35_…`), але ключ диска в них один, і
    `all_alerts` лишає одну картку на роботу й диск. `hours` ширше за добу —
    лише для звірки заднім числом (`material_guard_audit`)."""
    since = now - timedelta(hours=hours)
    jobs = _sum3d_jobs() if sum3d_jobs is None else sum3d_jobs
    out: dict[str, tuple[str, datetime]] = dict(sum3d_programs(jobs, since))
    folder_names: dict[str, str] = {}
    try:
        from app.services import program_tracks

        tracks_dir = tracks_dir or program_tracks.cache_dir()
        folder_names = {f.path.rstrip("\\/").lower(): f.machine for f in program_tracks.known_folders(db)}
    except Exception:  # noqa: BLE001 — без тек сторож працює на показах верстатів
        import logging

        logging.getLogger(__name__).debug("Сторож матеріалу: теки програм недоступні", exc_info=True)
    if tracks_dir is not None and tracks_dir.is_dir():
        cutoff = since.timestamp()
        for path in tracks_dir.glob("*.json"):
            try:
                stat = path.stat()
                if stat.st_mtime < cutoff:
                    continue
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            name = str(raw.get("name") or "").rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
            if not name:
                continue
            source = str(raw.get("source") or "").rstrip("\\/").lower()
            where = folder_names.get(source) or "тека програм"
            out.setdefault(name, (where, datetime.fromtimestamp(stat.st_mtime)))
    names = _machine_names(db)
    for host, iso, first in disc_check.programs_seen(db, since):
        if iso not in out:
            out[iso] = (names.get(host, host), first)
        elif names.get(host) and out[iso][0] == "тека програм":
            out[iso] = (names[host], out[iso][1])
    return out


# ── Шари ────────────────────────────────────────────────────────────────────


def disc_alerts(db: Session, now: datetime, **kw: Any) -> list[Alert]:
    alerts: list[Alert] = []
    for program, (where, seen) in recent_programs(db, now, **kw).items():
        disc = disc_check.program_disc(program)
        if disc is None:
            continue
        for order in orders_on_day(db, disc):
            reasons = disc_reasons(disc, order)
            if not reasons:
                continue
            alerts.append(Alert(
                layer=LAYER_DISC, order_id=order.id, client=order.client_name or order.work_order_no or "",
                quantity=(order.quantity or "").strip(), ordered=order.material_color or "",
                ordered_label=_label(order.material_color), actual=disc.head,
                actual_label=_label(disc.head), reasons=reasons, disc_key=canon_disc_key(disc.head),
                disc_family=disc.family or "",
                program=program, where=where, seen_at=seen,
            ))
    return alerts


_MISS: Any = object()


def letter_alerts(db: Session, now: datetime, *, hours: float = RECENT_HOURS) -> list[Alert]:
    """Лист ↔ вписане оператором: свіжі поштові роботи, де нинішнє правило
    картки впевнено бачить у листі ІНШИЙ матеріал чи колір (`mail_learn`)."""
    from app.services import mail_learn

    since = now - timedelta(hours=hours)
    orders = db.scalars(
        select(Order).where(Order.source_email_id.is_not(None), Order.created_at >= since,
                            Order.archived_at.is_(None))
    ).all()
    global _letter_memo_at
    if time.monotonic() - _letter_memo_at >= LETTER_MEMO_SECONDS:
        _letter_memo.clear()
        _letter_memo_at = time.monotonic()
    alerts: list[Alert] = []
    memo: dict[tuple, Optional[tuple[str, str]]] = {}
    for order in orders:
        if not (order.material_color or "").strip():
            continue
        email = db.get(EmailMessage, order.source_email_id)
        if email is None:
            continue
        # Вердикт листа змінюється лише разом із вписаним чи з листом: без
        # пам'яті кожен прохід (раз на 20 с) заново судив усі листи доби.
        key = (order.id, order.material_color, order.client_name, email.id, email.subject,
               email.material_color_guess, hash(email.body_text or ""), email.attachments_status)
        found = _letter_memo.get(key, _MISS)
        if found is _MISS:
            row = mail_learn._judge(db, email, order, None)
            ok = row["висновок"] in (mail_learn.OTHER_MATERIAL, mail_learn.OTHER_SHADE) and row["система"]
            found = (row["висновок"], row["система"]) if ok else None
        memo[key] = found
        if found is None:
            continue
        verdict, system = found
        reason = ("матеріал" if verdict == mail_learn.OTHER_MATERIAL else "колір")
        alerts.append(Alert(
            layer=LAYER_LETTER, order_id=order.id, client=order.client_name or "",
            quantity=(order.quantity or "").strip(), ordered=order.material_color or "",
            ordered_label=_label(order.material_color), actual=system,
            actual_label=_label(system),
            reasons=[f"{reason}: у листі {system}, вписано {order.material_color}"],
            seen_at=order.created_at,
        ))
    if hours == RECENT_HOURS:  # звірка заднім числом пам'ять робочого вікна не підміняє
        _letter_memo.clear()
        _letter_memo.update(memo)
    return alerts


def _acked(db: Session) -> tuple[set[tuple[str, int]], set[tuple[str, str]]]:
    orders: set[tuple[str, int]] = set()
    discs: set[tuple[str, str]] = set()
    for ack in db.scalars(select(MaterialGuardAck)).all():
        if ack.order_id is not None:
            orders.add((ack.layer, ack.order_id))
        elif ack.disc_key:
            family, rest = split_ack_key(ack.disc_key)
            discs.add((ack.layer, f"{family}|{rest}"))
    return orders, discs


def _filter(db: Session, found: list[Alert]) -> list[Alert]:
    """Прибрати «Погоджено» і повтори; найновіші першими."""
    by_order, by_disc = _acked(db)
    # Повтор — та сама робота й той самий диск з іншого джерела (журнал і
    # верстат). Матеріал невідомий з одного боку (`++++pmma18_…` на верстаті)
    # — теж повтор: це лише дублікат картки, а не заглушення.
    kept: dict[tuple[str, int, str], list[str]] = {}
    out: list[Alert] = []
    for alert in sorted(found, key=lambda a: a.seen_at or datetime.min, reverse=True):
        if (alert.layer, alert.order_id) in by_order:
            continue
        if alert.disc_key and (alert.layer, f"{alert.disc_family}|{alert.disc_key}") in by_disc:
            continue
        families = kept.setdefault((alert.layer, alert.order_id, alert.disc_key), [])
        if any(f == alert.disc_family or not f or not alert.disc_family for f in families):
            continue
        families.append(alert.disc_family)
        out.append(alert)
    return out


def _layer(layer: str, run: Any) -> list[Alert]:
    """Один шар; збій (дивний лист, нерозібрана назва) не валить другий і не
    стирає картки: лишаються попередні картки цього шару, WARNING через глушник
    (рев'ю 11.12.26: інакше старі картки висіли б вічно, а нових не було б)."""
    try:
        return run()
    except Exception as exc:  # noqa: BLE001 — попередні картки шару лишаються
        skipped = log_throttle.due(f"material-guard:layer-{layer}")
        if skipped is not None:
            logger.warning("Сторож матеріалу: шар %s не порахувався (%r)%s — лишаю попередні картки",
                           layer, exc, f" (ще {skipped} разів відтоді)" if skipped else "")
        with _cache_lock:
            return [a for a in _cache[1] if a.layer == layer]


def compute(db: Session, now: Optional[datetime] = None, *,
            sum3d_jobs: Optional[list[Any]] = None) -> list[Alert]:
    """Сирі картки обох шарів (без «Погоджено») + час частин у `_last_timing`."""
    now = now or datetime.now()
    t0 = time.perf_counter()
    discs = _layer(LAYER_DISC, lambda: disc_alerts(db, now, sum3d_jobs=sum3d_jobs))
    t1 = time.perf_counter()
    letters = _layer(LAYER_LETTER, lambda: letter_alerts(db, now))
    t2 = time.perf_counter()
    _last_timing.clear()
    _last_timing.update({"диск_мс": round((t1 - t0) * 1000), "листи_мс": round((t2 - t1) * 1000),
                         "усього_мс": round((t2 - t0) * 1000)})
    return discs + letters


def _announce(found: list[Alert]) -> None:
    """Нова картка — рядок INFO у лозі: що сторож показав, видно й заднім числом
    (самі картки ніде не зберігаються, лише «Погоджено»). Без імені клієнта."""
    for alert in found:
        logger.info("Сторож матеріалу: картка «%s» — робота %s, замовлено «%s», %s «%s» (%s; %s; %s)",
                    alert.title, alert.order_id, alert.ordered,
                    "диск" if alert.layer == LAYER_DISC else "у листі", alert.actual,
                    "; ".join(alert.reasons), alert.where or "лист", alert.program or "—")


def _store(found: list[Alert], gen: Optional[int] = None) -> None:
    """Покласти перераховане. Прохід-зомбі (висів довше дедлайну, замість нього
    вже пішов новий) свій старіший результат не кладе."""
    global _cache
    with _cache_lock:
        if gen is not None and gen != _refresh_gen:
            return
        _cache = (time.monotonic(), found)


def _refresh_worker(gen: int) -> None:
    global _refresh_busy
    try:
        from app.db import SessionLocal

        with SessionLocal() as db:
            _store(compute(db), gen)
        if _last_timing.get("усього_мс", 0) > 5000:
            skipped = log_throttle.due("material-guard:slow")
            if skipped is not None:
                logger.warning("Сторож матеріалу: перерахунок %s", _last_timing)
    except Exception as exc:  # noqa: BLE001 — лишається попередній результат
        skipped = log_throttle.due("material-guard:refresh")
        if skipped is not None:
            logger.warning("Сторож матеріалу: перерахунок не вдався (%s) — показую попередні картки", exc)
    finally:
        with _cache_lock:
            if gen == _refresh_gen:
                _refresh_busy = False


def _kick_refresh(db: Session, now: Optional[datetime]) -> None:
    """Застарілий кеш: один фоновий потік (у тестах — одразу тут)."""
    global _refresh_busy, _refresh_since, _refresh_gen
    if not REFRESH_IN_BACKGROUND:
        _store(compute(db, now))
        return
    mono = time.monotonic()
    with _cache_lock:
        hung = _refresh_busy and mono - _refresh_since >= REFRESH_DEADLINE_SECONDS
        if _refresh_busy and not hung:
            return
        _refresh_busy, _refresh_since = True, mono
        _refresh_gen += 1
        gen = _refresh_gen
    try:
        threading.Thread(target=_refresh_worker, args=(gen,), name="kuubmill-guard-refresh",
                         daemon=True).start()
    except RuntimeError:
        with _cache_lock:
            if gen == _refresh_gen:
                _refresh_busy = False


def all_alerts(db: Session, now: Optional[datetime] = None, *, use_cache: bool = True) -> list[Alert]:
    """Усі непогоджені картки обох шарів, найновіші першими.

    Запит не чекає перерахунку: кеш старший за `CACHE_SECONDS` перераховується
    у фоні, а запит бере останнє пораховане. Синхронно — лише найперший раз
    після старту (порожній кеш означав би «помилок немає», а це неправда)."""
    if not use_cache:
        return _filter(db, compute(db, now))
    with _cache_lock:
        stamp, found = _cache
    if stamp == 0.0:
        _store(compute(db, now))
        with _cache_lock:
            found = _cache[1]
    elif time.monotonic() - stamp >= CACHE_SECONDS:
        _kick_refresh(db, now)
        with _cache_lock:
            found = _cache[1]
    return _filter(db, list(found))


POPUP_SHOWN_MAX = 2000


def watch_pass(db: Session, shown: set[str], now: Optional[datetime] = None) -> tuple[list[Alert], list[Alert]]:
    """Фоновий прохід (воркер `kuubmill-material-guard`, раз на 15 с): перерахувати
    картки — кеш черги тоді завжди свіжий — і віддати НОВІ для спливаючого вікна
    KuubMill поверх усіх програм (власник 10.12.26: «одразу миттєво повідомляє
    оператора»; картка в черзі не видна, поки оператор у Sum3D, а прихована
    вкладка браузера черги не опитує). Лише шари, увімкнені хоч одному активному
    оператору. Повертає (нові, усі видимі)."""
    found = compute(db, now, sum3d_jobs=_sum3d_jobs(block=True))
    _store(found)
    alerts = _filter(db, found)
    people = db.scalars(select(User).where(User.is_active.is_(True))).all()
    layers = set()
    if any(disc_layer_on(u) for u in people):
        layers.add(LAYER_DISC)
    if any(letter_layer_on(u) for u in people):
        layers.add(LAYER_LETTER)
    visible = [a for a in alerts if a.layer in layers]
    fresh = [a for a in visible if a.key not in shown]
    if len(shown) > POPUP_SHOWN_MAX:
        shown.intersection_update(a.key for a in alerts)
    shown.update(a.key for a in fresh)
    _announce(fresh)
    return fresh, visible


def popup_text(fresh: list[Alert], total: int) -> tuple[str, str]:
    """Заголовок і рядок спливаючого вікна (без імені клієнта — лише робота)."""
    # Вікно вміщує по рядку на заголовок і опис (решта — «…»), тому головне
    # першим: що на диску й що замовлено; кількість — у значку іконки.
    first = fresh[0]
    who = first.client or f"робота {first.order_id}"
    title = f"{first.title}: {who}"
    if first.layer == LAYER_DISC:
        body = f"{first.actual_label} замість {first.ordered_label}"
    else:
        body = f"У листі {first.actual_label}, вписано {first.ordered_label}"
    if len(fresh) > 1:
        body += f" · і ще {len(fresh) - 1}"
    return title, body


def invalidate() -> None:
    """Забути все (тести, зміна правил). Наступний запит рахує синхронно."""
    global _cache
    with _cache_lock:
        _cache = (0.0, [])
    _letter_memo.clear()


def mark_stale() -> None:
    """Перерахувати при наступному запиті, у фоні; показане лишається."""
    global _cache
    with _cache_lock:
        if _cache[0]:
            _cache = (1e-9, _cache[1])


# Доступ, яким керує адмін (власник 20.11.26) — спільне правило
# `feature_access` (так само живе повідомлення «піч без зв'язку»).
FEATURE = feature_access.BY_KEY["material_guard"]
ACCESS_CHOICE = feature_access.CHOICE
ACCESS_DENY = feature_access.DENY
ACCESS_FORCE = feature_access.FORCE


def access_of(user: Optional[User]) -> str:
    return feature_access.access_of(user, FEATURE)


def disc_layer_on(user: Optional[User]) -> bool:
    """Основна перевірка (диск програми ↔ замовлене) для цього оператора."""
    return feature_access.is_on(user, FEATURE)


def letter_layer_on(user: Optional[User]) -> bool:
    """«Лист ↔ вписане»: заборона адміна її теж вимикає; «завжди» — ні, вона
    лишається окремим вибором оператора."""
    if user is None or access_of(user) == ACCESS_DENY:
        return False
    return bool(user.material_guard_letter)


def alerts_for(db: Session, user: Optional[User]) -> list[Alert]:
    """Картки, які бачить цей оператор (його перемикачі й доступ від адміна)."""
    layers = {LAYER_DISC} if disc_layer_on(user) else set()
    if letter_layer_on(user):
        layers.add(LAYER_LETTER)
    if not layers:
        return []
    return [a for a in all_alerts(db) if a.layer in layers]


def acknowledge(db: Session, user: Optional[User], *, layer: str, order_id: Optional[int],
                disc_key: Optional[str], whole_disc: bool) -> None:
    """«Погоджено»: робота або весь диск. Слід — у журналі дій роботи."""
    from app.services.undo import log_action

    if layer not in (LAYER_DISC, LAYER_LETTER):
        raise ValueError("layer")
    family, rest = split_ack_key(disc_key)
    key = (f"{family}|{rest}" if family else rest)[:160] or None
    if whole_disc and not key:
        raise ValueError("disc_key")
    db.add(MaterialGuardAck(order_id=None if whole_disc else order_id, disc_key=key, layer=layer,
                            operator_id=getattr(user, "id", None), created_at=datetime.now()))
    order = db.get(Order, order_id) if order_id else None
    if order is not None:
        what = f"увесь диск {key}" if whole_disc else "цю роботу"
        log_action(db, order=order, operator=user, action_type="material_guard_ack",
                   note=f"Сторож матеріалу: погоджено {what}")
    db.commit()
    mark_stale()  # «Погоджено» й так відфільтровано на запиті — без 2 с очікування


__all__ = ["Alert", "watch_pass", "popup_text", "all_alerts", "alerts_for", "acknowledge", "invalidate", "mark_stale", "compute", "disc_reasons",
           "orders_on_day", "recent_programs", "VIEWS", "LAYER_DISC", "LAYER_LETTER"]
