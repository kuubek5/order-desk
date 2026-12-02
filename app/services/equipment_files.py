"""Архів файлів обладнання з двома копіями (EQUIPMENT_BRIEF.md §2, §5, §10, етап Ф3).

Незламне (бриф §2):

* **Захищено лише коли sha256 збігся в ОБОХ сховищах.** До того — «копіюється».
* **Недоступне сховище нічого не «втрачає» і не стирає.** Стан копії
  `unreachable`, вона чекає; «не бачу» ≠ «немає» (`app/fs_probe.path_state`).
* **На дзеркалі нічого не видаляється автоматично.** Старі версії прибирає лише
  правило зберігання за кнопкою адміна, який бачить, що саме зникне.
* **Шляхи сховищ задає адмін KuubMill на екрані, після проби запису.** Вшитих
  чи вгаданих шляхів немає: шару Synology створює власник.

Шлях файлу: запис у основне сховище як `<ім'я>.kmill-part` з підрахунком
sha256 → перейменування → черга на дзеркало (воркер `replicate_once`) → копія
`.kmill-part` → звірка sha256 → «звірено». Великі файли (образи ОС, десятки ГБ)
не тягнемо через браузер: їх кладуть у «вхідну теку» на сервері, і воркер
переносить їх у основне сховище сам (`register_inbox` → `ingest_from`).

Усе копіювання — у фоновому воркері, ніколи на event loop.
"""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO, Callable, Iterable, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.fs_probe import ABSENT, PRESENT, UNREACHABLE, path_state
from app.models import Equipment, EquipmentFile, EquipmentFileEvent, FileReplica, StorageTarget, User
from app.services import equipment as eqs
from app.settings_store import get_setting, set_setting

logger = logging.getLogger(__name__)

CATEGORIES: dict[str, str] = {
    "full_copy": "Повна копія верстата",
    "params": "Параметри й калібрування",
    "software": "Керуюча програма і прошивка",
    "os_image": "Образ ОС",
    "licenses": "Ліцензії й ключі",
    "docs": "Документація й інструкції",
    "photos": "Фото записів журналу",
    "other": "Інше",
    # Посібники виробника — спільні для моделі, без обладнання (`equipment_manuals`).
    "manuals": "Посібники виробника",
}
LICENSES = "licenses"
MANUALS = "manuals"
# Категорії, які не кладуться на одне обладнання (форма «Файли й копії» їх не пропонує).
SHARED_CATEGORIES = frozenset({MANUALS})
ROLES: dict[str, str] = {"primary": "Основне", "mirror": "Дзеркало"}
STATES: dict[str, str] = {
    "ok": "звірено", "copying": "копіюється", "mismatch": "розходиться",
    "missing": "немає", "unreachable": "недоступно",
}

INBOX_KEY = "equipment_inbox_dir"
KEEP_KEY = "equipment_keep_versions"
DEFAULT_KEEP = 3
FILES_DIR = "Файли"
PART_SUFFIX = ".kmill-part"
CHUNK = 4 * 1024 * 1024
# Через браузер — до 4 ГБ; більше — у вхідну теку (бриф §5).
MAX_UPLOAD_BYTES = 4 * 1024 ** 3
# Файл у вхідній теці ще пишеться, поки змінюється: беремо лише «спокійний».
INBOX_STABLE_SECONDS = 60
# Тихе псування диска: раз на тиждень перечитати копію й звірити хеш.
VERIFY_EVERY = timedelta(days=7)
VERIFY_BYTES_PER_PASS = 2 * 1024 ** 3
MAX_ATTEMPTS = 5


class FileError(ValueError):
    """Помилка для людини."""


# Прогрес поточного копіювання: (файл, сховище) → (скопійовано, усього). Лише пам'ять.
_progress: dict[tuple[int, int], tuple[int, int]] = {}
_progress_lock = threading.Lock()


def progress_of(file_id: int, storage_id: int) -> Optional[int]:
    with _progress_lock:
        hit = _progress.get((file_id, storage_id))
    if not hit or not hit[1]:
        return None
    return int(hit[0] * 100 / hit[1])


def _set_progress(key: tuple[int, int], done: int, total: int) -> None:
    with _progress_lock:
        _progress[key] = (done, total)


def _clear_progress(key: tuple[int, int]) -> None:
    with _progress_lock:
        _progress.pop(key, None)


# ── Сховища ─────────────────────────────────────────────────────────────────


