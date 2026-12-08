"""Екран «Фрези»: заміни з верстата (RemiCORE INI і SmartControl), правила,
ручний ввід, перенесення історії з Google-таблиці (TOOL_CHANGE_PLAN.md)."""

from __future__ import annotations

from datetime import date, datetime

import pytest
from sqlalchemy import select

from app.models import Machine, MachineToolEvent, ToolChange, ToolKind
from app.services import tool_changes, tool_import, tool_watch
from tests.asgi_client import MiniClient
from tests.test_settings_slabs_render import ADMIN, OPERATOR, app_db  # noqa: F401 — фікстура

T0 = datetime(2026, 12, 8, 10, 0)
T1 = datetime(2026, 12, 8, 10, 5)

# Уривок справжнього ToolProperties.INI з 350i Loader (08.12.26), скорочено.
INI = """[ToolProperties_Tool000]
Type=0
[ToolProperties_Tool011]
Type=0
ToolDescription=2,5mm PMMA-Wax RADIUS imes-icore
ActRunTime=92:50:51
MaxRunTime=80:00:00
ErrStatusFlag=0
[ToolProperties_Tool013]
ToolDescription=2,5mm Zr-Al RADIUS imes-icore
ActRunTime=44:30:13
MaxRunTime=60:00:00
[ToolProperties_Tool016]
ActRunTime=241:49:00
MaxRunTime=06:00:00
[ToolProperties_Tool021]
Type=0
"""


def _reset(text: str, tool: str, value: str) -> str:
    head = f"[ToolProperties_Tool{tool}]"
    before, after = text.split(head, 1)
    body, rest = after.split("\n[", 1)
    lines = [f"ActRunTime={value}" if ln.startswith("ActRunTime=") else ln for ln in body.split("\n")]
    return before + head + "\n".join(lines) + "\n[" + rest


def test_parse_ini_keeps_only_real_tools_with_hours():
    slots = tool_watch.parse_ini(INI)
    assert set(slots) == {11, 13, 16}
    assert slots[13].tool_names == "2,5mm Zr-Al RADIUS imes-icore"
    assert slots[13].run_hours == pytest.approx(44 + 30 / 60 + 13 / 3600, abs=1e-3)
    assert slots[13].service_life == 60.0
    assert slots[16].tool_names == ""


def test_source_of_tells_new_coritec_from_remicore():
    assert [tool_watch.source_of(n) for n in ("250i-Sec", "150i-Olejka", "350i Loader", "250-New", "250-pmma")] == [
        "sc", "sc", "ini", "ini", "ini"]


def _machine(db, name="350i Loader", mid=7):
    db.add(Machine(id=mid, name=name, host="h", port=8765, created_at=T0))
    db.commit()


def test_ini_counter_reset_is_recorded_with_hours_before_reset(db_session):
    _machine(db_session)
    db_session.add(ToolKind(name="Циркон 6*2,5", ini_match="2,5mm Zr-Al"))
    db_session.commit()
    tool_watch.observe(db_session, 7, tool_watch.parse_ini(INI), T0)
    after = tool_watch.parse_ini(_reset(INI, "013", "00:02:10"))
    events = tool_watch.observe(db_session, 7, after, T1)
    assert [(e.place, e.kind) for e in events] == [(13, "counter_reset")]
    made = tool_changes.record_events(db_session, 7, events)
    assert len(made) == 1
    change = made[0]
    assert change.kind.name == "Циркон 6*2,5"
    assert change.hours == pytest.approx(44.5036, abs=1e-3)
    assert change.source == "machine" and not change.pending
    assert change.machine_label == "350i Loader" and change.changed_at == T1


def test_growing_counter_is_wear_not_a_change(db_session):
    _machine(db_session)
    tool_watch.observe(db_session, 7, tool_watch.parse_ini(INI), T0)
    grown = tool_watch.parse_ini(_reset(INI, "013", "44:40:00"))
    assert tool_watch.observe(db_session, 7, grown, T1) == []


