"""Обладнання, етап Ф3: сховища й архів файлів (`app/services/equipment_files.py`).

Що стережемо (EQUIPMENT_BRIEF.md §2, §5, §7, §10):
* шлях сховища зберігається лише після проби запису; основне — одне;
* файл пишеться через `.kmill-part` + sha256 і «захищений» лише коли звірено
  в ОБОХ сховищах; до того — «копіюється»;
* недоступне дзеркало нічого не губить: копія чекає й доганяє;
* псування копії ловить звірка; скачування бере звірену копію;
* вхідна тека: «ще пишеться» не береться; після звірки джерело зникає;
* правило зберігання нічого не робить саме, не чіпає «перед оновленням»;
* перерване копіювання не лишає `.kmill-part`;
* ліцензії — окремий рівень і лише з довіреної адреси; скачування — в журнал.
"""

from __future__ import annotations

import hashlib
import io
import os
import time
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from app.models import Equipment, EquipmentFile, EquipmentFileEvent, FileReplica, StorageTarget
from app.services import equipment as eqs
from app.services import equipment_files as eqf
from tests.test_equipment import (  # noqa: F401 — фікстури й помічники Ф1
    ADMIN, OPER, _grant, _journal_in_tmp, _login, _user, app_db,
)

NOW = datetime(2026, 12, 1, 15, 0)


def _eq(db, name="250i-Sec"):
    e = Equipment(kind="mill", name=name, created_at=NOW)
    db.add(e)
    db.flush()
    return e


def _two_storages(db, tmp_path, user=None):
    main = eqf.save_storage(db, storage=None, name="ПК", path=str(tmp_path / "pc"), role="primary", user=user)
    mirror = eqf.save_storage(db, storage=None, name="NAS", path=str(tmp_path / "nas"), role="mirror", user=user)
    db.commit()
    return main, mirror


def _upload(db, eq, data=b"params-v1", name="params.ini", category="params", **over):
    file = eqf.store_upload(db, eq, name=name, category=category, note=over.pop("note", ""),
                            before_update=over.pop("before_update", False), stream=io.BytesIO(data),
                            user=over.pop("user", None), now=over.pop("now", NOW))
    db.commit()
    return file


def _states(db, file):
    return {r.storage_id: r.state for r in db.scalars(select(FileReplica).where(FileReplica.file_id == file.id))}


# ── Сховища ─────────────────────────────────────────────────────────────────


def test_storage_saved_only_after_write_probe(db_session, tmp_path):
    db = db_session
    with pytest.raises(eqf.FileError, match="порожній"):
        eqf.save_storage(db, storage=None, name="NAS", path="  ", role="mirror", user=None)
    with pytest.raises(eqf.FileError, match="повний шлях"):
        eqf.save_storage(db, storage=None, name="NAS", path="relative\\dir", role="mirror", user=None)
    blocker = tmp_path / "file-not-dir"
    blocker.write_text("x", encoding="utf-8")
    with pytest.raises(eqf.FileError, match="не пишеться"):
        eqf.save_storage(db, storage=None, name="NAS", path=str(blocker), role="mirror", user=None)
    assert db.scalars(select(StorageTarget)).all() == []

    main, _mirror = _two_storages(db, tmp_path)
    assert main.last_probe_ok and (tmp_path / "pc" / eqs.ROOT_FOLDER).is_dir()
    with pytest.raises(eqf.FileError, match="Основне сховище вже є"):
        eqf.save_storage(db, storage=None, name="ПК-2", path=str(tmp_path / "pc2"), role="primary", user=None)


def test_upload_without_storages_is_refused(db_session):
    db = db_session
    eq = _eq(db)
    with pytest.raises(eqf.FileError, match="Сховища ще не задано"):
        _upload(db, eq)


# ── Шлях файлу: основне → дзеркало → «захищено» ────────────────────────────


def test_upload_then_mirror_copy_makes_it_protected(db_session, tmp_path):
    db = db_session
    eq = _eq(db)
    main, mirror = _two_storages(db, tmp_path)
    data = b"calibration " * 1000
    file = _upload(db, eq, data=data, before_update=True, note="SmartControl 2.4")
    assert file.sha256 == hashlib.sha256(data).hexdigest() and file.size == len(data)
    primary_copy = eqf.abs_path(main, file)
    assert primary_copy.read_bytes() == data
    assert "Параметри й калібрування" in file.rel_path and "перед оновленням" in file.rel_path
    assert not list(primary_copy.parent.glob("*.kmill-part"))
    assert _states(db, file) == {main.id: "ok", mirror.id: "copying"}
    assert eqf.file_views(db, eq.id, with_licenses=True)[0].protected is False, "одна копія — ще не захищено"

    stats = eqf.replicate_once(db, NOW)
    assert stats["copied"] == 1
    assert eqf.abs_path(mirror, file).read_bytes() == data
    assert _states(db, file) == {main.id: "ok", mirror.id: "ok"}
    assert eqf.file_views(db, eq.id, with_licenses=True)[0].protected is True