def storages(db: Session, *, enabled_only: bool = True) -> list[StorageTarget]:
    query = select(StorageTarget)
    if enabled_only:
        query = query.where(StorageTarget.enabled.is_(True))
    rows = list(db.scalars(query.order_by(StorageTarget.id)))
    return sorted(rows, key=lambda s: (s.role != "primary", s.id))


def primary(db: Session) -> Optional[StorageTarget]:
    return next((s for s in storages(db) if s.role == "primary"), None)


def probe_path(raw: str) -> tuple[bool, str, Optional[int]]:
    """Проба запису: тека `KuubMill-Equipment`, пробний файл, вільне місце."""
    raw = (raw or "").strip()
    if not raw:
        return False, "Шлях порожній.", None
    root = Path(raw)
    if not root.is_absolute():
        return False, "Потрібен повний шлях (з літерою диска або \\\\сервер\\шара).", None
    try:
        target = root / eqs.ROOT_FOLDER
        target.mkdir(parents=True, exist_ok=True)
        probe = target / ".kmill-write-probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        free = shutil.disk_usage(root).free
    except OSError as exc:
        return False, str(exc), None
    return True, str(target), free


def save_storage(db: Session, *, storage: Optional[StorageTarget], name: str, path: str, role: str,
                 user: Any, now: Optional[datetime] = None) -> StorageTarget:
    """Нове сховище або зміна наявного — лише після вдалої проби запису."""
    now = now or datetime.now()
    name = (name or "").strip()[:80]
    path = (path or "").strip()
    if role not in ROLES:
        raise FileError("Невідома роль сховища.")
    if not name:
        raise FileError("Назва сховища порожня.")
    ok, detail, free = probe_path(path)
    if not ok:
        raise FileError(f"У теку не пишеться — не збережено: {detail}")
    other_primary = next((s for s in storages(db, enabled_only=False)
                          if s.role == "primary" and (storage is None or s.id != storage.id)), None)
    if role == "primary" and other_primary is not None:
        raise FileError(f"Основне сховище вже є («{other_primary.name}»). Друге — дзеркало.")
    if storage is None:
        storage = StorageTarget(created_at=now, created_by_id=getattr(user, "id", None))
        db.add(storage)
    elif os.path.normcase(storage.path.rstrip("\\/")) != os.path.normcase(path.rstrip("\\/")):
        # Новий шлях: на ньому файлів ще немає — копії мусять лягти наново.
        for replica in db.scalars(select(FileReplica).where(FileReplica.storage_id == storage.id)):
            replica.state, replica.checked_at, replica.attempts = "copying", None, 0
            replica.detail = "шлях сховища змінено"
    storage.name, storage.path, storage.role, storage.enabled = name, path, role, True
    storage.last_probe_at, storage.last_probe_ok, storage.last_probe_detail = now, True, detail[:400]
    storage.free_bytes = free
    storage.updated_at, storage.updated_by_id = now, getattr(user, "id", None)
    db.flush()
    try:
        write_marker(storage)
    except OSError as exc:
        raise FileError(f"Позначку сховища не записано: {exc}") from exc
    ensure_replicas(db)
    return storage


MARKER = ".kmill-storage"


def _marker(storage: StorageTarget) -> Path:
    return Path(storage.path) / eqs.ROOT_FOLDER / MARKER


def write_marker(storage: StorageTarget) -> None:
    """Позначка «це сховище KuubMill №id» — пишеться лише з дії адміна."""
    _marker(storage).write_text(f"KuubMill storage {storage.id}\n", encoding="utf-8")


def storage_ready(storage: StorageTarget) -> tuple[bool, str]:
    """Чи можна писати в сховище: корінь видно І позначка на місці.

    Без позначки тека інша (перепідключили не ту шару) або її очистили, і
    «записано» там означало б записано не туди. Тек тут НЕ створюємо: відключене
    сховище інакше «оживало» б порожньою новою текою (знайдено вживу 01.12.26)."""
    state = path_state(Path(storage.path))
    if state != PRESENT:
        return False, "недоступне" if state == UNREACHABLE else "теки немає"
    marker = path_state(_marker(storage))
    if marker == UNREACHABLE:
        return False, "недоступне"
    if marker == ABSENT:
        return False, "немає позначки KuubMill — тека інша або очищена; адмін тисне «Перевірити»"
    return True, ""


