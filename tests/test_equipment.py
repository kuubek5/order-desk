"""Обладнання, етап Ф1 (`app/services/equipment.py`, `app/routers/equipment.py`).

Що стережемо (EQUIPMENT_BRIEF.md §2, §7, §11):
* журнал лише дописується — правка = нова версія, стара не змінюється;
  видалення = позначка з причиною, рядок лишається;
* доступ поіменно: не вписаний — розділу немає; перегляд не пише; записи не
  видаляють; адмін KuubMill — завжди адмін розділу;
* паспорти з наявних `Machine`/`Furnace` створюються самі, SISMA — SLM, і
  «не ведемо облік» не воскресає;
* дубль журналу (journal.json + CSV) лягає в теку, і його збій запис не валить.

`equipment.DATA_DIR` — власне ім'я модуля, тож патчимо саме його (підміна
`app.config.DATA_DIR` була б тихим no-op, CLAUDE.md §14).
"""

from __future__ import annotations

import json
from datetime import datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.auth import hash_password
from app.db import Base
from app.models import Equipment, Furnace, Machine, MaintenanceEntry, User
from app.services import equipment as eqs
from tests.asgi_client import MiniClient

ADMIN = ("eqadmin", "Eq-Adm1n-pass")
OPER = ("eqoper", "Eq-0per-pass")


@pytest.fixture(autouse=True)
def _journal_in_tmp(monkeypatch, tmp_path):
    monkeypatch.setattr(eqs, "DATA_DIR", tmp_path)
    yield


def _user(db, name="Оператор", role="оператор"):
    u = User(username=f"u{datetime.now().timestamp()}{name}", password_hash="x", full_name=name, role=role)
    db.add(u)
    db.flush()
    return u


def _eq(db, kind="mill", name="250i-Sec"):
    e = Equipment(kind=kind, name=name, created_at=datetime.now())
    db.add(e)
    db.flush()
    return e


def _data(eq, **over):
    form = {"kind": "repair", "title": "Датчик", "description": "замінено",
            "started_at": "2026-11-27T14:20", "downtime_h": "4", "downtime_m": "10",
            "parts": "датчик TLS-2 × 1\nмастило"}
    form.update(over)
    return eqs.entry_input(form, eq)


# ── Журнал: правка = нова версія, видалення = позначка ──────────────────────


def test_edit_creates_new_version_and_keeps_old_intact(db_session):
    db = db_session
    user = _user(db)
    eq = _eq(db)
    first = eqs.add_entry(db, eq, _data(eq), user)
    db.commit()
    assert first.root_id == first.id
    assert first.downtime_min == 250
    assert eqs.parts_of(first) == [{"name": "датчик TLS-2", "qty": 1}, {"name": "мастило", "qty": 1}]

    second = eqs.edit_entry(db, first, _data(eq, title="Датчик довжини", downtime_h="", downtime_m="30"), user)
    db.commit()

    db.refresh(first)
    assert first.title == "Датчик" and first.downtime_min == 250, "стара версія не мусить змінитись"
    assert second.supersedes_id == first.id and second.root_id == first.id
    current = eqs.current_entries(db, eq.id)
    assert [e.id for e in current] == [second.id]
    assert [v.id for v in eqs.versions_of(db, first.id)] == [first.id, second.id]
    assert db.scalar(select(MaintenanceEntry).where(MaintenanceEntry.id == first.id)) is not None


def test_superseded_version_cannot_be_edited_again(db_session):
    db = db_session
    user = _user(db)
    eq = _eq(db)
    first = eqs.add_entry(db, eq, _data(eq), user)
    eqs.edit_entry(db, first, _data(eq, title="v2"), user)
    db.commit()
    with pytest.raises(eqs.EquipmentError, match="уже змінили"):
        eqs.edit_entry(db, first, _data(eq, title="v2-bis"), user)


def test_delete_is_a_mark_with_reason_and_row_stays(db_session):
    db = db_session
    user = _user(db)
    eq = _eq(db)
    entry = eqs.add_entry(db, eq, _data(eq), user)
    db.commit()
    with pytest.raises(eqs.EquipmentError, match="причину"):
        eqs.delete_entry(db, entry, "   ", user)
    eqs.delete_entry(db, entry, "помилковий запис", user)
    db.commit()
    db.refresh(entry)
    assert entry.deleted_at is not None and entry.delete_reason == "помилковий запис"
    assert entry.deleted_by_id == user.id
    # Видалений лишається на екрані з позначкою, але не в показниках.
    assert [e.id for e in eqs.current_entries(db, eq.id)] == [entry.id]
    assert eqs.kpis(db, eq.id)["entries"] == 0
    with pytest.raises(eqs.EquipmentError):
        eqs.edit_entry(db, entry, _data(eq), user)