def test_unreachable_mirror_waits_and_catches_up(db_session, tmp_path):
    db = db_session
    eq = _eq(db)
    main, mirror = _two_storages(db, tmp_path)
    (tmp_path / "nas").rename(tmp_path / "nas-away")          # шару відключили
    file = _upload(db, eq)
    eqf.replicate_once(db, NOW)
    assert _states(db, file)[mirror.id] == "unreachable"
    assert eqf.abs_path(main, file).exists(), "основна копія на місці — нічого не втрачено"
    (tmp_path / "nas-away").rename(tmp_path / "nas")          # повернули
    eqf.replicate_once(db, NOW)
    assert _states(db, file) == {main.id: "ok", mirror.id: "ok"}


def test_corrupted_copy_is_caught_and_download_uses_the_good_one(db_session, tmp_path):
    db = db_session
    eq = _eq(db)
    main, mirror = _two_storages(db, tmp_path)
    file = _upload(db, eq, data=b"good bytes")
    eqf.replicate_once(db, NOW)
    eqf.abs_path(main, file).write_bytes(b"rotten bytes")     # тихе псування диска
    later = NOW + eqf.VERIFY_EVERY + timedelta(hours=1)
    stats = eqf.replicate_once(db, later)
    assert stats["verified"] == 2
    assert _states(db, file) == {main.id: "mismatch", mirror.id: "ok"}
    assert eqf.download_path(db, file) == eqf.abs_path(mirror, file)
    assert eqf.file_views(db, eq.id, with_licenses=True)[0].protected is False


def test_interrupted_copy_leaves_no_part_file(db_session, tmp_path, monkeypatch):
    db = db_session
    eq = _eq(db)
    _main, mirror = _two_storages(db, tmp_path)
    monkeypatch.setattr(eqf, "CHUNK", 4)
    file = _upload(db, eq, data=b"0123456789" * 10)
    stats = eqf.replicate_once(db, NOW, should_stop=lambda: True)
    assert stats["copied"] == 0
    target = eqf.abs_path(mirror, file)
    assert not target.exists() and not list((tmp_path / "nas").rglob("*.kmill-part"))
    assert _states(db, file)[mirror.id] == "copying"


def test_new_mirror_backfills_existing_files(db_session, tmp_path):
    db = db_session
    eq = _eq(db)
    main = eqf.save_storage(db, storage=None, name="ПК", path=str(tmp_path / "pc"), role="primary", user=None)
    db.commit()
    file = _upload(db, eq)
    mirror = eqf.save_storage(db, storage=None, name="NAS", path=str(tmp_path / "nas"), role="mirror", user=None)
    db.commit()
    eqf.replicate_once(db, NOW)
    assert _states(db, file) == {main.id: "ok", mirror.id: "ok"}


# ── Вхідна тека ─────────────────────────────────────────────────────────────


def test_inbox_file_is_moved_after_hash_check(db_session, tmp_path):
    db = db_session
    eq = _eq(db)
    main, mirror = _two_storages(db, tmp_path)
    inbox = tmp_path / "inbox"
    ok, _ = eqf.probe_inbox(str(inbox))
    assert ok
    db.commit()
    from app.settings_store import set_setting
    set_setting(db, eqf.INBOX_KEY, str(inbox))
    db.commit()
    image = inbox / "250i-Sec-OS.vhdx"
    image.write_bytes(b"disk image" * 500)
    fresh = inbox / "still-writing.vhdx"
    fresh.write_bytes(b"x")
    old = time.time() - 3600
    os.utime(image, (old, old))

    items = {i.name: i for i in eqf.inbox_items(db)}
    assert items["250i-Sec-OS.vhdx"].stable and not items["still-writing.vhdx"].stable
    with pytest.raises(eqf.FileError, match="ще пишеться"):
        eqf.register_inbox(db, eq, item_name="still-writing.vhdx", category="os_image", note="",
                           before_update=False, user=None)
    with pytest.raises(eqf.FileError, match="немає"):
        eqf.register_inbox(db, eq, item_name="..\\secret.txt", category="os_image", note="",
                           before_update=False, user=None)
    file = eqf.register_inbox(db, eq, item_name="250i-Sec-OS.vhdx", category="os_image", note="",
                              before_update=False, user=None)
    db.commit()
    assert eqf.inbox_items(db)[0].taken or any(i.taken for i in eqf.inbox_items(db))

    stats = eqf.replicate_once(db, NOW)
    db.refresh(file)
    assert stats["ingested"] == 1 and stats["copied"] == 1
    assert file.sha256 == hashlib.sha256(b"disk image" * 500).hexdigest() and file.ingest_from == ""
    assert not image.exists(), "джерело прибрано лише після звірки"
    assert _states(db, file) == {main.id: "ok", mirror.id: "ok"}