def recheck_storage(storage: StorageTarget, now: Optional[datetime] = None, *, repair: bool = False) -> bool:
    """Проба сховища. Воркер — без `repair`: лише дивиться, нічого не створює.
    Кнопка адміна «Перевірити» — з `repair`: створює теку й позначку наново."""
    now = now or datetime.now()
    if repair:
        ok, detail, free = probe_path(storage.path)
        if ok:
            try:
                write_marker(storage)
            except OSError as exc:
                ok, detail = False, str(exc)
    else:
        ok, detail = storage_ready(storage)
        free = None
        if ok:
            try:
                probe = _marker(storage).with_name(".kmill-write-probe")
                probe.write_text("ok", encoding="utf-8")
                probe.unlink()
                free = shutil.disk_usage(storage.path).free
                detail = str(Path(storage.path) / eqs.ROOT_FOLDER)
            except OSError as exc:
                ok, detail = False, str(exc)
    storage.last_probe_at, storage.last_probe_ok = now, ok
    storage.last_probe_detail = detail[:400]
    if free is not None:
        storage.free_bytes = free
    return ok


def refresh_storages(db: Session, now: Optional[datetime] = None) -> None:
    """Прохід воркера: проба кожного сховища. Зникла позначка → звірені копії в
    ньому вже не «звірено», а «немає»: файл не можна вважати захищеним, поки
    його не покладуть наново (після «Перевірити» адміна)."""
    for storage in storages(db):
        if recheck_storage(storage, now):
            continue
        if "позначки" in storage.last_probe_detail:
            for replica in db.scalars(select(FileReplica).where(
                    FileReplica.storage_id == storage.id, FileReplica.state == "ok")):
                replica.state, replica.detail = "missing", "сховище без позначки KuubMill"


def ensure_replicas(db: Session) -> int:
    """Кожен живий файл має рядок копії в кожному ввімкненому сховищі."""
    targets = storages(db)
    if not targets:
        return 0
    have = {(r.file_id, r.storage_id) for r in db.scalars(select(FileReplica))}
    added = 0
    for file_id in db.scalars(select(EquipmentFile.id).where(EquipmentFile.removed_at.is_(None))):
        for s in targets:
            if (file_id, s.id) not in have:
                db.add(FileReplica(file_id=file_id, storage_id=s.id, state="copying"))
                added += 1
    db.flush()
    return added


# ── Шляхи ───────────────────────────────────────────────────────────────────


def _safe(name: str, limit: int = 120) -> str:
    cleaned = eqs._UNSAFE.sub("_", name or "").strip(" .")
    return cleaned[:limit] or "файл"


def equipment_rel(db: Session, eq: Equipment) -> PurePosixPath:
    machines, furnaces = eqs._names(db)
    name = eqs.display_name(eq, machines, furnaces)
    folder = eqs.equipment_dir(Path("."), eq, name)
    return PurePosixPath(*folder.parts)


def _version_folder(file: EquipmentFile) -> str:
    label = f"{file.created_at:%Y-%m-%d %H-%M} №{file.id}"
    if file.before_update:
        label += " — перед оновленням"
    if file.note:
        label += f" — {_safe(file.note, 60)}"
    return label


def abs_path(storage: StorageTarget, file: EquipmentFile) -> Path:
    return Path(storage.path).joinpath(*PurePosixPath(file.rel_path).parts)


def _new_file(db: Session, eq: Optional[Equipment], *, name: str, category: str, note: str,
              before_update: bool, source: str, user: Any, now: datetime,
              folder: Optional[PurePosixPath] = None) -> EquipmentFile:
    """Версія файлу. `eq` None — спільний файл (посібник моделі): тека в
    сховищі тоді `folder`, а не тека обладнання."""
    if category not in CATEGORIES:
        raise FileError("Оберіть категорію файлу.")
    if (eq is None) != (category in SHARED_CATEGORIES) or (eq is None and folder is None):
        raise FileError("Ця категорія не для цього місця.")
    file = EquipmentFile(
        equipment_id=eq.id if eq is not None else None, category=category, name=_safe(name, 200),
        note=(note or "").strip()[:300], before_update=before_update, source=source, created_at=now,
        created_by_id=getattr(user, "id", None), rel_path="",
    )
    db.add(file)
    db.flush()
    if eq is None:
        assert folder is not None
        rel = folder / _version_folder(file) / file.name
    else:
        rel = equipment_rel(db, eq) / FILES_DIR / CATEGORIES[category] / _version_folder(file) / file.name
    file.rel_path = str(rel)
    return file


def _event(db: Session, file: EquipmentFile, user: Any, action: str, detail: str = "",
           now: Optional[datetime] = None) -> None:
    db.add(EquipmentFileEvent(file_id=file.id, user_id=getattr(user, "id", None), action=action,
                              at=now or datetime.now(), detail=detail[:300]))


