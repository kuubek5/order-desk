"""Спостерігач за фрезами нових CORiTEC (`tool_watch`, TOOL_CHANGE_PLAN.md, етап 0)."""

from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.models import Machine, MachineToolEvent, MachineToolSlot
from app.services import machine_files, tool_watch
from app.services.mcp_tools_machine_files import tool_tool_events

T0 = datetime(2026, 12, 8, 10, 0)
T1 = datetime(2026, 12, 8, 10, 5)
T2 = datetime(2026, 12, 8, 10, 10)

# Як агент віддає рядки (`/sqlprobe mode=rows`): колонки + рядки, найновіші першими.
PLACES = {"columns": ["Id", "ToolChangerId", "CoordinatesId", "Type", "State", "Place"],
          "rows": [[3, 1, 9, 1, 4, 2], [2, 1, 8, 1, 4, 1], [1, 1, 7, 1, 1, 0]]}
LOGICAL = {"columns": ["Id", "ToolId", "Name", "MaterialTypes", "ServiceLife"],
           "rows": [[40, 12, "T12", "pmma", 10.0], [41, 13, "T13", "zr", 25.0], [42, 13, "T14", "zr", 25.0]]}


def _tools(*rows):
    return {"columns": ["Id", "ToolId", "ToolPlace_Id", "Condition", "ServiceLife",
                        "ServiceLifeRemaining", "LengthCurrent", "LogicalToolIndex"],
            "rows": [list(r) for r in rows]}


T12 = (501, 12, 2, 1, 95.0, 91.188, 36721.0, 0)   # гніздо 1
T13 = (502, 13, 3, 1, 99.0, 40.5, 33474.0, 0)     # гніздо 2


@pytest.fixture(autouse=True)
def _fresh_cache():
    tool_watch._logical_cache.clear()
    yield
    tool_watch._logical_cache.clear()


def _probe(monkeypatch, tools):
    calls = []

    def fake(target, mode, *, table="", schema="", limit=20, offset=0):
        calls.append(table)
        return {"ToolPlaces": PLACES, "LogicalTools": LOGICAL, "ToolPlaceTools": tools}[table]

    monkeypatch.setattr(machine_files, "sql_probe", fake)
    return calls


def _slots(tools):
    return tool_watch.parse_slots(tool_watch._rows(PLACES), tool_watch._rows(tools),
                                  {12: "T12", 13: "T13/T14"})


def test_parse_slots_maps_place_and_names_and_keeps_empty_places():
    slots = _slots(_tools(T12, T13))
    assert set(slots) == {0, 1, 2}
    assert slots[0].sc_row_id is None  # порожнє гніздо — теж гніздо
    assert slots[1].tool_names == "T12" and slots[1].remaining == pytest.approx(91.188)
    assert slots[2].tool_names == "T13/T14" and slots[2].length_um == 33474.0


def test_first_snapshot_is_a_baseline_not_a_change(db_session):
    db_session.add(Machine(id=5, name="250i-Sec", host="h", port=8765, created_at=T0))
    db_session.commit()
    events = tool_watch.observe(db_session, 5, _slots(_tools(T12, T13)), T0)
    assert {e.kind for e in events} == {"baseline"}
    assert db_session.scalar(select(MachineToolSlot).where(MachineToolSlot.place == 1)).remaining == pytest.approx(91.188)


def test_wear_is_not_an_event_but_a_counter_reset_is(db_session):
    db_session.add(Machine(id=5, name="250i-Sec", host="h", port=8765, created_at=T0))
    db_session.commit()
    tool_watch.observe(db_session, 5, _slots(_tools(T12, T13)), T0)
    worn = (501, 12, 2, 1, 95.0, 91.104, 36722.0, 0)  # знос + довжина «плаває» на мкм
    assert tool_watch.observe(db_session, 5, _slots(_tools(worn, T13)), T1) == []
    reset = (501, 12, 2, 1, 95.0, 95.0, 36740.0, 0)
    events = tool_watch.observe(db_session, 5, _slots(_tools(reset, T13)), T2)
    assert [(e.place, e.kind, e.prev_seen_at) for e in events] == [(1, "remaining_up", T1)]
    assert json.loads(events[0].before_json)["remaining"] == pytest.approx(91.104)
    assert json.loads(events[0].after_json)["remaining"] == 95.0