# ── Правило зберігання ──────────────────────────────────────────────────────


def test_retention_only_by_button_and_keeps_before_update(db_session, tmp_path):
    db = db_session
    eq = _eq(db)
    main, mirror = _two_storages(db, tmp_path)
    files = [
        _upload(db, eq, data=f"v{i}".encode(), name=f"p{i}.ini", before_update=(i == 0),
                now=NOW + timedelta(minutes=i))
        for i in range(6)
    ]
    eqf.replicate_once(db, NOW)
    preview = {f.id for f in eqf.retention_preview(db)}
    # Найновіші 3 (5, 4, 3) лишаються; 0 — «перед оновленням»; прибрати 1 і 2.
    assert preview == {files[1].id, files[2].id}
    assert all(eqf.abs_path(s, f).exists() for f in files for s in (main, mirror)), "саме — нічого не зникло"

    removed, problems = eqf.apply_retention(db, [files[1].id, files[2].id, files[5].id], None)
    db.commit()
    assert removed == 2 and problems == []
    for f in (files[1], files[2]):
        db.refresh(f)
        assert f.removed_at is not None
        assert not eqf.abs_path(main, f).exists() and not eqf.abs_path(mirror, f).exists()
    db.refresh(files[5])
    assert files[5].removed_at is None, "id поза переліком правила не прибирається"


def test_journal_duplicate_goes_into_every_storage(db_session, tmp_path):
    db = db_session
    eq = _eq(db)
    _two_storages(db, tmp_path)
    result = eqs.export_journal(db, eq)
    assert result.ok
    for root in ("pc", "nas"):
        assert list((tmp_path / root / eqs.ROOT_FOLDER).rglob("journal.json"))


# ── HTTP: рівні «Файли» й «Ліцензії» ───────────────────────────────────────


def _setup_storages(session_factory, tmp_path):
    with session_factory() as db:
        eqs.ensure_passports(db)
        _two_storages(db, tmp_path)
        return db.scalars(select(Equipment)).first().id


def test_files_level_uploads_but_licenses_need_their_own_level(app_db, tmp_path):  # noqa: F811
    app, session_factory = app_db
    eq_id = _setup_storages(session_factory, tmp_path)
    hx = {"HX-Request": "true"}
    client = _login(app, OPER)

    _grant(session_factory, eqs.WRITE)
    status, _, _ = client.post_multipart(f"/equipment/{eq_id}/files", {"category": "params"},
                                         {"upload": ("p.ini", b"x")}, headers=hx)
    assert status == 403, "«Записи» файлів не додають"

    _grant(session_factory, eqs.FILES)
    status, _, html = client.post_multipart(f"/equipment/{eq_id}/files", {"category": "params", "note": "v1"},
                                            {"upload": ("params.ini", b"param-bytes")}, headers=hx)
    assert status == 200 and "params.ini" in html
    status, _, _ = client.post_multipart(f"/equipment/{eq_id}/files", {"category": "licenses"},
                                         {"upload": ("key.lic", b"secret")}, headers=hx)
    assert status == 403
    with session_factory() as db:
        params = db.scalars(select(EquipmentFile)).one()
    status, headers, _ = client.get(f"/equipment/files/{params.id}/download")
    assert status == 200

    _grant(session_factory, eqs.LICENSES)
    status, _, _ = client.post_multipart(f"/equipment/{eq_id}/files", {"category": "licenses"},
                                         {"upload": ("key.lic", b"secret")}, headers=hx)
    assert status == 200
    with session_factory() as db:
        lic = db.scalars(select(EquipmentFile).where(EquipmentFile.category == "licenses")).one()

    _grant(session_factory, eqs.FILES)
    status, _, html = client.get(f"/equipment/{eq_id}?tab=files")
    assert "key.lic" not in html, "ліцензії не видно без рівня «Ліцензії»"
    status, _, _ = client.get(f"/equipment/files/{lic.id}/download")
    assert status == 403

    _grant(session_factory, eqs.LICENSES)
    status, _, _ = client.get(f"/equipment/files/{lic.id}/download")
    assert status == 200
    with session_factory() as db:
        events = db.scalars(select(EquipmentFileEvent).where(EquipmentFileEvent.file_id == lic.id,
                                                             EquipmentFileEvent.action == "download")).all()
        assert len(events) == 1, "кожне скачування ліцензії — у журнал"