def _copy_hashed(src: BinaryIO, target: Path, *, total: Optional[int] = None,
                 key: Optional[tuple[int, int]] = None,
                 should_stop: Optional[Callable[[], bool]] = None,
                 limit: Optional[int] = None) -> tuple[int, str]:
    """Потік → `<ціль>.kmill-part` із sha256 → (байтів, хеш). Перейменування робить
    викликач — лише після звірки. Частковий файл прибирається при будь-якому збої."""
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + PART_SUFFIX)
    digest = hashlib.sha256()
    size = 0
    try:
        with open(part, "wb") as out:
            while True:
                chunk = src.read(CHUNK)
                if not chunk:
                    break
                size += len(chunk)
                if limit is not None and size > limit:
                    raise FileError("Файл завеликий для браузера — покладіть його у вхідну теку.")
                digest.update(chunk)
                out.write(chunk)
                if key is not None and total:
                    _set_progress(key, size, total)
                if should_stop is not None and should_stop():
                    raise InterruptedError("зупинка")
            out.flush()
            os.fsync(out.fileno())
    except BaseException:
        try:
            part.unlink()
        except OSError:
            pass
        raise
    return size, digest.hexdigest()


def _finish_part(target: Path) -> None:
    os.replace(target.with_name(target.name + PART_SUFFIX), target)


def _hash_file(path: Path, should_stop: Optional[Callable[[], bool]] = None) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(CHUNK)
            if not chunk:
                break
            digest.update(chunk)
            if should_stop is not None and should_stop():
                raise InterruptedError("зупинка")
    return digest.hexdigest()


# ── Додати файл ─────────────────────────────────────────────────────────────


def store_upload(db: Session, eq: Optional[Equipment], *, name: str, category: str, note: str,
                 before_update: bool, stream: BinaryIO, user: Any,
                 now: Optional[datetime] = None, folder: Optional[PurePosixPath] = None) -> EquipmentFile:
    """Файл із браузера → основне сховище (`.kmill-part`, sha256, перейменування).
    Дзеркало доганяє воркер. Без основного сховища — помилка, нічого не пишеться."""
    now = now or datetime.now()
    main = primary(db)
    if main is None:
        raise FileError("Сховища ще не задано — це робить адмін KuubMill на вкладці «Сховища».")
    if not (name or "").strip():
        raise FileError("Оберіть файл.")
    file = _new_file(db, eq, name=name, category=category, note=note, before_update=before_update,
                     source="upload", user=user, now=now, folder=folder)
    target = abs_path(main, file)
    ready, why = storage_ready(main)
    if not ready:
        raise FileError(f"Основне сховище «{main.name}»: {why} — файл не збережено.")
    try:
        size, digest = _copy_hashed(stream, target, limit=MAX_UPLOAD_BYTES)
        _finish_part(target)
    except FileError:
        raise
    except OSError as exc:
        raise FileError(f"Не вдалося записати в «{main.name}»: {exc}") from exc
    file.size, file.sha256 = size, digest
    ensure_replicas(db)
    for replica in db.scalars(select(FileReplica).where(FileReplica.file_id == file.id)):
        if replica.storage_id == main.id:
            replica.state, replica.checked_at, replica.detail = "ok", now, ""
    _event(db, file, user, "add", f"{size} байт, через браузер", now)
    return file


# ── Вхідна тека ─────────────────────────────────────────────────────────────


def inbox_root(db: Session) -> Optional[Path]:
    raw = (get_setting(db, INBOX_KEY) or "").strip()
    return Path(raw) if raw else None


def probe_inbox(raw: str) -> tuple[bool, str]:
    raw = (raw or "").strip()
    if not raw:
        return True, "вхідну теку вимкнено"
    root = Path(raw)
    if not root.is_absolute():
        return False, "Потрібен повний шлях."
    try:
        root.mkdir(parents=True, exist_ok=True)
        probe = root / ".kmill-write-probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        return False, str(exc)
    return True, str(root)


@dataclass
class InboxItem:
    name: str
    size: int
    modified: datetime
    stable: bool
    taken: bool


INBOX_MAX_DEPTH = 3
INBOX_MAX_FILES = 500