def test_hint_mode_waits_and_can_be_confirmed_or_dismissed(db_session, monkeypatch):
    _machine(db_session)
    monkeypatch.setattr(tool_changes, "rules", lambda db: {**tool_changes.DEFAULT_RULES, "reset": "hint"})
    tool_watch.observe(db_session, 7, tool_watch.parse_ini(INI), T0)
    events = tool_watch.observe(db_session, 7, tool_watch.parse_ini(_reset(INI, "011", "00:00:00")), T1)
    (change,) = tool_changes.record_events(db_session, 7, events)
    assert change.pending and change.kind_id is None  # опис не зіставлено
    kind = ToolKind(name="ПММА 2,5")
    db_session.add(kind)
    db_session.commit()
    tool_changes.confirm(db_session, change.id, kind.id, None)
    assert not change.pending and change.kind_id == kind.id
    other = ToolChange(kind_id=kind.id, changed_at=T1, source="machine", pending=True, created_at=T1)
    db_session.add(other)
    db_session.commit()
    tool_changes.dismiss(db_session, other.id, None)
    assert other.deleted_at is not None and "не заміна" in other.deleted_reason


def test_off_rule_and_baseline_write_nothing(db_session):
    _machine(db_session)
    event = MachineToolEvent(machine_id=7, place=3, kind="length", at=T1, before_json="{}", after_json="{}")
    base = MachineToolEvent(machine_id=7, place=4, kind="baseline", at=T1, before_json="", after_json="{}")
    db_session.add_all([event, base])
    db_session.commit()
    assert tool_changes.record_events(db_session, 7, [event, base]) == []


def test_mode_for_takes_the_strongest_sign():
    rules = dict(tool_changes.DEFAULT_RULES)
    assert tool_changes.mode_for("new_row,remaining_up,length", rules) == "auto"
    assert tool_changes.mode_for("tool,length", rules) == "hint"
    assert tool_changes.mode_for("length", rules) == "off"


def test_match_kind_by_t_name_and_refuses_ambiguity():
    a = ToolKind(id=1, name="Циркон 6*2,5", sc_names="T13,T14", ini_match="2,5mm Zr-Al")
    b = ToolKind(id=2, name="Циркон 6*1", sc_names="T15", ini_match="1,0mm Zr-Al")
    assert tool_changes.match_kind([a, b], "T13/T14", ini=False) is a
    assert tool_changes.match_kind([a, b], "T99", ini=False) is None
    assert tool_changes.match_kind([a, b], "1,0mm Zr-Al RADIUS imes-icore", ini=True) is b
    c = ToolKind(id=3, name="дубль", ini_match="Zr-Al")
    assert tool_changes.match_kind([a, b, c], "1,0mm Zr-Al RADIUS", ini=True) is None


def test_hours_read_like_the_sheet():
    assert [tool_changes._fmt_hours(v) for v in (87.0, 73.53, 44.5036, None)] == ["87", "73,5", "44,5", "—"]


def test_parse_hours_accepts_number_and_clock():
    assert tool_changes.parse_hours("72") == 72.0
    assert tool_changes.parse_hours("72,5") == 72.5
    assert tool_changes.parse_hours("36:14:22") == pytest.approx(36.2394, abs=1e-3)
    assert tool_changes.parse_hours("") is None
    with pytest.raises(ValueError):
        tool_changes.parse_hours("багато")


# ── Перенесення з таблиці ───────────────────────────────────────────────────

WIDE = [
    ["Циркон 6*2,5", "", "", "", "Титан 6*3", "", "", ""],
    ["дата заміни", "години", "станок", "оператор", "дата заміни", "години", "станок", "оператор"],
    ["03/01/26", "67", "350B", "St", "19,01,26", "18", "350", "R"],
    ["17/08/06", "82", "250tol(pmma)", "St", "", "", "", ""],
    ["", "70", "350B", "O", "5/2/26", "14", "350Т", "St"],
]
STACKED = [
    ["", ""],
    ["Титан 6*2", "", ""],
    ["дата установки", "03.02.20", "20.1022"],
    ["кол-во пройденых минут", "607", "550"],
]
TODAY = date(2026, 12, 8)


def test_parse_tabs_handles_both_layouts_and_dirty_cells():
    rows, problems, skipped = tool_import.parse_tabs(
        [("2026", WIDE), ("2020", STACKED), ("Лист4", [["генератор"], ["Дата", "Залито"]])], TODAY)
    assert skipped == ["Лист4"]
    by_key = {r.key: r for r in rows}
    assert by_key["2026:0:2"].changed_at.date() == date(2026, 1, 3) and by_key["2026:0:2"].hours == 67
    fixed = by_key["2026:0:3"]
    assert fixed.changed_at.date() == date(2026, 8, 17) and "→ 2026" in fixed.note
    minutes = by_key["2020:1:1"]
    assert minutes.hours == pytest.approx(607 / 60, abs=1e-3) and "607 хв" in minutes.note
    reasons = {p["чому"] for p in problems}
    assert {"немає дати", "немає такого дня"} <= reasons
    assert len(rows) == 5


