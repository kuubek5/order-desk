"""Обладнання, етап Ф4: автокопія тек програми верстата агентом
(`app/services/equipment_agent_copy.py`, агент — `agent/backup.go`).

Що стережемо (рішення власника 01.12.26):
* теки — рішення людини: лише повні шляхи, порожній перелік = копії немає;
* увімкнути можна лише з теками й агентом; за замовчуванням вимкнено;
* під час фрезерування (і коли стан невідомий) копія НЕ йде;
* архів зберігається лише після звірки: маніфест `complete`, sha256 кожного
  файлу; обірваний чи битий — нічого не лягає, `.kmill-part` не лишається;
* незмінна тека нової версії не плодить; сертифікати — окремо, «Ліцензії»;
* нове лягає в архів Ф3: основне «звірено», дзеркало «копіюється»;
* налаштування — лише адмін KuubMill; «Копіювати зараз» — рівень «адмін».
"""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from app.models import Equipment, EquipmentAgentCopy, EquipmentFile, FileReplica, Machine
from app.services import equipment as eqs
from app.services import equipment_agent_copy as eqac
from app.services import equipment_files as eqf
from tests.test_equipment import (  # noqa: F401 — фікстури й помічники Ф1
    ADMIN, OPER, _grant, _journal_in_tmp, _login, app_db,
)

NOW = datetime(2026, 12, 2, 10, 0)
SEC = r"C:\ProgramData\imes-icore\SmartControl"


class FakeTarget:
    host, port, agent_token, is_agent, machine_id = "10.0.0.1", 8765, "t", True, 1


def _setup(db, tmp_path, *, with_certs=True):
    machine = Machine(name="250i-Sec", host="10.0.0.1", created_at=NOW)
    db.add(machine)
    db.flush()
    eq = Equipment(kind="mill", name="250i-Sec", machine_id=machine.id, created_at=NOW)
    db.add(eq)
    db.flush()
    main = eqf.save_storage(db, storage=None, name="ПК", path=str(tmp_path / "pc"), role="primary", user=None)
    mirror = eqf.save_storage(db, storage=None, name="NAS", path=str(tmp_path / "nas"), role="mirror", user=None)
    db.add(EquipmentAgentCopy(equipment_id=eq.id, folders=SEC, with_certs=with_certs, enabled=False))
    db.commit()
    return eq, main, mirror