def test_entry_input_defaults_and_validation(db_session):
    eq = _eq(db_session)
    data = eqs.entry_input({"kind": "planned"}, eq, now=datetime(2026, 12, 1, 9, 5, 33))
    assert data.started_at == datetime(2026, 12, 1, 9, 5)
    assert data.title == "Планове ТО"
    assert data.downtime_min is None and data.runtime_value is None
    with pytest.raises(eqs.EquipmentError):
        eqs.entry_input({"kind": "щось"}, eq)
    with pytest.raises(eqs.EquipmentError, match="раніше"):
        eqs.entry_input({"kind": "repair", "started_at": "2026-12-01T10:00", "ended_at": "2026-12-01T09:00"}, eq)
    manual = eqs.entry_input({"kind": "planned", "runtime_value": "4 812"}, eq)
    assert manual.runtime_value == 4812 and manual.runtime_unit == "h"


def test_parse_parts():
    assert eqs.parse_parts("фільтр x2\nмастило ISO VG68 · 1,5\n\nцанга") == [
        {"name": "фільтр", "qty": 2},
        {"name": "мастило ISO VG68", "qty": 1.5},
        {"name": "цанга", "qty": 1},
    ]


# ── Паспорти ────────────────────────────────────────────────────────────────


def test_passports_are_created_from_machines_and_furnaces_once(db_session):
    db = db_session
    now = datetime.now()
    db.add_all([
        Machine(name="250i-Sec", host="10.0.0.1", created_at=now),
        Machine(name="Sisma", host="10.0.0.2", created_at=now),
        Furnace(name="Бочка", host="10.0.0.3", created_at=now),
    ])
    db.flush()
    assert eqs.ensure_passports(db) == 3
    rows = {e.name: e for e in db.scalars(select(Equipment))}
    assert rows["250i-Sec"].kind == "mill"
    assert rows["Sisma"].kind == "slm" and rows["Sisma"].machine_id is not None
    assert rows["Бочка"].kind == "furnace"
    # «Не ведемо облік» не воскресає й не дублюється.
    rows["Бочка"].tracked = False
    db.flush()
    assert eqs.ensure_passports(db) == 0
    assert db.scalars(select(Equipment).where(Equipment.name == "Бочка")).one().tracked is False
    listing = eqs.group_list(db)
    assert [i["name"] for i in listing["hidden"]] == ["Бочка"]


def test_linked_name_is_live_from_machine(db_session):
    db = db_session
    m = Machine(name="250i-Sec", host="10.0.0.1", created_at=datetime.now())
    db.add(m)
    db.flush()
    eqs.ensure_passports(db)
    m.name = "250i-Second"
    db.flush()
    machines, furnaces = eqs._names(db)
    eq = db.scalars(select(Equipment)).one()
    assert eqs.display_name(eq, machines, furnaces) == "250i-Second"


def test_update_passport_validates_and_stamps_author(db_session):
    db = db_session
    user = _user(db)
    eq = _eq(db, kind="slm", name="Limu")
    with pytest.raises(eqs.EquipmentError):
        eqs.update_passport(db, eq, {"year": "26", "status": "working"}, user)
    eqs.update_passport(db, eq, {"name": "Limu", "model": "X1", "serial_no": "SN-1", "year": "2023",
                                 "commissioned_on": "2023-03-01", "status": "repair", "tracked": "yes"}, user)
    assert eq.model == "X1" and eq.year == 2023 and eq.status == "repair"
    assert eq.updated_by_id == user.id and eq.updated_at is not None


# ── Доступ ──────────────────────────────────────────────────────────────────


def test_access_levels(db_session):
    db = db_session
    oper = _user(db)
    admin = _user(db, "Адмін", role="адмін")
    assert eqs.level_of(db, oper) == eqs.NONE
    assert eqs.level_of(db, admin) == eqs.ADMIN
    eqs.set_level(db, oper.id, eqs.VIEW)
    assert eqs.level_of(db, oper) == eqs.VIEW
    assert eqs.allows(eqs.VIEW, eqs.VIEW) and not eqs.allows(eqs.VIEW, eqs.WRITE)
    eqs.set_level(db, oper.id, eqs.NONE)
    assert eqs.level_of(db, oper) == eqs.NONE
    assert eqs.level_of(db, None) == eqs.NONE


# ── Дубль журналу ───────────────────────────────────────────────────────────