def test_licenses_are_refused_from_an_untrusted_address(app_db, tmp_path, monkeypatch):  # noqa: F811
    """Людина з рівнем «Ліцензії», але адреса недовірена: ліцензію не віддаємо,
    звичайний файл — так (гейт саме ліцензійний, а не загальний)."""
    from app.services import network_access

    app, session_factory = app_db
    eq_id = _setup_storages(session_factory, tmp_path)
    with session_factory() as db:
        eq = db.get(Equipment, eq_id)
        lic = eqf.store_upload(db, eq, name="key.lic", category="licenses", note="", before_update=False,
                               stream=io.BytesIO(b"secret"), user=None)
        doc = eqf.store_upload(db, eq, name="manual.pdf", category="docs", note="", before_update=False,
                               stream=io.BytesIO(b"pdf"), user=None)
        db.commit()
        lic_id, doc_id = lic.id, doc.id
    _grant(session_factory, eqs.LICENSES)
    client = _login(app, OPER)
    monkeypatch.setattr(network_access, "is_trusted_request", lambda request, db: False)
    status, _, _ = client.get(f"/equipment/files/{doc_id}/download")
    assert status == 200
    status, _, _ = client.get(f"/equipment/files/{lic_id}/download")
    assert status == 403
    with session_factory() as db:
        assert not db.scalars(select(EquipmentFileEvent).where(EquipmentFileEvent.file_id == lic_id,
                                                               EquipmentFileEvent.action == "download")).all()


def test_storage_paths_only_for_kuubmill_admin(app_db, tmp_path):  # noqa: F811
    app, session_factory = app_db
    hx = {"HX-Request": "true"}
    _grant(session_factory, eqs.ADMIN)
    client = _login(app, OPER)
    status, _, _ = client.post("/equipment/storage", {"name": "NAS", "path": str(tmp_path / "nas"),
                                                      "role": "mirror"}, headers=hx)
    assert status == 403, "адмін розділу не змінює шляхи сховищ"
    admin = _login(app, ADMIN)
    status, _, html = admin.post("/equipment/storage", {"name": "NAS", "path": str(tmp_path / "nas"),
                                                        "role": "mirror"}, headers=hx)
    assert status == 200
    with session_factory() as db:
        assert db.scalars(select(StorageTarget)).one().path == str(tmp_path / "nas")


def test_swapped_or_emptied_mirror_is_not_written_until_admin_rechecks(db_session, tmp_path):
    """Шару відключили, а на її місці порожня тека (знайдено вживу 01.12.26):
    фонова проба тек не створює, копії не вважаються звіреними, нічого не
    пишеться, доки адмін не натисне «Перевірити»."""
    import shutil

    db = db_session
    eq = _eq(db)
    main, mirror = _two_storages(db, tmp_path)
    file = _upload(db, eq)
    eqf.replicate_once(db, NOW)
    assert _states(db, file)[mirror.id] == "ok"

    shutil.rmtree(tmp_path / "nas")
    eqf.refresh_storages(db, NOW)
    assert not (tmp_path / "nas").exists(), "фонова проба не створює теку"
    (tmp_path / "nas").mkdir()                                # порожня «інша» тека
    eqf.refresh_storages(db, NOW)
    db.commit()
    assert mirror.last_probe_ok is False and "позначки" in mirror.last_probe_detail
    assert _states(db, file)[mirror.id] == "missing"
    eqf.replicate_once(db, NOW)
    assert not list((tmp_path / "nas").rglob("*.ini")), "без позначки нічого не пишемо"

    assert eqf.recheck_storage(mirror, NOW, repair=True)      # дія адміна
    db.commit()
    eqf.replicate_once(db, NOW)
    assert _states(db, file) == {main.id: "ok", mirror.id: "ok"}