def test_apply_resolves_machines_creates_kinds_and_is_idempotent(db_session):
    for mid, name in ((1, "350i-Boris"), (2, "250i-Tolik"), (3, "350i_Titan")):
        db_session.add(Machine(id=mid, name=name, host=f"h{mid}", port=1, created_at=T0))
    db_session.commit()
    rows, _, _ = tool_import.parse_tabs([("2026", WIDE)], TODAY)
    result = tool_import.apply(db_session, rows)
    assert result["додано"] == 4
    assert result["невідомі_верстати"] == {"350": 1}
    changes = {c.import_key: c for c in db_session.scalars(select(ToolChange))}
    assert changes["2026:0:2"].machine.name == "350i-Boris"
    assert changes["2026:0:3"].machine.name == "250i-Tolik" and "pmma" in changes["2026:0:3"].note
    assert changes["2026:4:4"].machine.name == "350i_Titan"  # кирилична «Т»
    assert {k.name for k in db_session.scalars(select(ToolKind))} == {"Циркон 6*2,5", "Титан 6*3"}
    assert tool_import.apply(db_session, rows)["додано"] == 0


def test_run_reports_a_read_failure_without_writing(db_session):
    def broken(db, sheet_id):
        raise RuntimeError("403 немає доступу")

    report = tool_import.run(db_session, fetch=broken)
    assert "403" in report["помилка"]
    assert db_session.scalars(select(ToolChange)).all() == []
    assert tool_import.last_report(db_session)["помилка"].startswith("403")


# ── Екран ───────────────────────────────────────────────────────────────────


def test_screen_renders_and_manual_change_lands_in_its_block(app_db):  # noqa: F811
    app, session_factory = app_db
    with session_factory() as db:
        db.add(ToolKind(name="Циркон 6*1", sort_order=10))
        db.add(Machine(id=3, name="250i-Sec", host="h", port=1, created_at=T0))
        db.commit()
        kind_id = db.scalar(select(ToolKind.id))
    client = MiniClient(app)
    client.login(*OPERATOR)
    status, _, html = client.get("/tools")
    assert status == 200 and "Ввести заміну" in html and "Налаштування" not in html.split("fr-tabs")[1][:400]
    status, _, html = client.post("/tools/change", {
        "kind_id": str(kind_id), "machine_id": "3", "changed_on": "2026-12-01", "hours": "71",
        "operator": "St", "note": "", "period": "all", "machine": ""})
    assert status == 200 and "Циркон 6*1" in html and "250i-Sec" in html and ">71<" in html
    status, _, _ = client.post("/tools/settings/import", {})
    assert status == 403
    with session_factory() as db:
        change_id = db.scalar(select(ToolChange.id))
    status, headers, _ = client.post(f"/tools/change/{change_id}/delete", {"period": "all", "reason": "  "})
    assert status == 204  # без причини не видаляємо
    status, _, html = client.post(f"/tools/change/{change_id}/delete",
                                  {"period": "all", "reason": "помилка вводу"})
    assert status == 200 and ">71<" not in html
    with session_factory() as db:
        gone = db.get(ToolChange, change_id)
        assert gone.deleted_at is not None and gone.deleted_reason == "помилка вводу"


def test_admin_settings_tab_renders(app_db, monkeypatch):  # noqa: F811
    app, session_factory = app_db
    with session_factory() as db:
        db.add(Machine(id=4, name="350i Loader", host="h", port=1, created_at=T0))
        db.commit()
    monkeypatch.setattr(tool_import, "_fetch", lambda db, sid: [("2026", WIDE)])
    client = MiniClient(app)
    client.login(*ADMIN)
    status, _, html = client.get("/tools?tab=settings")
    assert status == 200 and "Верстати під наглядом" in html and "350i Loader" in html
    status, _, html = client.post("/tools/settings/import", {})
    assert status == 200 and "нових 4" in html
    status, _, html = client.post("/tools/settings/machines", {})
    assert status == 200
    with session_factory() as db:
        from app.settings_store import get_setting

        assert get_setting(db, tool_watch.SETTING_KEY) == "none"