def test_export_writes_json_with_all_versions_and_csv_with_current(db_session, tmp_path):
    db = db_session
    user = _user(db)
    eq = _eq(db, name="250i/Sec")
    first = eqs.add_entry(db, eq, _data(eq), user)
    eqs.edit_entry(db, first, _data(eq, title="v2"), user)
    db.commit()
    result = eqs.export_journal(db, eq)
    assert result.ok, result.error
    folder = tmp_path / "equipment" / eqs.ROOT_FOLDER / "Фрезерні" / f"250i_Sec__e{eq.id}"
    assert result.folder == folder
    payload = json.loads((folder / "journal.json").read_text(encoding="utf-8"))
    assert [e["title"] for e in payload["entries"]] == ["Датчик", "v2"]
    assert payload["entries"][1]["supersedes_id"] == first.id
    csv_text = (folder / "Журнал 250i_Sec.csv").read_text(encoding="utf-8")
    assert csv_text.startswith("﻿№;Версія;")
    lines = [line for line in csv_text.splitlines()[1:] if line]
    assert len(lines) == 1 and ";2;" in lines[0] and "v2" in lines[0]
    assert not list(folder.glob("*.kmill-part"))


def test_export_failure_does_not_raise(db_session, tmp_path, monkeypatch):
    db = db_session
    eq = _eq(db)
    blocker = tmp_path / "file-not-dir"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setattr(eqs, "journal_root", lambda _db: blocker)
    result = eqs.export_journal(db, eq)
    assert result.ok is False and result.error


# ── HTTP: гейт і повний шлях ────────────────────────────────────────────────