def _inbox_entries(root: Path, nested: bool) -> list[tuple[str, os.DirEntry]]:
    """(відносна назва через «/», запис). Без `nested` — лише верхній рівень."""
    out: list[tuple[str, os.DirEntry]] = []
    stack: list[tuple[Path, str, int]] = [(root, "", 0)]
    while stack and len(out) < INBOX_MAX_FILES:
        folder, prefix, depth = stack.pop()
        try:
            entries = sorted(os.scandir(folder), key=lambda e: e.name)
        except OSError:
            continue
        for entry in entries:
            if entry.name.startswith(".") or entry.name.endswith(PART_SUFFIX):
                continue
            rel = f"{prefix}{entry.name}"
            if entry.is_dir(follow_symlinks=False):
                if nested and depth + 1 < INBOX_MAX_DEPTH:
                    stack.append((Path(entry.path), rel + "/", depth + 1))
            elif entry.is_file(follow_symlinks=False):
                out.append((rel, entry))
    return out


def inbox_items(db: Session, now: Optional[datetime] = None, *, nested: bool = False) -> list[InboxItem]:
    """Файли вхідної теки (з `nested` — і в підтеках, назва через «/»).
    «Спокійний» — не мінявся хвилину."""
    root = inbox_root(db)
    if root is None:
        return []
    now = now or datetime.now()
    taken = {
        os.path.normcase(f.ingest_from) for f in db.scalars(
            select(EquipmentFile).where(EquipmentFile.ingest_from != "", EquipmentFile.removed_at.is_(None)))
    }
    out = []
    for rel, entry in _inbox_entries(root, nested):
        try:
            st = entry.stat()
        except OSError:
            continue
        modified = datetime.fromtimestamp(st.st_mtime)
        out.append(InboxItem(
            name=rel, size=st.st_size, modified=modified,
            stable=(now - modified).total_seconds() >= INBOX_STABLE_SECONDS,
            taken=os.path.normcase(entry.path) in taken,
        ))
    return sorted(out, key=lambda i: i.modified)


def register_inbox(db: Session, eq: Optional[Equipment], *, item_name: str, category: str, note: str,
                   before_update: bool, user: Any, now: Optional[datetime] = None,
                   folder: Optional[PurePosixPath] = None, nested: bool = False) -> EquipmentFile:
    """Файл із вхідної теки → облік; переносить його воркер (хеш, дві копії).
    `nested` — `item_name` може бути шляхом у підтеці через «/» (розбір посібників)."""
    now = now or datetime.now()
    if primary(db) is None:
        raise FileError("Сховища ще не задано — це робить адмін KuubMill на вкладці «Сховища».")
    item = next((i for i in inbox_items(db, now, nested=nested) if i.name == item_name), None)
    if item is None:
        raise FileError("Такого файла у вхідній теці немає.")
    if item.taken:
        raise FileError("Цей файл уже прийнято — він переноситься.")
    if not item.stable:
        raise FileError("Файл ще пишеться (змінювався менше хвилини тому) — спробуйте трохи згодом.")
    root = inbox_root(db)
    assert root is not None
    file = _new_file(db, eq, name=PurePosixPath(item.name).name, category=category, note=note,
                     before_update=before_update, source="inbox", user=user, now=now, folder=folder)
    file.ingest_from = str(root.joinpath(*PurePosixPath(item.name).parts))
    file.size = item.size
    ensure_replicas(db)
    _event(db, file, user, "add", f"{item.size} байт, з вхідної теки", now)
    return file


# ── Воркер: перенос, копії, звірка ──────────────────────────────────────────


def _storage_reachable(storage: StorageTarget) -> bool:
    return storage_ready(storage)[0]


def _ingest(db: Session, file: EquipmentFile, main: StorageTarget, replica: FileReplica,
            now: datetime, should_stop: Callable[[], bool]) -> None:
    src = Path(file.ingest_from)
    state = path_state(src)
    if state == UNREACHABLE or not _storage_reachable(main):
        replica.state, replica.detail = "unreachable", "вхідна тека або основне сховище недоступні"
        return
    if state == ABSENT:
        replica.state, replica.detail = "missing", "у вхідній теці файла вже немає"
        return
    target = abs_path(main, file)
    key = (file.id, main.id)
    total = src.stat().st_size
    try:
        with open(src, "rb") as fh:
            size, digest = _copy_hashed(fh, target, total=total, key=key, should_stop=should_stop)
        # Перечитати джерело: файл, що змінився під час копіювання, — не той файл.
        if _hash_file(src, should_stop) != digest:
            target.with_name(target.name + PART_SUFFIX).unlink(missing_ok=True)
            replica.state, replica.detail = "mismatch", "файл у вхідній теці змінювався під час переносу"
            replica.attempts += 1
            return
        _finish_part(target)
    finally:
        _clear_progress(key)
    file.size, file.sha256 = size, digest
    replica.state, replica.checked_at, replica.detail, replica.attempts = "ok", now, "", 0
    db.flush()
    try:
        src.unlink()
        file.ingest_from = ""
    except OSError as exc:
        # Копія вже в сховищі; джерело приберуть руками — відмітка лишається.
        logger.warning("Обладнання: файл у вхідній теці не прибрано (%s): %s", src.name, exc)