def test_new_row_new_tool_length_and_empty_place_are_written(db_session):
    db_session.add(Machine(id=5, name="250i-Sec", host="h", port=8765, created_at=T0))
    db_session.commit()
    tool_watch.observe(db_session, 5, _slots(_tools(T12, T13)), T0)
    swapped = (777, 12, 2, 1, 95.0, 95.0, 38100.0, 0)  # новий рядок, нова довжина
    events = tool_watch.observe(db_session, 5, _slots(_tools(swapped)), T1)
    kinds = {e.place: e.kind for e in events}
    assert kinds[1] == "new_row,remaining_up,length"
    assert kinds[2] == "emptied"
    events = tool_watch.observe(db_session, 5, _slots(_tools(swapped, T13)), T2)
    assert {e.place: e.kind for e in events} == {2: "filled"}


def test_all_mills_by_default_the_setting_narrows_and_none_means_none(db_session, monkeypatch):
    machines = [SimpleNamespace(name=n, enabled=e) for n, e in
                [("250i-Sec", True), ("250i-Tolik", True), ("150i-Olejka", True), ("350i Loader", True),
                 ("Sisma", True), ("250i-Sec-old", False)]]
    monkeypatch.setattr("app.settings_store.get_setting", lambda db, key: None)
    assert [m.name for m in tool_watch.watched(db_session, machines)] == [
        "250i-Sec", "250i-Tolik", "150i-Olejka", "350i Loader"]
    monkeypatch.setattr("app.settings_store.get_setting", lambda db, key: "sec, tolik")
    assert [m.name for m in tool_watch.watched(db_session, machines)] == ["250i-Sec", "250i-Tolik"]
    monkeypatch.setattr("app.settings_store.get_setting", lambda db, key: "none")
    assert tool_watch.watched(db_session, machines) == []


def _factory(db):
    @contextmanager
    def make():
        yield db
    return make


def test_run_once_reads_only_three_tables_and_records(db_session, monkeypatch):
    db_session.add(Machine(id=5, name="250i-Sec", host="h", port=8765, created_at=T0))
    db_session.add(Machine(id=6, name="250i-Tolik", host="h2", port=8765, created_at=T0))
    db_session.commit()
    monkeypatch.setattr("app.settings_store.get_setting", lambda db, key: "sec" if key == tool_watch.SETTING_KEY else None)
    monkeypatch.setattr("app.services.machines.target_of",
                        lambda m: SimpleNamespace(is_agent=True, name=m.name))
    calls = _probe(monkeypatch, _tools(T12, T13))
    assert tool_watch.run_once(_factory(db_session), now=T0, now_ts=0.0) == 3
    assert sorted(set(calls)) == ["LogicalTools", "ToolPlaceTools", "ToolPlaces"]
    machine_ids = {e.machine_id for e in db_session.scalars(select(MachineToolEvent))}
    assert machine_ids == {5}  # Tolik — не під наглядом за налаштуванням


def test_run_once_skips_a_silent_agent_quietly(db_session, monkeypatch):
    db_session.add(Machine(id=5, name="250i-Sec", host="h", port=8765, created_at=T0))
    db_session.commit()
    monkeypatch.setattr("app.settings_store.get_setting", lambda db, key: None)
    monkeypatch.setattr("app.services.machines.target_of",
                        lambda m: SimpleNamespace(is_agent=True, name=m.name))

    def refuse(*a, **k):
        raise machine_files.AgentError("агент старий")

    monkeypatch.setattr(machine_files, "sql_probe", refuse)
    assert tool_watch.run_once(_factory(db_session), now=T0, now_ts=0.0) == 0
    assert db_session.scalars(select(MachineToolSlot)).all() == []


def test_mcp_tool_shows_slots_and_changes(db_session):
    db_session.add(Machine(id=5, name="250i-Sec", host="h", port=8765, created_at=T0))
    db_session.commit()
    now = datetime.now()
    tool_watch.observe(db_session, 5, _slots(_tools(T12, T13)), now - timedelta(minutes=5))
    reset = (501, 12, 2, 1, 95.0, 95.0, 36740.0, 0)
    tool_watch.observe(db_session, 5, _slots(_tools(reset, T13)), now)
    out = tool_tool_events(db_session, {"machine": "sec"})
    sec = out["верстати"][0]
    assert sec["верстат"] == "250i-Sec" and len(sec["гнізда"]) == 3
    assert sec["зміни"][0]["ознаки"] == "remaining_up"