def _zip(files: dict[str, bytes], *, complete=True, tamper: str = "", drop_manifest=False) -> bytes:
    """Архів як від агента: файли під `C/…` і маніфест з sha256."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        entries = []
        for path, data in files.items():
            zf.writestr(eqac._zip_name(path), data + (b"!" if path == tamper else b""))
            entries.append({"path": path, "size": len(data), "mtime": "2026-12-01T10:00:00Z",
                            "sha256": hashlib.sha256(data).hexdigest()})
        if not drop_manifest:
            zf.writestr(eqac.MANIFEST, json.dumps({"files": entries, "skipped": [], "complete": complete}))
    return buf.getvalue()


class FakeAgent:
    """Підставний `fetch`: віддає архів за параметрами, як агент."""

    def __init__(self, params: dict[str, bytes], certs: dict[str, bytes] | None = None, **zip_kw):
        self.params, self.certs, self.zip_kw, self.calls = params, certs or {}, zip_kw, []

    def __call__(self, target, query, dest: Path):
        q = dict(query)
        self.calls.append(query)
        body = _zip(self.certs if q.get("only") else self.params, **self.zip_kw)
        return eqf._copy_hashed(io.BytesIO(body), dest)


def _idle(_db, _mid):
    return "idle"


def _files(db, eq):
    return db.scalars(select(EquipmentFile).where(EquipmentFile.equipment_id == eq.id)
                      .order_by(EquipmentFile.id)).all()


@pytest.fixture
def agent_target(monkeypatch):
    monkeypatch.setattr(eqac, "target_for", lambda db, eq: FakeTarget())


# ── Теки ────────────────────────────────────────────────────────────────────


def test_folders_must_be_full_paths_on_the_machine_pc():
    assert eqac.parse_folders(f'  "{SEC}\\"\n\n{SEC.lower()}\n') == [SEC]
    with pytest.raises(eqac.CopyError, match="повний шлях"):
        eqac.parse_folders("ProgramData\\imes-icore")
    with pytest.raises(eqac.CopyError, match="повний шлях"):
        eqac.parse_folders(r"\\nas\share")
    with pytest.raises(eqac.CopyError, match="цілий диск"):
        eqac.parse_folders("C:\\")
    with pytest.raises(eqac.CopyError, match="Забагато"):
        eqac.parse_folders("\n".join(f"C:\\imes-icore\\d{i}" for i in range(21)))


def test_enabling_needs_folders_and_agent_and_is_off_by_default(db_session, tmp_path, agent_target):
    db = db_session
    eq, _main, _mirror = _setup(db, tmp_path)
    assert eqac.config_of(db, eq.id).enabled is False
    with pytest.raises(eqac.CopyError, match="хоч одну теку"):
        eqac.save_config(db, eq, enabled=True, folders_raw="", with_certs=True, interval_days=7, user=None)
    cfg = eqac.save_config(db, eq, enabled=True, folders_raw=SEC, with_certs=False, interval_days=14, user=None)
    assert cfg.enabled and cfg.folders == SEC and cfg.interval_days == 14 and not cfg.with_certs
    with pytest.raises(eqac.CopyError, match="частота"):
        eqac.save_config(db, eq, enabled=False, folders_raw=SEC, with_certs=False, interval_days=3, user=None)


def test_enabling_without_agent_is_refused(db_session, tmp_path):
    db = db_session
    eq, _main, _mirror = _setup(db, tmp_path)
    with pytest.raises(eqac.CopyError, match="немає агента"):
        eqac.save_config(db, eq, enabled=True, folders_raw=SEC, with_certs=True, interval_days=7, user=None)


# ── Не під час фрезерування ─────────────────────────────────────────────────


@pytest.mark.parametrize("state", ["run", "check", "busy", "fault", "off", "wait", None])
def test_no_copy_while_milling_or_when_state_unknown(db_session, tmp_path, agent_target, state):
    db = db_session
    eq, _main, _mirror = _setup(db, tmp_path)
    agent = FakeAgent({SEC + r"\a.ini": b"x=1"})
    result = eqac.copy_now(db, eq, now=NOW, state_of=lambda _db, _mid: state, fetch=agent)
    assert result.state == "wait" and "не під час роботи" in result.note
    assert agent.calls == [] and _files(db, eq) == []
    cfg = eqac.config_of(db, eq.id)
    assert cfg.last_try_at == NOW and cfg.last_ok_at is None


# ── Копія ───────────────────────────────────────────────────────────────────


def test_copy_stores_settings_and_certs_separately_and_replicates(db_session, tmp_path, agent_target):
    db = db_session
    eq, main, mirror = _setup(db, tmp_path)
    agent = FakeAgent({SEC + r"\Server\ParamSet.ini": b"spindle=42", SEC + r"\user.config": b"<x/>"},
                      certs={SEC + r"\cert.pfx": b"KEY"})
    result = eqac.copy_now(db, eq, now=NOW, state_of=_idle, fetch=agent)
    db.commit()
    assert result.state == "ok", result.note
    queries = [dict(q) for q in agent.calls]
    assert queries[0]["skip"] == ".pfx,.der" and queries[1]["only"] == ".pfx,.der"
    files = _files(db, eq)
    assert [(f.category, f.source) for f in files] == [("params", "agent"), ("licenses", "agent")]
    for f in files:
        on_disk = eqf.abs_path(main, f)
        assert on_disk.is_file() and eqf._hash_file(on_disk) == f.sha256
        states = {r.storage_id: r.state for r in db.scalars(select(FileReplica).where(FileReplica.file_id == f.id))}
        assert states == {main.id: "ok", mirror.id: "copying"}
    assert "2 файлів" in files[0].note
    incoming = Path(main.path) / eqs.ROOT_FOLDER / eqac.INCOMING_DIR
    assert not any(incoming.glob("*" + eqf.PART_SUFFIX))
    cfg = eqac.config_of(db, eq.id)
    assert cfg.last_state == "ok" and cfg.last_ok_at == NOW and cfg.last_digest and cfg.last_cert_digest

    # Дзеркало доганяє воркер Ф3 — «захищено» з'являється звичайним шляхом.
    eqf.replicate_once(db, NOW)
    db.commit()
    assert all(r.state == "ok" for r in db.scalars(select(FileReplica)))


def test_unchanged_folders_make_no_new_version_and_changed_do(db_session, tmp_path, agent_target):
    db = db_session
    eq, _main, _mirror = _setup(db, tmp_path, with_certs=False)
    eqac.copy_now(db, eq, now=NOW, state_of=_idle, fetch=FakeAgent({SEC + r"\a.ini": b"x=1"}))
    db.commit()
    again = eqac.copy_now(db, eq, now=NOW + timedelta(days=7), state_of=_idle,
                          fetch=FakeAgent({SEC + r"\a.ini": b"x=1"}))
    db.commit()
    assert again.state == "same" and "без змін" in again.note
    assert len(_files(db, eq)) == 1
    assert eqac.config_of(db, eq.id).last_ok_at == NOW + timedelta(days=7)
    changed = eqac.copy_now(db, eq, now=NOW + timedelta(days=14), state_of=_idle,
                            fetch=FakeAgent({SEC + r"\a.ini": b"x=2"}))
    db.commit()
    assert changed.state == "ok" and len(_files(db, eq)) == 2


@pytest.mark.parametrize("zip_kw, words", [
    ({"complete": False}, "повноту"),
    ({"drop_manifest": True}, "маніфесту"),
    ({"tamper": SEC + r"\a.ini"}, "не збігся"),
])
def test_broken_archive_is_not_stored(db_session, tmp_path, agent_target, zip_kw, words):
    db = db_session
    eq, main, _mirror = _setup(db, tmp_path)
    result = eqac.copy_now(db, eq, now=NOW, state_of=_idle, fetch=FakeAgent({SEC + r"\a.ini": b"x=1"}, **zip_kw))
    db.commit()
    assert result.state == "error" and words in result.note
    assert _files(db, eq) == []
    incoming = Path(main.path) / eqs.ROOT_FOLDER / eqac.INCOMING_DIR
    assert not incoming.exists() or not any(incoming.iterdir())
    assert eqac.config_of(db, eq.id).last_ok_at is None


def test_garbage_instead_of_zip_is_refused(db_session, tmp_path, agent_target):
    db = db_session
    eq, _main, _mirror = _setup(db, tmp_path)

    def fetch(target, query, dest):
        return eqf._copy_hashed(io.BytesIO(b"<html>not a zip</html>"), dest)

    result = eqac.copy_now(db, eq, now=NOW, state_of=_idle, fetch=fetch)
    assert result.state == "error" and "битий" in result.note


def test_connection_cut_mid_stream_is_a_recorded_failure(db_session, tmp_path, agent_target, monkeypatch):
    """Обрив посеред архіву: спроба записана (воркер не смикає верстат щопроходу),
    `.kmill-part` не лишився, файлу немає."""
    db = db_session
    eq, main, _mirror = _setup(db, tmp_path)

    class Raw:
        def __init__(self):
            self.n = 0

        def read(self, size=-1, decode_content=True):
            self.n += 1
            if self.n > 1:
                raise RuntimeError("urllib3 ReadTimeoutError stand-in")
            return b"PK\x03\x04partial"

    class Resp:
        raw = Raw()

        def close(self):
            pass

    monkeypatch.setattr(eqac, "_get", lambda *a, **k: Resp())
    result = eqac.copy_now(db, eq, now=NOW, state_of=_idle)
    db.commit()
    assert result.state == "error" and "обірвався" in result.note
    cfg = eqac.config_of(db, eq.id)
    cfg.enabled = True
    assert cfg.last_try_at == NOW and not eqac.due(cfg, NOW + timedelta(minutes=5))
    assert eqac.due(cfg, NOW + timedelta(minutes=31))
    incoming = Path(main.path) / eqs.ROOT_FOLDER / eqac.INCOMING_DIR
    assert not any(incoming.glob("*" + eqf.PART_SUFFIX)) and _files(db, eq) == []


def test_no_certs_on_machine_stores_only_settings(db_session, tmp_path, agent_target):
    db = db_session
    eq, _main, _mirror = _setup(db, tmp_path)
    result = eqac.copy_now(db, eq, now=NOW, state_of=_idle, fetch=FakeAgent({SEC + r"\a.ini": b"x=1"}, certs={}))
    db.commit()
    assert result.state == "ok" and "сертифікати: файлів немає" in result.note
    assert [f.category for f in _files(db, eq)] == ["params"]


def test_unready_storage_waits_and_agent_errors_are_readable(db_session, tmp_path, agent_target):
    db = db_session
    eq, main, _mirror = _setup(db, tmp_path)
    eqf._marker(main).unlink()
    result = eqac.copy_now(db, eq, now=NOW, state_of=_idle, fetch=FakeAgent({SEC + r"\a.ini": b"x=1"}))
    assert result.state == "wait" and "Основне сховище" in result.note

    class Resp:
        def __init__(self, code, text=""):
            self.status_code, self.text = code, text

    assert "старий" in str(eqac._agent_error(Resp(404)))
    assert "лише теки програми" in str(eqac._agent_error(Resp(403, "поза теками програми верстата: D:\\x")))
    assert "звузьте" in str(eqac._agent_error(Resp(413)))
    assert "призупинено" in str(eqac._agent_error(Resp(503)))


def test_changing_folders_forgets_the_previous_fingerprint(db_session, tmp_path, agent_target):
    db = db_session
    eq, _main, _mirror = _setup(db, tmp_path, with_certs=False)
    eqac.copy_now(db, eq, now=NOW, state_of=_idle, fetch=FakeAgent({SEC + r"\a.ini": b"x=1"}))
    assert eqac.config_of(db, eq.id).last_digest
    eqac.save_config(db, eq, enabled=False, folders_raw=SEC + "\n" + SEC + r"\Lib", with_certs=False,
                     interval_days=7, user=None)
    assert eqac.config_of(db, eq.id).last_digest == ""


def test_schedule_takes_only_enabled_due_and_not_just_tried():
    cfg = EquipmentAgentCopy(equipment_id=1, enabled=False, folders=SEC, interval_days=7)
    assert not eqac.due(cfg, NOW)
    cfg.enabled = True
    assert eqac.due(cfg, NOW)
    cfg.last_ok_at = NOW - timedelta(days=6)
    assert not eqac.due(cfg, NOW)
    cfg.last_ok_at = NOW - timedelta(days=7)
    cfg.last_try_at = NOW - timedelta(minutes=10)
    assert not eqac.due(cfg, NOW), "щойно пробували (фрезерував) — не смикати щохвилини"
    cfg.last_try_at = NOW - timedelta(hours=1)
    assert eqac.due(cfg, NOW)
    cfg.folders = ""
    assert not eqac.due(cfg, NOW)


def test_running_copy_is_not_started_twice(db_session, tmp_path):
    assert eqac._claim(999)
    try:
        assert eqac.start(lambda: None, 999, None) is False
        assert eqac.run_one(lambda: None, 999, None) is None
    finally:
        eqac._release(999)


# ── Екран ───────────────────────────────────────────────────────────────────


def _sec_id(session_factory):
    with session_factory() as db:
        eqs.ensure_passports(db)
        db.commit()
        eq = db.scalars(select(Equipment).where(Equipment.machine_id.is_not(None))).first()
        return eq.id


def test_settings_only_for_kuubmill_admin_and_run_needs_admin_level(app_db, monkeypatch):  # noqa: F811
    app, session_factory = app_db
    eq_id = _sec_id(session_factory)
    admin = _login(app, ADMIN)
    status, _h, body = admin.get(f"/equipment/{eq_id}/pane?tab=files")
    assert status == 200 and "Автокопія агентом" in body and "Налаштувати" in body

    status, _h, body = admin.post(f"/equipment/{eq_id}/agent-copy", {
        "folders": "relative", "interval_days": "7", "sent": "yes"})
    assert status == 200 and "повний шлях" in body
    monkeypatch.setattr(eqac, "target_for", lambda db, eq: FakeTarget())
    status, _h, body = admin.post(f"/equipment/{eq_id}/agent-copy", {
        "folders": SEC, "interval_days": "7", "with_certs": "yes", "enabled": "yes", "sent": "yes"})
    assert status == 200 and SEC in body and "увімкнено" in body

    _grant(session_factory, eqs.ADMIN)
    oper = _login(app, OPER)
    status, _h, body = oper.get(f"/equipment/{eq_id}/pane?tab=files")
    assert "Копіювати зараз" in body and "Налаштувати" not in body
    status, _h, _b = oper.post(f"/equipment/{eq_id}/agent-copy", {"folders": "C:\\x", "interval_days": "7"})
    assert status == 403
    with session_factory() as db:
        assert eqac.config_of(db, eq_id).folders == SEC

    started = []
    monkeypatch.setattr(eqac, "start", lambda factory, eid, uid: started.append((eid, uid)) or True)
    status, _h, _b = oper.post(f"/equipment/{eq_id}/agent-copy/run", {})
    assert status == 200 and started and started[0][0] == eq_id

    _grant(session_factory, eqs.FILES)
    status, _h, _b = _login(app, OPER).post(f"/equipment/{eq_id}/agent-copy/run", {})
    assert status == 403


def test_block_hands_back_the_whole_pane_when_copy_finished(app_db):  # noqa: F811
    app, session_factory = app_db
    eq_id = _sec_id(session_factory)
    with session_factory() as db:
        db.add(EquipmentAgentCopy(equipment_id=eq_id, folders=SEC, last_state="ok",
                                  last_note="теки: 3 файлів — нова версія.", last_try_at=NOW, last_ok_at=NOW))
        db.commit()
    admin = _login(app, ADMIN)
    status, headers, body = admin.get(f"/equipment/{eq_id}/agent-copy?was=1")
    assert status == 200 and headers.get("hx-retarget") == "#eqp-pane"
    assert "Файли й копії" in body
    status, headers, body = admin.get(f"/equipment/{eq_id}/agent-copy")
    assert status == 200 and "hx-retarget" not in headers and "eqp-agent-copy" in body