def _copy_replica(db: Session, file: EquipmentFile, replica: FileReplica, target_storage: StorageTarget,
                  sources: list[tuple[StorageTarget, FileReplica]], now: datetime,
                  should_stop: Callable[[], bool]) -> None:
    if not _storage_reachable(target_storage):
        replica.state, replica.detail = "unreachable", "сховище недоступне — копія чекає"
        return
    source = next(((s, r) for s, r in sources if path_state(abs_path(s, file)) == PRESENT), None)
    if source is None:
        replica.detail = "джерела ще немає"
        return
    src_path = abs_path(source[0], file)
    target = abs_path(target_storage, file)
    key = (file.id, target_storage.id)
    try:
        with open(src_path, "rb") as fh:
            _size, digest = _copy_hashed(fh, target, total=file.size, key=key, should_stop=should_stop)
    finally:
        _clear_progress(key)
    if digest != file.sha256:
        target.with_name(target.name + PART_SUFFIX).unlink(missing_ok=True)
        replica.state, replica.detail = "mismatch", "sha256 копії не збігся з оригіналом"
        replica.attempts += 1
        logger.warning("Обладнання: копія файлу №%s у «%s» розійшлась за sha256", file.id, target_storage.name)
        return
    _finish_part(target)
    replica.state, replica.checked_at, replica.detail, replica.attempts = "ok", now, "", 0


def verify_replica(file: EquipmentFile, storage: StorageTarget, replica: FileReplica, now: datetime,
                   should_stop: Optional[Callable[[], bool]] = None) -> None:
    path = abs_path(storage, file)
    state = path_state(path)
    if state == UNREACHABLE:
        replica.state, replica.detail = "unreachable", "сховище недоступне"
        return
    if state == ABSENT:
        replica.state, replica.detail = "missing", "файла немає на місці"
        replica.checked_at = now
        return
    digest = _hash_file(path, should_stop)
    replica.checked_at = now
    if digest == file.sha256:
        replica.state, replica.detail = "ok", ""
    else:
        replica.state, replica.detail = "mismatch", "sha256 не збігся — файл зіпсовано або підмінено"
        logger.warning("Обладнання: перевірка — файл №%s у «%s» розходиться за sha256", file.id, storage.name)


def replicate_once(db: Session, now: Optional[datetime] = None, *,
                   should_stop: Callable[[], bool] = lambda: False,
                   verify_budget: int = VERIFY_BYTES_PER_PASS) -> dict[str, int]:
    """Один прохід воркера. Повертає лічильники (для логу й тестів)."""
    now = now or datetime.now()
    stats = {"ingested": 0, "copied": 0, "verified": 0, "waiting": 0}
    targets = {s.id: s for s in storages(db)}
    if not targets:
        return stats
    ensure_replicas(db)
    db.commit()
    main = primary(db)
    files = {f.id: f for f in db.scalars(select(EquipmentFile).where(EquipmentFile.removed_at.is_(None)))}
    replicas = [r for r in db.scalars(select(FileReplica)) if r.file_id in files and r.storage_id in targets]
    by_file: dict[int, list[FileReplica]] = {}
    for r in replicas:
        by_file.setdefault(r.file_id, []).append(r)

    # 1) Вхідна тека → основне сховище.
    for file in files.values():
        if should_stop():
            return stats
        if not file.ingest_from or main is None:
            continue
        replica = next((r for r in by_file.get(file.id, []) if r.storage_id == main.id), None)
        if replica is None or replica.state == "ok" or replica.attempts >= MAX_ATTEMPTS:
            continue
        try:
            _ingest(db, file, main, replica, now, should_stop)
        except InterruptedError:
            return stats
        except OSError as exc:
            replica.state, replica.detail = "unreachable", str(exc)[:400]
            replica.attempts += 1
        db.commit()
        stats["ingested"] += replica.state == "ok"

    # 2) Копії на інші сховища.
    for file_id, reps in by_file.items():
        file = files[file_id]
        if not file.sha256:
            continue  # ще не перенесено з вхідної теки
        sources = [(targets[r.storage_id], r) for r in reps if r.state == "ok"]
        for replica in reps:
            if should_stop():
                return stats
            if replica.state == "ok" or replica.attempts >= MAX_ATTEMPTS:
                continue
            try:
                _copy_replica(db, file, replica, targets[replica.storage_id], sources, now, should_stop)
            except InterruptedError:
                return stats
            except OSError as exc:
                replica.state, replica.detail = "unreachable", str(exc)[:400]
                replica.attempts += 1
            db.commit()
            if replica.state == "ok":
                stats["copied"] += 1
                sources.append((targets[replica.storage_id], replica))
            else:
                stats["waiting"] += 1

    # 3) Перевірка цілісності: що давно не звіряли — частинами.
    stale = sorted(
        (r for r in replicas if r.state == "ok" and (r.checked_at is None or now - r.checked_at >= VERIFY_EVERY)),
        key=lambda r: r.checked_at or datetime.min,
    )
    spent = 0
    for replica in stale:
        file = files[replica.file_id]
        if should_stop() or (spent and spent + (file.size or 0) > verify_budget):
            break
        try:
            verify_replica(file, targets[replica.storage_id], replica, now, should_stop)
        except InterruptedError:
            return stats
        except OSError as exc:
            replica.state, replica.detail = "unreachable", str(exc)[:400]
        spent += file.size or 0
        stats["verified"] += 1
        db.commit()
    return stats


