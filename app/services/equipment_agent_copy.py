"""Автокопія тек програми верстата агентом — «Обладнання», Ф4.

Рішення власника 01.12.26: копії верстатів зараз не робляться, тому агент
робить їх сам. Межі (бриф §11, повідомлення власника):

* агент ЛИШЕ ЧИТАЄ (`agent/backup.go`): тека програми верстата → zip у
  відповідь, на диск верстата нічого не пишеться;
* які теки копіювати: типові KuubMill підставляє сам (рішення власника
  02.12.26, `equipment_agent_defaults`) — за системою верстата й лише ті, що
  є на диску, раз на 14 днів, без сертифікатів, автокопія ввімкнена; адмін
  може змінити теки чи вимкнути — рядок, що вже є, автомат не чіпає;
* не під час фрезерування: копія йде лише коли табло каже «стоїть» або
  «завершено»; невідомий стан — теж «пізніше»;
* отримане лягає в архів Ф3: основне сховище (`.kmill-part` → звірка →
  перейменування), дзеркало доганяє воркер файлів.

Архів перевіряється до збереження: маніфест агента мусить сказати
`complete: true`, і sha256 кожного файлу в архіві мусить збігтися з тим, що
агент порахував при читанні. Незмінна тека нової версії не плодить
(`last_digest`). Сертифікати (.pfx/.der) — окремим архівом у «Ліцензії й
ключі»: їх бачить лише рівень «Ліцензії».
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import zipfile
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, BinaryIO, Callable, Iterable, Optional, cast

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Equipment, EquipmentAgentCopy, FileReplica, Machine
from app.services import equipment as eqs
from app.services import equipment_agent_defaults as eqd
from app.services import equipment_files as eqf

logger = logging.getLogger(__name__)

CERT_EXT = (".pfx", ".der")
COPY_STATES = frozenset({"idle", "done"})   # «стоїть» і «завершено» — не фрезерує
MAX_FOLDERS = 20
INTERVALS = (1, 7, 14, 30)
DEFAULT_INTERVAL = eqd.DEFAULT_INTERVAL_DAYS   # 14 — рішення власника 02.12.26
RETRY_AFTER = timedelta(minutes=30)
LIST_TIMEOUT = 90
CONNECT_TIMEOUT = 10
READ_TIMEOUT = 180
MAX_ARCHIVE_BYTES = 4 * 1024 ** 3
MANIFEST = "kmill-backup.json"
INCOMING_DIR = ".agent-incoming"
SOURCE = "agent"
LAST_STATES = {"ok": "збережено", "same": "без змін", "wait": "відкладено", "error": "не вдалося"}

_WIN_ABS = re.compile(r"^[A-Za-z]:\\")
_NON_ASCII = re.compile(r"[^\x00-\x7F]")

_running: set[int] = set()
_running_lock = threading.Lock()


class CopyError(Exception):
    """Копія не зроблена; текст — для людини."""


@dataclass
class Result:
    state: str    # ok / same / wait / error
    note: str


# ── Налаштування ────────────────────────────────────────────────────────────


def config_of(db: Session, eq_id: int) -> Optional[EquipmentAgentCopy]:
    return db.scalar(select(EquipmentAgentCopy).where(EquipmentAgentCopy.equipment_id == eq_id))


def folders_of(cfg: Optional[EquipmentAgentCopy]) -> list[str]:
    if cfg is None:
        return []
    return [line for line in (cfg.folders or "").splitlines() if line.strip()]


def parse_folders(raw: str) -> list[str]:
    """Рядок на теку; лише абсолютні шляхи локального диска ПК верстата.
    Остаточну межу (лише теки програми верстата) тримає агент."""
    out: list[str] = []
    seen: set[str] = set()
    for line in (raw or "").splitlines():
        path = line.strip().strip('"').rstrip("\\")
        if not path:
            continue
        if len(path) == 2 and path[1] == ":":
            raise CopyError(f"«{path}» — це цілий диск. Вкажіть теку програми верстата.")
        if not _WIN_ABS.match(path + "\\"):
            raise CopyError(f"«{path}» — не повний шлях на диску ПК верстата (має бути на кшталт C:\\ProgramData\\…).")
        key = path.lower()
        if key not in seen:
            seen.add(key)
            out.append(path)
    if len(out) > MAX_FOLDERS:
        raise CopyError(f"Забагато тек: не більше {MAX_FOLDERS}.")
    return out


def machine_of(db: Session, eq: Equipment) -> Optional[Machine]:
    return db.get(Machine, eq.machine_id) if eq.machine_id else None


def target_for(db: Session, eq: Equipment) -> Any:
    from app.services import machines

    machine = machine_of(db, eq)
    if machine is None:
        raise CopyError("Це обладнання не прив'язане до верстата KuubMill — агента немає.")
    target = machines.target_of(machine)
    if not getattr(target, "is_agent", False) or not target.agent_token:
        raise CopyError("У верстата немає агента (адреса й токен) — копіювати нічим.")
    return target


def save_config(db: Session, eq: Equipment, *, enabled: bool, folders_raw: str, with_certs: bool,
                interval_days: int, user: Any, now: Optional[datetime] = None) -> EquipmentAgentCopy:
    now = now or datetime.now()
    folders = parse_folders(folders_raw)
    if interval_days not in INTERVALS:
        raise CopyError("Невідома частота копії.")
    if enabled:
        if not folders:
            raise CopyError("Щоб увімкнути автокопію, впишіть хоч одну теку.")
        target_for(db, eq)
    cfg = config_of(db, eq.id)
    if cfg is None:
        cfg = EquipmentAgentCopy(equipment_id=eq.id)
        db.add(cfg)
    if "\n".join(folders) != "\n".join(folders_of(cfg)):
        # Інший склад — інша копія: порівнювати з попередньою не можна.
        cfg.last_digest = ""
        cfg.last_cert_digest = ""
        # Теки вписано руками — фільтр типового профілю до них не пасує
        # (тека журналів зі «.zip» мовчки втратила б архіви).
        cfg.system = ""
        cfg.skip_ext = ""
    cfg.enabled = enabled
    cfg.folders = "\n".join(folders)
    cfg.with_certs = with_certs
    cfg.interval_days = interval_days
    cfg.updated_at = now
    cfg.updated_by_id = getattr(user, "id", None)
    db.flush()
    return cfg


# ── Стан верстата ───────────────────────────────────────────────────────────


def machine_state(db: Session, machine_id: int) -> Optional[str]:
    """Ключ стану з табло (`state_key`): той самий збирач, що телевізор."""
    from app.services import machines

    for card in machines.snapshot(db):
        if card.target.machine_id == machine_id:
            return str(card.state_key)
    return None


STATE_WORDS = {
    "run": "фрезерує", "check": "перевіряє програму", "busy": "відкрита програма",
    "fault": "помилка на екрані", "off": "немає зв'язку", "wait": "чекаємо кадр",
    "unreadable": "екран не читається",
}


def can_copy_now(state: Optional[str]) -> tuple[bool, str]:
    if state in COPY_STATES:
        return True, ""
    if state is None:
        return False, "стан верстата невідомий"
    return False, STATE_WORDS.get(state, state)


# ── Розмова з агентом ───────────────────────────────────────────────────────


def _params(folders: Iterable[str], *, only: str = "", skip: str = "", listing: bool = False) -> list[tuple[str, str]]:
    params = [("path", f) for f in folders]
    if only:
        params.append(("only", only))
    if skip:
        params.append(("skip", skip))
    if listing:
        params.append(("list", "1"))
    return params


def _agent_error(resp: Any) -> CopyError:
    code = resp.status_code
    raw = (resp.text or "").strip()
    text = _NON_ASCII.sub("•", raw)[:160]
    if code == 404:
        return CopyError("Агент старий: копіювання в ньому немає — потрібна нова версія агента.")
    if code == 403:
        # Шлях у відмові — той, що вписав адмін (не з верстата), тож не маскуємо:
        # інакше кирилиця тексту агента ставала «••••».
        _, sep, path = raw.partition(": ")
        if sep:
            return CopyError(f"Агент відмовив: «{path[:200]}» — поза теками програми верстата. "
                             "Агент копіює лише теки програми (imes-icore, RemiCORE…).")
        return CopyError("Агент відмовив: чужий токен.")
    if code == 413:
        return CopyError("Забагато файлів чи обсягу для однієї копії — звузьте перелік тек.")
    if code == 429:
        return CopyError("Агент уже обходить теки (розвідка чи інша копія) — спробує пізніше.")
    if code == 503:
        return CopyError("Спостереження на верстаті призупинено (значок у треї агента).")
    return CopyError(f"Агент відповів {code}: {text}")


def _get(target: Any, params: list[tuple[str, str]], *, stream: bool, timeout: Any) -> Any:
    import requests

    try:
        resp = requests.get(f"http://{target.host}:{target.port}/backup", params=params,
                            headers={"X-Agent-Token": target.agent_token}, stream=stream, timeout=timeout)
    except requests.RequestException as exc:
        raise CopyError(f"Агент не відповів ({exc.__class__.__name__}).") from None
    if resp.status_code != 200:
        error = _agent_error(resp)
        resp.close()
        raise error
    return resp


def _skip(cfg: Optional[EquipmentAgentCopy], *, certs: bool) -> str:
    """Що агент має пропустити в основному архіві: фільтр профілю + сертифікати,
    коли вони йдуть окремим архівом."""
    parts = [p for p in ((cfg.skip_ext if cfg else "") or "").split(",") if p.strip()]
    if certs:
        parts += list(CERT_EXT)
    return ",".join(dict.fromkeys(p.strip().lower() for p in parts))


def preview(target: Any, folders: list[str], *, with_certs: bool, skip_ext: str = "") -> dict[str, Any]:
    """Що ввійшло б у копію — без читання вмісту (агент `list=1`)."""
    resp = _get(target, _params(folders, skip=skip_ext, listing=True), stream=False, timeout=LIST_TIMEOUT)
    try:
        data = resp.json()
    except ValueError:
        raise CopyError("Агент відповів не JSON.") from None
    files = data.get("files") or []
    certs = [f for f in files if str(f.get("path", "")).lower().endswith(CERT_EXT)]
    by_ext: dict[str, int] = {}
    for f in files:
        ext = os.path.splitext(str(f.get("path", "")))[1].lower() or "(без розширення)"
        by_ext[ext] = by_ext.get(ext, 0) + 1
    return {
        "count": len(files) - (len(certs) if with_certs else 0),
        "bytes": sum(int(f.get("size") or 0) for f in files if f not in certs or not with_certs),
        "certs": len(certs) if with_certs else 0,
        "by_ext": sorted(by_ext.items(), key=lambda kv: -kv[1])[:12],
        "skipped": [_NON_ASCII.sub("•", f"{s.get('path')} — {s.get('reason')}") for s in (data.get("skipped") or [])][:10],
    }


class _RawReader:
    """`resp.raw` як файл для `_copy_hashed`, з межею обсягу."""

    def __init__(self, resp: Any) -> None:
        self._raw = resp.raw
        self._read = 0

    def read(self, size: int = -1) -> bytes:
        chunk = self._raw.read(size, decode_content=True)
        self._read += len(chunk)
        if self._read > MAX_ARCHIVE_BYTES:
            raise CopyError("Архів від агента більший за межу — копію перервано.")
        return chunk


def fetch_archive(target: Any, params: list[tuple[str, str]], dest: Path) -> tuple[int, str]:
    """Архів від агента → `dest.kmill-part` (sha256). Перейменування — після звірки."""
    resp = _get(target, params, stream=True, timeout=(CONNECT_TIMEOUT, READ_TIMEOUT))
    try:
        return eqf._copy_hashed(cast(BinaryIO, _RawReader(resp)), dest)
    except (CopyError, OSError):
        raise
    except Exception as exc:
        # Обрив посеред потоку (urllib3 ReadTimeout/ProtocolError) — не OSError;
        # без перетворення спроба не записалась би, і воркер смикав би верстат
        # щопроходу замість «через 30 хв». `.kmill-part` прибрав `_copy_hashed`.
        raise CopyError(f"Зв'язок з агентом обірвався під час копії ({exc.__class__.__name__}).") from None
    finally:
        resp.close()


def verify_archive(path: Path) -> tuple[dict[str, Any], str]:
    """Маніфест `complete` + sha256 кожного файлу в архіві = порахованому агентом.
    Повертає маніфест і відбиток складу (шлях + sha256 усіх файлів)."""
    try:
        with zipfile.ZipFile(path) as archive:
            try:
                manifest = json.loads(archive.read(MANIFEST).decode("utf-8"))
            except KeyError:
                raise CopyError("В архіві немає маніфесту агента — копія обірвалась.") from None
            if manifest.get("complete") is not True:
                raise CopyError("Агент не підтвердив повноту копії.")
            names = set(archive.namelist())
            lines = []
            for item in manifest.get("files") or []:
                name = _zip_name(str(item.get("path", "")))
                if name not in names:
                    raise CopyError(f"Файлу з маніфесту немає в архіві: {_NON_ASCII.sub('•', name)}")
                digest = hashlib.sha256()
                with archive.open(name) as fh:
                    for chunk in iter(lambda: fh.read(eqf.CHUNK), b""):
                        digest.update(chunk)
                if digest.hexdigest() != item.get("sha256"):
                    raise CopyError(f"Файл в архіві не збігся з прочитаним на верстаті: {_NON_ASCII.sub('•', name)}")
                lines.append(f"{str(item.get('path', '')).lower()}\0{item.get('sha256')}")
    except zipfile.BadZipFile:
        raise CopyError("Архів від агента битий.") from None
    lines.sort()
    return manifest, hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def _zip_name(path: str) -> str:
    """Дзеркало `zipName` агента: `C:\\a\\b.ini` → `C/a/b.ini`."""
    name = path.replace("\\", "/").replace(":", "", 1)
    return name.lstrip("/")


# ── Копія ───────────────────────────────────────────────────────────────────


def _incoming(main: Any, eq_id: int, kind: str) -> Path:
    return Path(main.path) / eqs.ROOT_FOLDER / INCOMING_DIR / f"e{eq_id}-{kind}.zip"


def _drop_part(dest: Path) -> None:
    try:
        dest.with_name(dest.name + eqf.PART_SUFFIX).unlink()
    except OSError:
        pass


def _store(db: Session, eq: Equipment, main: Any, *, kind: str, category: str, params: list[tuple[str, str]],
           previous: str, target: Any, user: Any, now: datetime,
           fetch: Callable[[Any, list[tuple[str, str]], Path], tuple[int, str]]) -> tuple[str, str, int]:
    """Один архів: забрати, звірити, зберегти (або «без змін»).
    Повертає (стан ok/same/empty, відбиток, кількість файлів)."""
    dest = _incoming(main, eq.id, kind)
    size, sha = fetch(target, params, dest)
    part = dest.with_name(dest.name + eqf.PART_SUFFIX)
    try:
        manifest, digest = verify_archive(part)
    except CopyError:
        _drop_part(dest)
        raise
    files = manifest.get("files") or []
    skipped = manifest.get("skipped") or []
    if not files:
        _drop_part(dest)
        return "empty", previous, 0
    if digest == previous:
        _drop_part(dest)
        return "same", digest, len(files)
    stamp = f"{now:%Y-%m-%d_%H-%M}"
    name = f"{'сертифікати' if kind == 'certs' else 'теки програми'} {stamp}.zip"
    note = f"агент: {len(files)} файлів" + (f", пропущено {len(skipped)}" if skipped else "")
    file = eqf._new_file(db, eq, name=name, category=category, note=note, before_update=False,
                         source=SOURCE, user=user, now=now)
    final = eqf.abs_path(main, file)
    final.parent.mkdir(parents=True, exist_ok=True)
    os.replace(part, final)
    file.size, file.sha256 = size, sha
    eqf.ensure_replicas(db)
    for replica in db.scalars(select(FileReplica).where(FileReplica.file_id == file.id)):
        if replica.storage_id == main.id:
            replica.state, replica.checked_at, replica.detail = "ok", now, ""
    eqf._event(db, file, user, "add", f"{size} байт, автокопія агентом ({len(files)} файлів)", now)
    return "ok", digest, len(files)


def copy_now(db: Session, eq: Equipment, *, user: Any = None, now: Optional[datetime] = None,
             state_of: Callable[[Session, int], Optional[str]] = machine_state,
             fetch: Callable[[Any, list[tuple[str, str]], Path], tuple[int, str]] = fetch_archive) -> Result:
    """Одна копія тек верстата. Нічого не кидає: результат пишеться в налаштування."""
    now = now or datetime.now()
    cfg = config_of(db, eq.id)
    folders = folders_of(cfg)
    if cfg is None or not folders:
        return Result("error", "Тек для копії не задано.")
    cfg.last_try_at = now
    result = _copy(db, eq, cfg, folders, user=user, now=now, state_of=state_of, fetch=fetch)
    cfg.last_state, cfg.last_note = result.state, result.note[:400]
    if result.state in ("ok", "same"):
        cfg.last_ok_at = now
    return result


def _copy(db: Session, eq: Equipment, cfg: EquipmentAgentCopy, folders: list[str], *, user: Any, now: datetime,
          state_of: Callable[[Session, int], Optional[str]],
          fetch: Callable[[Any, list[tuple[str, str]], Path], tuple[int, str]]) -> Result:
    try:
        target = target_for(db, eq)
    except CopyError as exc:
        return Result("error", str(exc))
    ok, why = can_copy_now(state_of(db, eq.machine_id or 0))
    if not ok:
        return Result("wait", f"Верстат зараз: {why} — копія пізніше, не під час роботи.")
    main = eqf.primary(db)
    if main is None:
        return Result("error", "Сховищ ще не задано (вкладка «Сховища»).")
    ready, why = eqf.storage_ready(main)
    if not ready:
        return Result("wait", f"Основне сховище «{main.name}»: {why}.")
    certs = ",".join(CERT_EXT)
    jobs = [("params", "params", _params(folders, skip=_skip(cfg, certs=cfg.with_certs)), cfg.last_digest)]
    if cfg.with_certs:
        jobs.append(("certs", eqf.LICENSES, _params(folders, only=certs), cfg.last_cert_digest))
    parts: list[str] = []
    stored = False
    for kind, category, params, previous in jobs:
        try:
            state, digest, count = _store(db, eq, main, kind=kind, category=category, params=params,
                                          previous=previous, target=target, user=user, now=now, fetch=fetch)
        except CopyError as exc:
            return Result("error", str(exc))
        except OSError as exc:
            return Result("error", f"Не вдалося записати в «{main.name}»: {exc}")
        word = "теки" if kind == "params" else "сертифікати"
        if kind == "params":
            cfg.last_digest = digest
        else:
            cfg.last_cert_digest = digest
        if state == "ok":
            stored = True
            parts.append(f"{word}: {count} файлів — нова версія")
        elif state == "same":
            parts.append(f"{word}: без змін")
        else:
            parts.append(f"{word}: файлів немає")
    return Result("ok" if stored else "same", "; ".join(parts) + ".")


# ── Фон і кнопка ────────────────────────────────────────────────────────────


def is_running(eq_id: int) -> bool:
    with _running_lock:
        return eq_id in _running


def _claim(eq_id: int) -> bool:
    with _running_lock:
        if eq_id in _running:
            return False
        _running.add(eq_id)
        return True


def _release(eq_id: int) -> None:
    with _running_lock:
        _running.discard(eq_id)


def run_one(session_factory: Callable[[], Session], eq_id: int, user_id: Optional[int]) -> Optional[Result]:
    """Копія одного обладнання у власній сесії. None — уже йде."""
    from app.models import User

    if not _claim(eq_id):
        return None
    try:
        with session_factory() as db:
            eq = db.get(Equipment, eq_id)
            if eq is None:
                return Result("error", "Обладнання немає.")
            user = db.get(User, user_id) if user_id else None
            result = copy_now(db, eq, user=user)
            db.commit()
            logger.info("Автокопія агентом e%s: %s — %s", eq_id, result.state, result.note)
            return result
    except Exception:
        logger.exception("Автокопія агентом e%s впала", eq_id)
        return Result("error", "Збій копії — подробиці в лозі.")
    finally:
        _release(eq_id)


def start(session_factory: Callable[[], Session], eq_id: int, user_id: Optional[int]) -> bool:
    """Кнопка «Копіювати зараз»: окремий потік, сторінка не чекає."""
    if is_running(eq_id):
        return False
    threading.Thread(target=run_one, args=(session_factory, eq_id, user_id),
                     name=f"kuubmill-agent-copy-{eq_id}", daemon=True).start()
    return True


def due(cfg: EquipmentAgentCopy, now: datetime) -> bool:
    if not cfg.enabled or not folders_of(cfg):
        return False
    if cfg.last_try_at is not None and now - cfg.last_try_at < RETRY_AFTER:
        return False
    return cfg.last_ok_at is None or now - cfg.last_ok_at >= timedelta(days=cfg.interval_days or DEFAULT_INTERVAL)


def run_due(session_factory: Callable[[], Session], now: Optional[datetime] = None,
            should_stop: Optional[Callable[[], bool]] = None) -> int:
    """Прохід воркера: усі ввімкнені, кому настав час. Повертає кількість спроб."""
    now = now or datetime.now()
    with session_factory() as db:
        ids = [cfg.equipment_id for cfg in db.scalars(select(EquipmentAgentCopy)) if due(cfg, now)]
    tried = 0
    for eq_id in ids:
        if should_stop is not None and should_stop():
            break
        if run_one(session_factory, eq_id, None) is not None:
            tried += 1
    return tried


# ── Типові теки ─────────────────────────────────────────────────────────────

AUTO_RETRY = timedelta(hours=6)
_auto_tried: dict[int, datetime] = {}
_auto_lock = threading.Lock()


def _list_files(target: Any) -> tuple[list[str], list[str], bool]:
    from app.services import machine_files

    try:
        return machine_files.list_files(target)
    except machine_files.AgentError as exc:
        raise CopyError(f"Агент не дав перелік тек: {exc}.") from None


ListFiles = Callable[[Any], tuple[list[str], list[str], bool]]


def detect(db: Session, eq: Equipment, list_files: Optional[ListFiles] = None) -> eqd.Suggestion:
    """Типові теки для цього верстата з ЖИВОГО переліку агента."""
    target = target_for(db, eq)
    roots, files, truncated = (list_files or _list_files)(target)
    found = eqd.suggest(roots, files)
    if found is None:
        tail = " (перелік агента неповний)" if truncated else ""
        raise CopyError("Систему верстата не впізнано — типових тек немає; впишіть теки руками" + tail + ".")
    return found


def apply_defaults(db: Session, eq: Equipment, found: eqd.Suggestion, *, user: Any = None,
                   now: Optional[datetime] = None) -> EquipmentAgentCopy:
    """Записати типові теки: автокопія ввімкнена, раз на 14 днів, без сертифікатів."""
    now = now or datetime.now()
    cfg = save_config(db, eq, enabled=True, folders_raw="\n".join(found.folders), with_certs=False,
                      interval_days=eqd.DEFAULT_INTERVAL_DAYS, user=user, now=now)
    cfg.system = found.system
    cfg.skip_ext = found.skip_ext
    db.flush()
    return cfg


def _auto_candidates(db: Session) -> list[int]:
    have = set(db.scalars(select(EquipmentAgentCopy.equipment_id)))
    out = []
    for eq in db.scalars(select(Equipment).where(Equipment.machine_id.is_not(None))):
        if eq.id in have or not eq.tracked or eq.status == "retired":
            continue
        machine = machine_of(db, eq)
        if machine is None or not machine.enabled:
            continue
        out.append(eq.id)
    return out


def auto_configure(session_factory: Callable[[], Session], now: Optional[datetime] = None,
                   list_files: Optional[ListFiles] = None,
                   should_stop: Optional[Callable[[], bool]] = None) -> int:
    """Прохід воркера: верстатам, у яких автокопії ще немає, — типові теки.

    Рядок, що вже є (зокрема вимкнений адміном), не чіпається ніколи. Старий
    агент, обрив чи невпізнана система — спроба знову не раніше AUTO_RETRY."""
    now = now or datetime.now()
    with session_factory() as db:
        ids = _auto_candidates(db)
    made = 0
    for eq_id in ids:
        if should_stop is not None and should_stop():
            break
        with _auto_lock:
            last = _auto_tried.get(eq_id)
            if last is not None and now - last < AUTO_RETRY:
                continue
            _auto_tried[eq_id] = now
        try:
            with session_factory() as db:
                eq = db.get(Equipment, eq_id)
                if eq is None or config_of(db, eq_id) is not None:
                    continue
                found = detect(db, eq, list_files=list_files)
                apply_defaults(db, eq, found, now=now)
                db.commit()
            made += 1
            logger.info("Автокопія агентом e%s: типові теки (%s): %s", eq_id, found.title, "; ".join(found.folders))
        except CopyError as exc:
            logger.info("Автокопія агентом e%s: типових тек не задано — %s", eq_id, exc)
        except Exception:
            logger.exception("Автокопія агентом e%s: типові теки не записано", eq_id)
    return made


def view(db: Session, eq: Equipment) -> dict[str, Any]:
    cfg = config_of(db, eq.id)
    return {
        "cfg": cfg,
        "system_title": eqd.TITLES.get(cfg.system, "") if cfg and cfg.system else "",
        "folders": folders_of(cfg),
        "running": is_running(eq.id),
        "intervals": INTERVALS,
        "default_interval": DEFAULT_INTERVAL,
        "last_states": LAST_STATES,
        "has_machine": eq.machine_id is not None,
        "next_at": (cfg.last_ok_at + timedelta(days=cfg.interval_days)) if cfg and cfg.enabled and cfg.last_ok_at else None,
    }


__all__ = [
    "CopyError", "Result", "config_of", "folders_of", "parse_folders", "save_config", "can_copy_now",
    "preview", "fetch_archive", "verify_archive", "copy_now", "run_one", "start", "due", "run_due",
    "is_running", "view", "detect", "apply_defaults", "auto_configure",
]
