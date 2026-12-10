"""MCP `kmill_material_guard` (`app/services/material_guard_audit.py`): що
сторож матеріалу звіряє, що пропускає й які картки дав би (09.12.26: «звірка
кольору й матеріалу мусить працювати дуже чітко»)."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from app.models import Machine, MachineReading, MaterialGuardAck, Order, User
from app.services import disc_history, material_guard_audit
from app.services import material_guard as mg
from tests.test_material_guard import _write_journal


@pytest.fixture(autouse=True)
def _no_tracks(tmp_path, monkeypatch):
    from app.services import program_tracks

    folder = tmp_path / "tracks"
    folder.mkdir()
    monkeypatch.setattr(program_tracks, "cache_dir", lambda: folder)
    monkeypatch.setattr(program_tracks, "known_folders", lambda db: [])
    mg.invalidate()


def _at(minutes_ago: int) -> datetime:
    return (datetime.now() - timedelta(minutes=minutes_ago)).replace(microsecond=0)


def _reading(db, host: str, iso: str, at: datetime) -> None:
    db.add(MachineReading(host=host, captured_at=at, iso_name=iso))


def test_audit_counts_what_the_guard_checks_and_what_it_cannot(db_session, tmp_path, monkeypatch):
    db_session.add(Machine(name="250i-Sec", host="10.0.0.5", port=8765, created_at=datetime.now()))
    db_session.add(Machine(name="350i-Boris", host="10.0.0.6", port=8765, created_at=datetime.now()))
    covered, lost, named = _at(120), _at(90), _at(60)
    tab = covered.strftime("%d.%m.%y")
    # Робота лаби A3, а Sum3D прорахував на A2 — програма на Sec без диска в назві.
    order = Order(source="lab", work_order_no="42662", material_color="моно а3", quantity="2",
                  sum3d_id=covered.strftime("%H-%M-%S"), sheet_tab=tab, created_at=covered)
    db_session.add(order)
    _reading(db_session, "10.0.0.5", f"{covered:%Y-%m-%d_%H-%M-%S}.iso", covered + timedelta(minutes=5))
    _reading(db_session, "10.0.0.5", f"{lost:%Y-%m-%d_%H-%M-%S}.iso", lost + timedelta(minutes=5))
    _reading(db_session, "10.0.0.6", f"2zr18_18-Monolith-A3-x58_{named:%Y-%m-%d_%H-%M-%S}.iso", named)
    db_session.commit()
    journal = tmp_path / "jobs_list.txt"
    _write_journal(journal, (covered, r"C:\sum\DENTAL\CAM-blanks\Monolith\16-Monolith-A2-x66.blk"))
    monkeypatch.setattr(disc_history, "files", lambda db: [str(journal)])

    out = material_guard_audit.audit(db_session, days=1, limit=10)

    assert out["журнали_Sum3D"][0]["завдань_у_хвості_сторожа"] == 1
    assert out["покриття_програм"]["усього"] == {
        "програм": 3, "диск_у_назві": 1, "через_журнал_Sum3D": 1, "не_звіряється": 1}
    assert out["покриття_програм"]["не_звіряються"][0]["програма"].startswith(f"{lost:%Y-%m-%d_%H-%M-%S}")
    assert [c["робота"] for c in out["картки_зараз"]] == [order.id]
    assert out["картки_за_період"]["диск"] == 1
    assert out["звірка_пар"]["пар"] == 1 and out["звірка_пар"]["звірено_колір"] == 1
    assert "час_перерахунку" in out and "усього_мс" in out["час_перерахунку"]


def test_audit_shows_who_agreed(db_session, tmp_path, monkeypatch):
    user = User(username="oper", password_hash="x")
    db_session.add(user)
    order = Order(source="lab", material_color="моно а3", quantity="1", sum3d_id="10-00-00",
                  sheet_tab=datetime.now().strftime("%d.%m.%y"), created_at=datetime.now())
    db_session.add(order)
    db_session.commit()
    db_session.add(MaterialGuardAck(order_id=order.id, layer="disc", operator_id=user.id,
                                    created_at=datetime.now()))
    db_session.commit()
    monkeypatch.setattr(disc_history, "files", lambda db: [])
    out = material_guard_audit.audit(db_session, days=1)
    assert out["погоджено_останні"][0]["хто"] == "oper"
    assert out["журнали_Sum3D"] == []