def verify_now(db: Session, file: EquipmentFile, user: Any) -> None:
    """«Перевірити зараз»: звірку робить воркер на найближчому проході."""
    for replica in db.scalars(select(FileReplica).where(FileReplica.file_id == file.id)):
        replica.checked_at = None
        if replica.state in ("unreachable", "mismatch", "missing"):
            replica.attempts = 0
            if replica.state != "mismatch":
                replica.state = "copying"
    _event(db, file, user, "verify", "звірку замовлено")


# ── Огляд для екрана ────────────────────────────────────────────────────────


def size_text(size: Optional[int]) -> str:
    if size is None:
        return ""
    value = float(size)
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if value < 1024 or unit == "ГБ":
            return f"{value:.0f} {unit}" if unit in ("Б", "КБ") else f"{value:.1f} {unit}".replace(".", ",")
        value /= 1024
    return f"{size} Б"


@dataclass
class ReplicaView:
    storage: StorageTarget
    state: str
    progress: Optional[int]
    checked_at: Optional[datetime]
    detail: str


@dataclass
class FileView:
    file: EquipmentFile
    replicas: list[ReplicaView]
    protected: bool


def file_views(db: Session, equipment_id: int, *, with_licenses: bool) -> list[FileView]:
    query = select(EquipmentFile).where(EquipmentFile.equipment_id == equipment_id,
                                        EquipmentFile.removed_at.is_(None))
    if not with_licenses:
        query = query.where(EquipmentFile.category != LICENSES)
    files = list(db.scalars(query.order_by(EquipmentFile.created_at.desc(), EquipmentFile.id.desc())))
    targets = storages(db)
    reps: dict[tuple[int, int], FileReplica] = {
        (r.file_id, r.storage_id): r
        for r in db.scalars(select(FileReplica).where(FileReplica.file_id.in_([f.id for f in files])))
    } if files else {}
    out = []
    for f in files:
        views = []
        for s in targets:
            r = reps.get((f.id, s.id))
            state = r.state if r else "copying"
            views.append(ReplicaView(s, state, progress_of(f.id, s.id) if state != "ok" else None,
                                     r.checked_at if r else None, r.detail if r else ""))
        out.append(FileView(f, views, protected=len(targets) >= 2 and all(v.state == "ok" for v in views)))
    return out


def by_category(views: Iterable[FileView]) -> list[dict]:
    groups: dict[str, list[FileView]] = {}
    for v in views:
        groups.setdefault(v.file.category, []).append(v)
    return [{"key": key, "title": CATEGORIES[key], "items": groups[key]} for key in CATEGORIES if key in groups]


def storage_alerts(db: Session) -> list[str]:
    """Банер: сховище недоступне / копії чекають. Нічого не «втрачено» — чекає."""
    out: list[str] = []
    targets = storages(db)
    if not targets:
        return out
    if len(targets) < 2:
        out.append("Задано лише одне сховище — файли ще не захищені другою копією.")
    waiting: dict[int, int] = {}
    for r in db.scalars(select(FileReplica).where(FileReplica.state != "ok")):
        waiting[r.storage_id] = waiting.get(r.storage_id, 0) + 1
    for s in targets:
        if s.last_probe_at is not None and not s.last_probe_ok:
            out.append(f"Сховище «{s.name}» недоступне — копії ({waiting.get(s.id, 0)}) чекають, нічого не втрачено.")
        elif waiting.get(s.id):
            out.append(f"«{s.name}»: {waiting[s.id]} копій ще не звірено.")
    return out