@pytest.fixture
def app_db(monkeypatch):
    """Застосунок на порожній базі + ліцензія (рецепт tests/test_screens_routes.py)."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    import app.web as web
    from app import license as license_module
    from app.routers import deps
    from app.settings_store import set_setting

    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)

    def session_factory():
        return Session(engine, expire_on_commit=False)

    monkeypatch.setattr(deps, "SessionLocal", session_factory)
    monkeypatch.setattr(web, "SessionLocal", session_factory, raising=False)
    private = Ed25519PrivateKey.generate()
    monkeypatch.setattr(license_module, "_PUBLIC_KEY_BYTES",
                        private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw))
    with session_factory() as db:
        set_setting(db, "license_key", license_module.encode_license_key({
            "machine_id": license_module.get_machine_id(), "customer": "tests",
            "issued_at": "2026-01-01T00:00:00", "expires_at": "2099-01-01T00:00:00",
        }, private))
        db.add(User(username=ADMIN[0], password_hash=hash_password(ADMIN[1]), full_name="Адмін", role="адмін"))
        db.add(User(username=OPER[0], password_hash=hash_password(OPER[1]), full_name="Оператор", role="оператор"))
        db.add(Machine(name="250i-Sec", host="10.0.0.1", created_at=datetime.now()))
        db.commit()
    deps.clear_global_badge_cache()
    yield web.app, session_factory
    deps.clear_global_badge_cache()


def _login(app, creds) -> MiniClient:
    client = MiniClient(app)
    status, _, _ = client.login(*creds)
    assert status in (200, 302, 303), status
    return client


def _grant(session_factory, level):
    from app.routers import deps

    with session_factory() as db:
        oper = db.scalars(select(User).where(User.username == OPER[0])).one()
        eqs.set_level(db, oper.id, level)
        db.commit()
    deps.clear_global_badge_cache()


def _eq_id(session_factory):
    with session_factory() as db:
        eqs.ensure_passports(db)
        db.commit()
        return db.scalars(select(Equipment)).first().id


def _entry_form(**over):
    form = {"kind": "planned", "title": "Змащення напрямних", "description": "",
            "started_at": "2026-12-01T09:00", "downtime_m": "20", "state": "closed"}
    form.update(over)
    return form


def test_operator_without_access_sees_nothing(app_db):
    app, session_factory = app_db
    eq_id = _eq_id(session_factory)
    client = _login(app, OPER)
    status, _, html = client.get("/equipment")
    assert status == 403 and "видається поіменно" in html
    status, _, html = client.get("/discs")
    assert 'href="/equipment"' not in html, "пункт рейки без доступу показуватись не мусить"
    status, _, _ = client.post(f"/equipment/{eq_id}/entries", _entry_form(), headers={"HX-Request": "true"})
    assert status == 403


def test_view_level_reads_but_does_not_write(app_db):
    app, session_factory = app_db
    eq_id = _eq_id(session_factory)
    _grant(session_factory, eqs.VIEW)
    client = _login(app, OPER)
    status, _, html = client.get(f"/equipment/{eq_id}")
    assert status == 200 and "250i-Sec" in html and 'href="/equipment"' in html
    assert "＋ Запис у журнал" not in html
    status, _, _ = client.post(f"/equipment/{eq_id}/entries", _entry_form(), headers={"HX-Request": "true"})
    assert status == 403
    with session_factory() as db:
        assert db.scalar(select(MaintenanceEntry)) is None


def test_write_level_adds_and_edits_but_cannot_delete(app_db):
    app, session_factory = app_db
    eq_id = _eq_id(session_factory)
    _grant(session_factory, eqs.WRITE)
    client = _login(app, OPER)
    status, headers, html = client.post(f"/equipment/{eq_id}/entries", _entry_form(), headers={"HX-Request": "true"})
    assert status == 200, html[:300]
    assert headers.get("hx-retarget") == "#eqp-pane"
    assert "Змащення напрямних" in html
    with session_factory() as db:
        entry = db.scalars(select(MaintenanceEntry)).one()
        assert entry.downtime_min == 20 and entry.created_by_id is not None
        first_id = entry.id
    status, _, html = client.post(f"/equipment/entries/{first_id}", _entry_form(title="Змащення, ISO VG68"),
                                  headers={"HX-Request": "true"})
    assert status == 200 and "версія 2" in html
    with session_factory() as db:
        rows = db.scalars(select(MaintenanceEntry).order_by(MaintenanceEntry.id)).all()
        assert [r.title for r in rows] == ["Змащення напрямних", "Змащення, ISO VG68"]
        assert rows[1].supersedes_id == first_id
        current_id = rows[1].id
    status, _, _ = client.post(f"/equipment/entries/{current_id}/delete", {"reason": "дубль"},
                               headers={"HX-Request": "true"})
    assert status == 403
    # Помилка вводу повертає ту саму панель із текстом, а не порожній 4xx.
    status, headers, html = client.post(f"/equipment/{eq_id}/entries", _entry_form(kind="nope"),
                                        headers={"HX-Request": "true"})
    assert status == 200 and "Оберіть, що робили" in html and "hx-retarget" not in headers


def test_admin_deletes_with_reason_and_grants_access(app_db):
    app, session_factory = app_db
    eq_id = _eq_id(session_factory)
    client = _login(app, ADMIN)
    status, _, html = client.get("/equipment")
    assert status == 200 and 'href="/equipment"' in html and "Доступ" in html
    client.post(f"/equipment/{eq_id}/entries", _entry_form(), headers={"HX-Request": "true"})
    with session_factory() as db:
        entry_id = db.scalars(select(MaintenanceEntry)).one().id
        oper_id = db.scalars(select(User).where(User.username == OPER[0])).one().id
    status, _, _ = client.post(f"/equipment/entries/{entry_id}/delete", {"reason": ""}, headers={"HX-Request": "true"})
    assert status == 422
    status, _, html = client.post(f"/equipment/entries/{entry_id}/delete", {"reason": "помилка"},
                                  headers={"HX-Request": "true"})
    assert status == 200 and "видалено" in html
    status, _, _ = client.post("/equipment/access", {"user_id": oper_id, "level": "write", "back": eq_id},
                               headers={"HX-Request": "true"})
    assert status == 200
    with session_factory() as db:
        assert eqs.access_map(db) == {oper_id: eqs.WRITE}
        assert db.get(MaintenanceEntry, entry_id).deleted_at is not None


def test_access_from_untrusted_address_is_refused(app_db):
    app, session_factory = app_db
    _eq_id(session_factory)
    client = MiniClient(app, client_host="192.168.1.50")
    client.login(*ADMIN)
    with session_factory() as db:
        oper_id = db.scalars(select(User).where(User.username == OPER[0])).one().id
    status, _, _ = client.post("/equipment/access", {"user_id": oper_id, "level": "admin"},
                               headers={"HX-Request": "true"})
    assert status == 403
    with session_factory() as db:
        assert eqs.access_map(db) == {}


def test_new_manual_equipment_for_limu(app_db):
    app, session_factory = app_db
    client = _login(app, ADMIN)
    status, headers, _ = client.post("/equipment/new", {"kind": "slm", "name": "Limu"})
    assert status == 303 and "tab=passport" in headers.get("location", "")
    with session_factory() as db:
        limu = db.scalars(select(Equipment).where(Equipment.name == "Limu")).one()
        assert limu.kind == "slm" and limu.machine_id is None and limu.furnace_id is None


def test_kuubmill_admin_is_always_equipment_admin():
    assert eqs.level_from_map(SimpleNamespace(role="адмін", id=1), {}) == eqs.ADMIN
