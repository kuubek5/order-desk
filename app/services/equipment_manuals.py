"""Посібники виробника для «Обладнання» (власник 02.12.26).

«Мануали розібрати, які до яких станків відносяться, і прикріпити до верстата
відповідного; дати можливість додати мануал; зручний режим перегляду PDF.»

* **Файл** — `EquipmentFile` без обладнання (категорія «manuals»): ОДИН на всі
  верстати моделі, у тих самих сховищах Ф3 (sha256, дзеркало, звірка).
* **Прив'язка — за моделлю**, а не до кожного верстата: ключ портрета верстата
  з Налаштувань (`machines.machine_model_key` — 150i / 250i / 250i-dry / 350i /
  350i-loader) плюс покоління ПЗ (`software`). Покоління верстата KuubMill не
  вгадує: воно відоме з автокопії агентом (`EquipmentAgentCopy.system`, профіль
  за справжніми теками на диску). Невідоме покоління фільтром не відсіюється.
  Так посібники 250i для старого RemiCORE не йдуть на 250i PRO+ Sec і Tolik
  (SmartControl) — рішення власника «Sec/Tolik — жодного».
* **Доступ:** посібник оператора, калібрування, мережа — кожен, хто бачить
  обладнання; сервісний (SH, для сервісу й дилерів) — рівень «Файли» (власник).
* **Мова:** лише англійські (власник) — німецькі при розборі пропускаються.
* **Перегляд** — вбудований переглядач PDF браузера (без CDN, цех без
  інтернету), сторінка `#page=N`: пункт регламенту веде на свою сторінку.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import PurePosixPath
from typing import Any, BinaryIO, Iterable, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Equipment, EquipmentAgentCopy, EquipmentFile, EquipmentManual, FileReplica, Machine
from app.services import equipment as eqs
from app.services import equipment_files as eqf

KINDS: dict[str, str] = {
    "operator": "Посібник оператора (OM)",
    "service": "Сервісний посібник (SH)",
    "calibration": "Калібрування",
    "network": "Мережа й CAM-ПК",
    "other": "Інше",
}
SERVICE = "service"
SOFTWARES: dict[str, str] = {
    "": "будь-яке ПЗ",
    "remicore": "RemiCORE (старе ПЗ)",
    "smartcontrol": "SmartControl (нове ПЗ)",
}
LANGUAGES: dict[str, str] = {"en": "EN", "de": "DE", "uk": "UK"}
LIBRARY_FOLDER = "Посібники виробника"
_PAGE_REF = re.compile(r"\(OM\), с\. (\d+)")


class ManualError(ValueError):
    """Текст для людини."""


def model_choices() -> list[tuple[str, str]]:
    from app.services.machines import MACHINE_MODELS

    return list(MACHINE_MODELS)


def _model_keys() -> set[str]:
    return {key for key, _ in model_choices()}


def models_of(manual: EquipmentManual) -> list[str]:
    return [m for m in (manual.models or "").split(",") if m]


def can_see(manual: EquipmentManual, level: str) -> bool:
    need = eqs.FILES if manual.kind == SERVICE else eqs.VIEW
    return eqs.allows(level, need)


# ── Верстат: модель і покоління ПЗ ──────────────────────────────────────────


def machine_profile(db: Session, eq: Equipment) -> tuple[str, str]:
    """(ключ моделі, покоління ПЗ) обладнання; ("", "") — не верстат."""
    from app.services.machines import machine_model_key

    machine = db.get(Machine, eq.machine_id) if eq.machine_id else None
    if machine is None:
        return "", ""
    key = machine_model_key(machine.name, getattr(machine, "portrait_model", "") or "")
    copy = db.scalar(select(EquipmentAgentCopy).where(EquipmentAgentCopy.equipment_id == eq.id))
    return key, (copy.system if copy is not None else "") or ""


def fits(manual: EquipmentManual, model: str, software: str) -> bool:
    if not model or model not in models_of(manual):
        return False
    return not manual.software or not software or manual.software == software


@dataclass
class ManualView:
    manual: EquipmentManual
    file: EquipmentFile
    ready: bool          # є звірена копія — можна відкрити
    protected: bool      # обидві копії звірені


def _views(db: Session, manuals: Iterable[EquipmentManual]) -> list[ManualView]:
    manuals = list(manuals)
    if not manuals:
        return []
    ids = [m.file_id for m in manuals]
    files = {f.id: f for f in db.scalars(select(EquipmentFile).where(EquipmentFile.id.in_(ids)))}
    reps = {(r.file_id, r.storage_id): r.state
            for r in db.scalars(select(FileReplica).where(FileReplica.file_id.in_(ids)))}
    targets = eqf.storages(db)
    out = []
    for m in manuals:
        f = files.get(m.file_id)
        if f is None or f.removed_at is not None:
            continue
        states = [reps.get((f.id, s.id), "copying") for s in targets]
        out.append(ManualView(m, f, ready="ok" in states,
                              protected=len(states) >= 2 and all(s == "ok" for s in states)))
    return out


def _ordered(db: Session) -> list[EquipmentManual]:
    order = {k: i for i, k in enumerate(KINDS)}
    rows = list(db.scalars(select(EquipmentManual)))
    return sorted(rows, key=lambda m: (order.get(m.kind, 99), m.title.lower(), m.id))


def manuals_for(db: Session, eq: Equipment, level: str) -> list[ManualView]:
    model, software = machine_profile(db, eq)
    return _views(db, (m for m in _ordered(db) if fits(m, model, software) and can_see(m, level)))


def library(db: Session, level: str) -> list[ManualView]:
    return _views(db, (m for m in _ordered(db) if can_see(m, level)))


def manual(db: Session, manual_id: int) -> Optional[tuple[EquipmentManual, EquipmentFile]]:
    m = db.get(EquipmentManual, manual_id)
    if m is None:
        return None
    f = db.get(EquipmentFile, m.file_id)
    if f is None or f.removed_at is not None:
        return None
    return m, f


def pdf_page(manual: EquipmentManual, printed: int) -> int:
    """Друкований номер → сторінка у PDF (з урахуванням зсуву посібника)."""
    return max(printed + (manual.page_offset or 0), 1)


def page_of(instruction: str) -> Optional[int]:
    """Номер сторінки посібника оператора з опису пункту («… (OM), с. 140»)."""
    match = _PAGE_REF.search(instruction or "")
    return int(match.group(1)) if match else None


def page_link(db: Session, eq: Equipment, instruction: str, level: str) -> Optional[str]:
    """«Посібник оператора 350i (OM), с. 140» в описі пункту регламенту → адреса
    перегляду посібника оператора цього верстата на сторінці 140."""
    match = _PAGE_REF.search(instruction or "")
    if match is None:
        return None
    found = next((v for v in manuals_for(db, eq, level) if v.manual.kind == "operator" and v.ready), None)
    if found is None:
        return None
    return f"/equipment/manuals/{found.manual.id}?page={int(match.group(1))}"


# ── Опис посібника ──────────────────────────────────────────────────────────


@dataclass
class Meta:
    title: str
    models: list[str]
    software: str = ""
    kind: str = "operator"
    language: str = "en"
    edition: str = ""
    page_offset: int = 0


def clean_meta(raw: dict[str, Any]) -> Meta:
    """Поля форми → опис; помилка — текстом для людини."""
    title = str(raw.get("title") or "").strip()[:200]
    if not title:
        raise ManualError("Вкажіть назву посібника.")
    models = raw.get("models") or []
    if isinstance(models, str):
        models = [m for m in models.split(",") if m]
    models = [m for m in dict.fromkeys(models) if m in _model_keys()]
    if not models:
        raise ManualError("Оберіть хоч одну модель верстата.")
    kind = str(raw.get("kind") or "")
    if kind not in KINDS:
        raise ManualError("Оберіть тип посібника.")
    software = str(raw.get("software") or "")
    if software not in SOFTWARES:
        raise ManualError("Невідоме покоління ПЗ.")
    language = str(raw.get("language") or "en")
    if language not in LANGUAGES:
        raise ManualError("Невідома мова.")
    edition = str(raw.get("edition") or "").strip()[:40]
    try:
        offset = int(str(raw.get("page_offset") or "0").strip() or 0)
    except ValueError:
        raise ManualError("Зсув сторінок — ціле число.") from None
    if not -50 <= offset <= 200:
        raise ManualError("Зсув сторінок — від −50 до 200.")
    return Meta(title, models, software, kind, language, edition, offset)


def _folder(meta: Meta) -> PurePosixPath:
    return PurePosixPath(eqs.ROOT_FOLDER, LIBRARY_FOLDER, eqf._safe(meta.models[0], 40))


def _apply(m: EquipmentManual, meta: Meta) -> None:
    m.title, m.models, m.software = meta.title, ",".join(meta.models), meta.software
    m.kind, m.language, m.edition = meta.kind, meta.language, meta.edition
    m.page_offset = meta.page_offset


def add_upload(db: Session, *, name: str, stream: BinaryIO, meta: Meta, user: Any,
               now: Optional[datetime] = None) -> EquipmentManual:
    now = now or datetime.now()
    if not (name or "").lower().endswith(".pdf"):
        raise ManualError("Посібник — файл PDF.")
    try:
        file = eqf.store_upload(db, None, name=name, category=eqf.MANUALS, note=meta.title, before_update=False,
                                stream=stream, user=user, now=now, folder=_folder(meta))
    except eqf.FileError as exc:
        raise ManualError(str(exc)) from None
    twin = _same_sha(db, file)
    if twin is not None:
        main = eqf.primary(db)
        if main is not None:   # щойно записане — прибрати, у базі його не буде (rollback)
            eqf.abs_path(main, file).unlink(missing_ok=True)
        raise ManualError(f"Такий файл уже є: «{twin.title}».")
    m = EquipmentManual(file_id=file.id, created_at=now, created_by_id=getattr(user, "id", None))
    _apply(m, meta)
    db.add(m)
    db.flush()
    return m


def _same_sha(db: Session, file: EquipmentFile) -> Optional[EquipmentManual]:
    if not file.sha256:
        return None
    for other in db.scalars(select(EquipmentFile).where(
            EquipmentFile.category == eqf.MANUALS, EquipmentFile.sha256 == file.sha256,
            EquipmentFile.id != file.id, EquipmentFile.removed_at.is_(None))):
        twin = db.scalar(select(EquipmentManual).where(EquipmentManual.file_id == other.id))
        if twin is not None:
            return twin
    return None


def update(db: Session, m: EquipmentManual, meta: Meta, now: Optional[datetime] = None) -> None:
    _apply(m, meta)
    m.updated_at = now or datetime.now()
    db.flush()


def remove(db: Session, m: EquipmentManual, user: Any, now: Optional[datetime] = None) -> None:
    """Прибрати з бібліотеки: файл позначається прибраним (лишається в сховищах)."""
    now = now or datetime.now()
    f = db.get(EquipmentFile, m.file_id)
    if f is not None and f.removed_at is None:
        f.removed_at, f.removed_by_id = now, getattr(user, "id", None)
        eqf._event(db, f, user, "remove", "посібник прибрано з бібліотеки", now)
    db.delete(m)
    db.flush()


# ── Розбір вхідної теки ─────────────────────────────────────────────────────

_GERMAN = ("handbuch", "netzwerk", "verbindung", "anleitung", "bedienung")
_EDITION_MMYY = re.compile(r"(?<!\d)(0[1-9]|1[0-2])(\d{2})(?!\d)")
_DATE_YYMMDD = re.compile(r"^(\d{2})(0[1-9]|1[0-2])(\d{2})_")


def _guess_models(rel: str) -> tuple[list[str], str]:
    """Модель за текою (150i / 250 / 350) або назвою; ([], "") — не знаю."""
    low = rel.lower().replace("\\", "/")
    top = low.split("/", 1)[0] if "/" in low else ""
    name = low.rsplit("/", 1)[-1]
    for probe in (top, name):
        if re.search(r"(?<!\d)150i?(?!\d)", probe):
            return ["150i"], ""
        if re.search(r"(?<!\d)250i?(?!\d)", probe):
            # Посібники 250i у цеху — для старого ПЗ; Sec/Tolik (SmartControl) — ні.
            return ["250i", "250i-dry"], "remicore"
        if re.search(r"(?<!\d)350i?(?!\d)", probe):
            return ["350i", "350i-loader"], ""
    return [], ""


def _guess_kind(name: str) -> str:
    low = name.lower()
    if low.startswith("om ") or "operating manual" in low:
        return "operator"
    if low.startswith("sh ") or "servicehandbuch" in low or "service handbook" in low:
        return SERVICE
    if "calibration" in low or "reference switch" in low:
        return "calibration"
    if "network" in low or "netzwerk" in low:
        return "network"
    return "other"


def _guess_edition(name: str) -> str:
    stem = name.rsplit(".", 1)[0]
    date = _DATE_YYMMDD.match(stem)
    if date:
        return f"{date.group(2)}/20{date.group(1)}"
    found = _EDITION_MMYY.findall(stem)
    if found:
        mm, yy = found[-1]
        return f"{mm}/20{yy}"
    return ""


def _title(name: str) -> str:
    stem = _DATE_YYMMDD.sub("", name.rsplit(".", 1)[0])
    return re.sub(r"\s+", " ", stem.replace("_", " ")).strip()[:200]


@dataclass
class Candidate:
    item: str                    # назва у вхідній теці (через «/» з підтекою)
    size: int
    meta: Meta
    skip: str = ""               # причина пропуску; порожньо — пропонуємо взяти
    note: list[str] = field(default_factory=list)


def _sha(path: Any) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(eqf.CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def import_candidates(db: Session, now: Optional[datetime] = None) -> list[Candidate]:
    """Що є у вхідній теці (з підтеками) і що з цим зробити — ПРОПОЗИЦІЯ:
    модель, тип, мова, редакція з теки й назви; дублі (той самий вміст) і
    німецькі — пропуск. Рішення за людиною: нічого не реєструється."""
    root = eqf.inbox_root(db)
    if root is None:
        return []
    items = eqf.inbox_items(db, now, nested=True)
    out: list[Candidate] = []
    for item in sorted(items, key=lambda i: i.name.lower()):
        name = item.name.rsplit("/", 1)[-1]
        models, software = _guess_models(item.name)
        lang = "de" if any(w in name.lower() for w in _GERMAN) else "en"
        meta = Meta(_title(name), models, software, _guess_kind(name), lang, _guess_edition(name))
        cand = Candidate(item.name, item.size, meta)
        if not name.lower().endswith(".pdf"):
            cand.skip = "не PDF (програма калібрування чи інше) — не посібник"
        elif item.taken:
            cand.skip = "уже прийнято — переноситься"
        elif not item.stable:
            cand.skip = "ще копіюється — спробуйте за хвилину"
        elif lang != "en":
            cand.skip = "німецька — власник обрав лише англійські"
        elif not models:
            cand.note.append("модель не впізнано — оберіть")
        out.append(cand)
    _mark_duplicates(db, root, out)
    return out


def _mark_duplicates(db: Session, root: Any, cands: list[Candidate]) -> None:
    """Той самий вміст під різними іменами («OM … 0321» і «Operating Manual … 0321»)
    — береться один. sha рахується лише там, де розмір збігся (дешево)."""
    existing: dict[int, set[str]] = {}
    for f in db.scalars(select(EquipmentFile).where(EquipmentFile.category == eqf.MANUALS,
                                                    EquipmentFile.removed_at.is_(None))):
        if f.size is not None and f.sha256:
            existing.setdefault(f.size, set()).add(f.sha256)
    sizes: dict[int, int] = {}
    for c in cands:
        if not c.skip:
            sizes[c.size] = sizes.get(c.size, 0) + 1
    seen: dict[str, str] = {}
    for c in cands:
        if c.skip or (sizes.get(c.size, 0) < 2 and c.size not in existing):
            continue
        try:
            digest = _sha(root.joinpath(*PurePosixPath(c.item).parts))
        except OSError:
            continue
        if digest in existing.get(c.size, set()):
            c.skip = "такий самий файл уже є в бібліотеці"
        elif digest in seen:
            c.skip = f"той самий файл, що «{seen[digest]}»"
        else:
            seen[digest] = c.item


def register_import(db: Session, item: str, meta: Meta, user: Any,
                    now: Optional[datetime] = None) -> EquipmentManual:
    """Один підтверджений рядок розбору → облік; перенос і копії — воркер Ф3."""
    now = now or datetime.now()
    if not item.lower().endswith(".pdf"):
        raise ManualError("Посібник — файл PDF.")
    try:
        file = eqf.register_inbox(db, None, item_name=item, category=eqf.MANUALS, note=meta.title,
                                  before_update=False, user=user, now=now, folder=_folder(meta), nested=True)
    except eqf.FileError as exc:
        raise ManualError(f"{item}: {exc}") from None
    m = EquipmentManual(file_id=file.id, created_at=now, created_by_id=getattr(user, "id", None))
    _apply(m, meta)
    db.add(m)
    db.flush()
    return m


__all__ = [
    "KINDS", "SOFTWARES", "LANGUAGES", "ManualError", "Meta", "Candidate", "ManualView",
    "model_choices", "models_of", "can_see", "machine_profile", "fits", "manuals_for", "library",
    "manual", "page_link", "clean_meta", "add_upload", "update", "remove", "import_candidates",
    "register_import",
]