def download_path(db: Session, file: EquipmentFile) -> Optional[Path]:
    """Звідки віддати файл: перша звірена копія, що зараз на місці (основне першим)."""
    reps = {r.storage_id: r for r in db.scalars(select(FileReplica).where(FileReplica.file_id == file.id))}
    for s in storages(db):
        r = reps.get(s.id)
        if r is not None and r.state == "ok":
            path = abs_path(s, file)
            if path_state(path) == PRESENT:
                return path
    return None


def note_download(db: Session, file: EquipmentFile, user: Any, address: str) -> None:
    _event(db, file, user, "download", f"з {address}")


def events_of(db: Session, file_id: int, limit: int = 20) -> list[tuple[EquipmentFileEvent, str]]:
    people = {u.id: (u.full_name or u.username) for u in db.scalars(select(User))}
    rows = db.scalars(select(EquipmentFileEvent).where(EquipmentFileEvent.file_id == file_id)
                      .order_by(EquipmentFileEvent.at.desc()).limit(limit))
    return [(e, people.get(e.user_id or 0, "—")) for e in rows]


# ── Правило зберігання (лише за кнопкою адміна) ─────────────────────────────


def keep_versions(db: Session) -> int:
    raw = (get_setting(db, KEEP_KEY) or "").strip()
    return int(raw) if raw.isdigit() and int(raw) >= 1 else DEFAULT_KEEP


def set_keep_versions(db: Session, raw: str) -> int:
    raw = (raw or "").strip()
    if not raw.isdigit() or not 1 <= int(raw) <= 100:
        raise FileError("Скільки версій тримати — ціле число від 1 до 100.")
    set_setting(db, KEEP_KEY, raw)
    return int(raw)


def retention_preview(db: Session, equipment_id: Optional[int] = None) -> list[EquipmentFile]:
    """Що прибрало б правило: усе, крім N найновіших версій кожної категорії
    обладнання й усіх «перед оновленням». Нічого не видаляє."""
    keep = keep_versions(db)
    # Посібники — не версії одного файлу, а різні документи: правило їх не чіпає.
    query = select(EquipmentFile).where(EquipmentFile.removed_at.is_(None), EquipmentFile.ingest_from == "",
                                        EquipmentFile.category.not_in(SHARED_CATEGORIES))
    if equipment_id is not None:
        query = query.where(EquipmentFile.equipment_id == equipment_id)
    groups: dict[tuple[Optional[int], str], list[EquipmentFile]] = {}
    for f in db.scalars(query.order_by(EquipmentFile.created_at.desc(), EquipmentFile.id.desc())):
        groups.setdefault((f.equipment_id, f.category), []).append(f)
    out: list[EquipmentFile] = []
    for items in groups.values():
        out.extend(f for f in items[keep:] if not f.before_update)
    return out


def apply_retention(db: Session, ids: Iterable[int], user: Any,
                    now: Optional[datetime] = None) -> tuple[int, list[str]]:
    """Прибрати ПІДТВЕРДЖЕНІ адміном версії з усіх сховищ. Лише ті, що й зараз
    у переліку правила; недоступне сховище — файл лишається обліковим (не
    «напівприбраний»), причина повертається."""
    now = now or datetime.now()
    allowed = {f.id: f for f in retention_preview(db)}
    targets = storages(db, enabled_only=False)
    removed, problems = 0, []
    for file_id in ids:
        file = allowed.get(file_id)
        if file is None:
            continue
        paths = [abs_path(s, file) for s in targets]
        if any(path_state(p) == UNREACHABLE for p in paths):
            problems.append(f"{file.name}: сховище недоступне — не прибрано")
            continue
        failed = False
        for path in paths:
            try:
                path.unlink(missing_ok=True)
                try:
                    path.parent.rmdir()  # тека версії, якщо порожня
                except OSError:
                    pass
            except OSError as exc:
                problems.append(f"{file.name}: {exc}")
                failed = True
        if failed:
            continue
        file.removed_at, file.removed_by_id = now, getattr(user, "id", None)
        _event(db, file, user, "remove", "правило зберігання", now)
        removed += 1
    return removed, problems
