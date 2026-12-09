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


def test_sc_first_name_decides_and_cyrillic_t_is_latin():
    """08.12.26, Sec: гніздо «T13/T40/T50», у довіднику «Т13» кирилицею, а T40 —
    в іншого типу. Власник: T40/T50 не використовуються — вирішує T13."""
    zr25 = ToolKind(id=1, name="Циркон 6*2,5", sc_names="Т13")        # кирилична Т
    other = ToolKind(id=2, name="Циркон 6*1", sc_names="T14,T40")
    assert tool_changes.match_kind([zr25, other], "T13/T40/T50", ini=False) is zr25
    # Перша назва нічия — вирішує наступна; одна назва в двох типах — не вгадуємо.
    assert tool_changes.match_kind([zr25, other], "T99/T40", ini=False) is other
    dup = ToolKind(id=3, name="дубль", sc_names="T13")
    assert tool_changes.match_kind([zr25, other, dup], "T13/T40", ini=False) is None
    # RemiCORE без опису: номер гнізда проти кириличного «Т13».
    assert tool_changes.match_kind([zr25, other], "T13", ini=False) is zr25
    assert tool_changes.tnum(" т13 ") == "T13"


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


# ── Дописування в таблицю «Фрезы» (власник 08.12.26) ────────────────────────


class _FakeWs:
    """Вкладка широкого вигляду: блоки по 4 колонки, дані з 3-го рядка."""

    def __init__(self, title, values, row_count=1000):
        self.title, self.values, self.row_count, self.writes = title, values, row_count, []

    def get_all_values(self):
        return [list(r) for r in self.values]

    def get_values(self, a1):
        start = a1.split(":")[0]
        col = ord(start[0]) - 65
        r = int(start[1:]) - 1
        row = self.values[r] if r < len(self.values) else []
        return [[(row[col + i] if col + i < len(row) else "") for i in range(4)]]

    def update(self, range_name, values, value_input_option):
        self.writes.append((range_name, values[0]))
        start = range_name.split(":")[0]
        col, r = ord(start[0]) - 65, int(start[1:]) - 1
        while len(self.values) <= r:
            self.values.append([])
        row = self.values[r]
        while len(row) < col + 4:
            row.append("")
        row[col:col + 4] = values[0]

    def add_rows(self, n):
        self.row_count += n


class _FakeSheet:
    def __init__(self, *tabs):
        self.tabs = list(tabs)

    def worksheets(self):
        return self.tabs


def _sheet_2026():
    return _FakeWs("2026", [
        ["Циркон 6*2,5", "", "", "", "Титан 6*3", "", "", ""],
        ["дата заміни", "години", "станок", "опера\nтор"] * 2,
        ["03/01/26", "67", "350B", "St", "19,01,26", "18", "350", "R"],
        ["30,10,26", "87", "250tol", "St", "", "", "", ""],
    ])


def test_sheet_write_appends_under_the_block_and_marks_the_change(db_session):
    from app.services import tool_sheet

    _machine(db_session, "250i-Sec", 3)
    zr = ToolKind(name="Циркон 6*2,5")
    ti = ToolKind(name="Титан 6*3")
    db_session.add_all([zr, ti])
    db_session.commit()
    # Явне «Ні» — нічого не чекає запису; знову «Дописувати» — чекає все з 08.12.
    tool_sheet.set_enabled(db_session, False)
    db_session.commit()
    tool_changes.add_manual(db_session, kind_id=ti.id, machine_id=3, changed_at=datetime(2026, 12, 8, 9),
                            hours=73.5, operator="R", note="", user_id=None)
    assert tool_sheet.waiting(db_session) == []
    tool_sheet.set_enabled(db_session, True)
    db_session.commit()
    assert len(tool_sheet.waiting(db_session)) == 1
    a = tool_changes.add_manual(db_session, kind_id=ti.id, machine_id=3, changed_at=datetime(2026, 12, 8, 10),
                                hours=73.5, operator="R", note="", user_id=None)
    b = ToolChange(kind_id=zr.id, kind_label="2,5mm Zr", machine_id=3, machine_label="250i-Sec",
                   changed_at=datetime(2026, 12, 8, 11), hours=87.0, operator="", source="machine",
                   created_at=datetime.now())
    db_session.add(b)
    db_session.commit()
    ws = _sheet_2026()
    report = tool_sheet.push(db_session, open_sheet=lambda db: _FakeSheet(ws))
    assert report["записано"] == 3 and report["помилки"] == []
    assert ws.writes == [("E4:H4", ["08/12/26", "73,5", "250i-Sec", "R"]),
                         ("E5:H5", ["08/12/26", "73,5", "250i-Sec", "R"]),
                         ("A5:D5", ["08/12/26", "87", "250i-Sec", "CRM"])]
    db_session.refresh(a)
    db_session.refresh(b)
    assert a.import_key == "2026:4:4" and b.import_key == "2026:0:4"
    # Повтор нічого не пише, а перенесення історії ці рядки не дублює.
    assert tool_sheet.push(db_session, open_sheet=lambda db: _FakeSheet(ws))["записано"] == 0
    rows, _, _ = tool_import.parse_tabs([("2026", ws.values)], date(2026, 12, 8))
    before = db_session.scalar(select(ToolChange.id).order_by(ToolChange.id.desc()).limit(1))
    tool_import.apply(db_session, rows)
    new = db_session.scalars(select(ToolChange).where(ToolChange.id > before)).all()
    assert sorted(c.import_key for c in new) == ["2026:0:2", "2026:0:3", "2026:4:2"]


def test_sheet_write_is_on_by_default_from_the_start_of_auto_tracking(db_session, monkeypatch):
    """Власник 08.12.26: «гарантовано» — без жодного натискання пишеться все з 08.12.
    Але лише у встановленій програмі: dev і тести без явного «Дописувати» не пишуть."""
    import sys

    from app.services import tool_sheet

    assert tool_sheet.enabled_since(db_session) is None          # dev / тести
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert tool_sheet.enabled_since(db_session) == tool_sheet.WRITE_FROM
    _machine(db_session, "350i-Boris", 3)
    kind = ToolKind(name="Циркон 6*2,5")
    db_session.add(kind)
    db_session.commit()
    tool_changes.add_manual(db_session, kind_id=kind.id, machine_id=3, changed_at=datetime(2026, 12, 8, 20),
                            hours=42, operator="R", note="", user_id=None)
    assert len(tool_sheet.waiting(db_session)) == 1
    tool_sheet.set_enabled(db_session, False)
    db_session.commit()
    assert tool_sheet.waiting(db_session) == []


# Довідник як на проді 08.12.26 (знімок власника) — без жодного T-номера.
SHOP_KINDS = ["Циркон 6*2,5", "Циркон 6*1", "Циркон 3*2,5", "Циркон 3*1", "Титан 6*3", "Титан 6*2",
              "Титан 6*1", "Циркон 6*0,6", "Циркон 6*0,3", "Циркон 3*1,5", "Циркон 3*0,6", "Циркон 3*0,3",
              "Титан 6*1,5", "6x1.5 торцевая", "6x0.3", "3x0.3"]


@pytest.mark.parametrize("machine, slot, expected", [
    # 6 мм: 250 нової серії і 350 старої
    ("250i-Sec", "T13/T40/T50", "Циркон 6*2,5"), ("250i-Tolik", "T14", "Циркон 6*1"),
    ("350i-Boris", "T13", "Циркон 6*2,5"), ("350i-Boris", "T14", "Циркон 6*1"),
    ("350i_Titan", "T15", "Циркон 6*0,6"), ("350i Loader", "T33", "Циркон 6*0,3"),
    ("350i-Boris", "T17", "6x1.5 торцевая"),
    # 3 мм: 250 старої серії і 150 серія
    ("150i-Olejka", "T13", "Циркон 3*2,5"), ("250-New", "T14", "Циркон 3*1"),
    ("150i-Olejka", "T15", "Циркон 3*0,6"), ("250-New", "T33", "Циркон 3*0,3"),
    ("150i-Olejka", "T17", "Циркон 3*1,5"),
    # ПММА — той самий блок за геометрією
    ("250-pmma", "T11", "Циркон 3*2,5"), ("250-pmma", "T12", "Циркон 3*1"),
    ("250i-Sec", "T11/T90", "Циркон 6*2,5"),
    # Поза картою чи невідомий верстат — не вгадуємо
    ("250i-Sec", "T40/T50", None), ("Sisma", "T13", None),
])
def test_slot_map_gives_type_by_slot_and_shank_without_directory(machine, slot, expected):
    kinds = [ToolKind(id=i + 1, name=n) for i, n in enumerate(SHOP_KINDS)]
    kind = tool_changes.slot_kind(kinds, slot, machine)
    assert (kind.name if kind else None) == expected


def test_slot_map_wins_over_directory_and_directory_covers_other_slots():
    zr25 = ToolKind(id=1, name="Циркон 6*2,5")
    wrong = ToolKind(id=2, name="Свій", sc_names="T13,T88")
    sc = MachineToolEvent(machine_id=1, place=5, kind="remaining_up", at=datetime(2026, 12, 8),
                          before_json='{"tool_names": "T13/T40/T50"}', after_json="{}")
    assert tool_changes.kind_for_event(sc, [zr25, wrong], "250i-Sec") is zr25
    other = MachineToolEvent(machine_id=1, place=5, kind="remaining_up", at=datetime(2026, 12, 8),
                             before_json='{"tool_names": "T88"}', after_json="{}")
    assert tool_changes.kind_for_event(other, [zr25, wrong], "250i-Sec") is wrong
    # RemiCORE: гніздо 14 на Boris без опису й без довідника.
    zr1 = ToolKind(id=3, name="Циркон 6*1")
    ini = MachineToolEvent(machine_id=1, place=14, kind="counter_reset", at=datetime(2026, 12, 8),
                           before_json='{"run_hours": 61.2, "tool_names": ""}', after_json='{"run_hours": 0}')
    assert tool_changes.kind_for_event(ini, [zr25, zr1], "350i-Boris") is zr1


def test_sheet_write_reports_missing_block_and_keeps_waiting(db_session):
    from app.services import tool_sheet

    _machine(db_session, "250i-Sec", 3)
    kind = ToolKind(name="Циркон 3*0,3")
    db_session.add(kind)
    db_session.commit()
    tool_sheet.set_enabled(db_session, True)
    db_session.commit()
    tool_changes.add_manual(db_session, kind_id=kind.id, machine_id=3, changed_at=datetime(2026, 12, 8, 10),
                            hours=10, operator="R", note="", user_id=None)
    ws = _sheet_2026()
    report = tool_sheet.push(db_session, open_sheet=lambda db: _FakeSheet(ws))
    assert report["записано"] == 0 and "немає блоку «Циркон 3*0,3»" in report["помилки"][0]
    assert ws.writes == [] and len(tool_sheet.waiting(db_session)) == 1
    assert tool_sheet.last_report(db_session)["помилки"]


def test_sheet_write_adopts_a_row_whose_reply_was_lost(db_session):
    """Google записав, а відповідь загубилась: той самий рядок уже останній."""
    from app.services import tool_sheet

    _machine(db_session, "250i-Sec", 3)
    kind = ToolKind(name="Циркон 6*2,5")
    db_session.add(kind)
    db_session.commit()
    tool_sheet.set_enabled(db_session, True)
    db_session.commit()
    change = tool_changes.add_manual(db_session, kind_id=kind.id, machine_id=3,
                                     changed_at=datetime(2026, 12, 8, 10), hours=87, operator="St",
                                     note="", user_id=None)
    ws = _sheet_2026()
    ws.values.append(["08/12/26", "87", "250i-Sec", "St"])
    assert tool_sheet.push(db_session, open_sheet=lambda db: _FakeSheet(ws))["записано"] == 1
    assert ws.writes == []
    db_session.refresh(change)
    assert change.import_key == "2026:0:4"


def test_sheet_write_turns_permission_error_into_plain_words(db_session):
    from app.services import tool_sheet

    _machine(db_session, "250i-Sec", 3)
    kind = ToolKind(name="Циркон 6*2,5")
    db_session.add(kind)
    db_session.commit()
    tool_sheet.set_enabled(db_session, True)
    db_session.commit()
    tool_changes.add_manual(db_session, kind_id=kind.id, machine_id=3, changed_at=datetime(2026, 12, 8, 10),
                            hours=87, operator="St", note="", user_id=None)
    ws = _sheet_2026()

    def deny(**kw):
        raise RuntimeError("APIError: [403]: The caller does not have permission PERMISSION_DENIED")

    ws.update = deny
    report = tool_sheet.push(db_session, open_sheet=lambda db: _FakeSheet(ws))
    assert report["записано"] == 0 and "роль «Редактор»" in report["помилки"][0]


def test_admin_turns_sheet_write_on_and_off(app_db):  # noqa: F811
    from app.services import tool_sheet

    app, session_factory = app_db
    client = MiniClient(app)
    client.login(*ADMIN)
    status, _, html = client.post("/tools/settings/sheet", {"action": "on"})
    assert status == 200 and "Пише заміни з 08.12.26" in html
    with session_factory() as db:
        assert tool_sheet.enabled_since(db) is not None
    status, _, html = client.post("/tools/settings/sheet", {"action": "off"})
    assert status == 200 and "Пише заміни з" not in html
    with session_factory() as db:
        assert tool_sheet.enabled_since(db) is None
    client.login(*OPERATOR)
    status, _, _ = client.post("/tools/settings/sheet", {"action": "on"})
    assert status in (302, 303, 403)


def test_two_identical_changes_get_two_rows(db_session):
    from app.services import tool_sheet

    _machine(db_session, "250i-Sec", 3)
    kind = ToolKind(name="Циркон 6*2,5")
    db_session.add(kind)
    db_session.commit()
    tool_sheet.set_enabled(db_session, True)
    db_session.commit()
    for _ in range(2):
        tool_changes.add_manual(db_session, kind_id=kind.id, machine_id=3, changed_at=datetime(2026, 12, 8, 10),
                                hours=87, operator="St", note="", user_id=None)
    ws = _sheet_2026()
    assert tool_sheet.push(db_session, open_sheet=lambda db: _FakeSheet(ws))["записано"] == 2
    assert [w[0] for w in ws.writes] == ["A5:D5", "A6:D6"]


def test_row_already_owned_in_crm_is_reported_not_overwritten(db_session):
    """У таблиці рядки видалили: наступний порожній рядок у CRM уже чийсь."""
    from app.services import tool_sheet

    _machine(db_session, "250i-Sec", 3)
    kind = ToolKind(name="Циркон 6*2,5")
    db_session.add(kind)
    db_session.commit()
    db_session.add(ToolChange(kind_id=kind.id, changed_at=datetime(2026, 10, 30), source="import",
                              import_key="2026:0:4", created_at=datetime(2026, 11, 1)))
    tool_sheet.set_enabled(db_session, True)
    db_session.commit()
    tool_changes.add_manual(db_session, kind_id=kind.id, machine_id=3, changed_at=datetime(2026, 12, 8, 10),
                            hours=87, operator="St", note="", user_id=None)
    ws = _sheet_2026()
    report = tool_sheet.push(db_session, open_sheet=lambda db: _FakeSheet(ws))
    assert report["записано"] == 0 and "рядки зсунуто" in report["помилки"][0]
    assert ws.writes == [] and len(tool_sheet.waiting(db_session)) == 1


def test_remicore_without_description_matches_by_slot_number(db_session):
    """350i_Titan: опис у ToolProperties.INI порожній — тип за номером гнізда
    (власник 08.12.26: T13 завжди 6*2,5 zr, T14 — 6*1 zr)."""
    _machine(db_session, "350i_Titan", 5)
    text = INI.replace("ToolDescription=2,5mm Zr-Al RADIUS imes-icore", "ToolDescription=")
    tool_watch.observe(db_session, 5, tool_watch.parse_ini(text), T0)
    events = tool_watch.observe(db_session, 5, tool_watch.parse_ini(_reset(text, "013", "00:00:00")), T1)
    made = tool_changes.record_events(db_session, 5, events)
    assert made[0].kind_id is None and made[0].kind_label == "T13"
    # Адмін дописав T13 у довідник — записана заміна підхоплюється, нова теж.
    kind = ToolKind(name="Циркон 6*2,5", sc_names="T13")
    db_session.add(kind)
    db_session.commit()
    assert tool_changes.rematch_unknown(db_session) == 1
    db_session.refresh(made[0])
    assert made[0].kind_id == kind.id
    events = tool_watch.observe(db_session, 5, tool_watch.parse_ini(_reset(text, "013", "05:00:00")), datetime(2026, 12, 8, 11))
    events = tool_watch.observe(db_session, 5, tool_watch.parse_ini(_reset(text, "013", "00:01:00")), datetime(2026, 12, 8, 12))
    again = tool_changes.record_events(db_session, 5, events)
    assert again and again[0].kind_id == kind.id and again[0].hours == pytest.approx(5.0)


def test_watcher_pass_rematches_unknown_even_with_cyrillic_t(db_session, monkeypatch):
    """08.12.26, Titan: «Т13» вписано з української розкладки — тип не впізнався.
    Прохід спостерігача сам перезіставляє заміни без типу, без кнопки."""
    from contextlib import contextmanager
    from types import SimpleNamespace

    _machine(db_session, "350i_Titan", 5)
    text = INI.replace("ToolDescription=2,5mm Zr-Al RADIUS imes-icore", "ToolDescription=")
    tool_watch.observe(db_session, 5, tool_watch.parse_ini(text), T0)
    events = tool_watch.observe(db_session, 5, tool_watch.parse_ini(_reset(text, "013", "00:00:00")), T1)
    made = tool_changes.record_events(db_session, 5, events)
    assert made[0].kind_id is None
    kind = ToolKind(name="Циркон 6*2,5", sc_names="Т13")   # кирилична Т, як у старому записі
    db_session.add(kind)
    db_session.commit()
    monkeypatch.setattr("app.services.machines.target_of", lambda m: SimpleNamespace(is_agent=False))

    @contextmanager
    def factory():
        yield db_session

    tool_watch.run_once(factory, now=T1, now_ts=0.0)
    db_session.refresh(made[0])
    assert made[0].kind_id == kind.id


def test_description_still_wins_over_slot_number(db_session):
    _machine(db_session)
    by_desc = ToolKind(name="Циркон 6*2,5", ini_match="2,5mm Zr-Al")
    by_slot = ToolKind(name="Інша", sc_names="T13")
    db_session.add_all([by_desc, by_slot])
    db_session.commit()
    tool_watch.observe(db_session, 7, tool_watch.parse_ini(INI), T0)
    events = tool_watch.observe(db_session, 7, tool_watch.parse_ini(_reset(INI, "013", "00:02:10")), T1)
    assert tool_changes.record_events(db_session, 7, events)[0].kind_id == by_desc.id


def test_settings_access_list_limits_who_configures(app_db):  # noqa: F811
    """Власник 08.12.26: налаштування «Фрез» — «я + кого я додам»."""
    from app.models import User

    app, session_factory = app_db
    with session_factory() as db:
        admin = db.scalar(select(User).where(User.username == ADMIN[0]))
        other = User(username="other_admin", password_hash=admin.password_hash, role="адмін")
        db.add(other)
        db.commit()
        admin_id = admin.id
    client = MiniClient(app)
    client.login(*ADMIN)
    # Порожній список — усі адміни; себе прибрати не можна.
    status, _, _ = client.post("/tools/settings/access", {"on": "999999"})
    assert status == 204
    status, _, html = client.post("/tools/settings/access", {"on": str(admin_id)})
    assert status == 200
    assert "бачать і змінюють лише відмічені" in html
    with session_factory() as db:
        assert tool_changes.settings_people(db) == [admin_id]
    status, _, html = client.get("/tools?tab=settings")
    assert status == 200 and "Хто керує налаштуваннями" in html
    other_client = MiniClient(app)
    other_client.login("other_admin", ADMIN[1])
    status, _, html = other_client.get("/tools?tab=settings")
    assert status == 200 and "Хто керує налаштуваннями" not in html and "tab=settings" not in html
    status, _, _ = other_client.post("/tools/settings/rule", {"key": "reset", "mode": "off"})
    assert status == 403


def test_mcp_tool_changes_says_why_each_change_is_not_in_the_sheet(db_session):
    from app.services import tool_sheet
    from app.services.mcp_tools_machine_files import tool_tool_changes

    _machine(db_session, "350i-Boris", 3)
    kind = ToolKind(name="Циркон 6*2,5")
    db_session.add(kind)
    db_session.commit()
    done = tool_changes.add_manual(db_session, kind_id=kind.id, machine_id=3, changed_at=datetime(2026, 12, 8, 9),
                                   hours=40, operator="R", note="", user_id=None)
    done.import_key = "2026:0:9"
    tool_changes.add_manual(db_session, kind_id=kind.id, machine_id=3, changed_at=datetime(2026, 12, 8, 10),
                            hours=41, operator="R", note="", user_id=None)
    db_session.add(ToolChange(kind_label="T77", machine_id=3, machine_label="350i-Boris", source="machine",
                              changed_at=datetime(2026, 12, 8, 11), created_at=datetime.now()))
    db_session.commit()
    tool_sheet.set_enabled(db_session, True)
    db_session.commit()
    out = tool_tool_changes(db_session, {})
    states = sorted(r["стан"] for r in out["заміни"])
    assert states == ["тип не впізнано", "у таблиці (2026:0:9)", "чекає запису (див. звіт)"]
    assert out["запис_у_таблицю"] == "з 08.12.26" and out["чекають"] == 1
    tool_sheet.set_enabled(db_session, False)
    db_session.commit()
    assert "вимкнено" in tool_tool_changes(db_session, {})["запис_у_таблицю"]


def test_access_list_of_only_inactive_people_falls_back_to_admins(db_session):
    from app.models import User

    owner = User(username="owner", full_name="Owner", role="адмін", password_hash="x", is_active=True)
    other = User(username="admin2", full_name="Admin 2", role="адмін", password_hash="x", is_active=True)
    db_session.add_all([owner, other])
    db_session.commit()
    tool_changes.set_settings_people(db_session, [owner.id], owner)
    db_session.commit()
    assert tool_changes.can_configure(db_session, owner) and not tool_changes.can_configure(db_session, other)
    owner.is_active = False
    db_session.commit()
    assert tool_changes.can_configure(db_session, other)


def test_confirm_unknown_change_without_type_is_refused(db_session):
    _machine(db_session, "350i-Boris", 3)
    change = ToolChange(kind_label="T77", machine_id=3, machine_label="350i-Boris", source="machine",
                        changed_at=datetime(2026, 12, 8, 11), created_at=datetime.now())
    db_session.add(change)
    db_session.commit()
    with pytest.raises(ValueError, match="оберіть тип"):
        tool_changes.confirm(db_session, change.id, None, None)


@pytest.mark.parametrize("before, hours", [
    ({"service_life": 70.0, "remaining": 12.5}, 57.5),
    ({"service_life": 25.0, "remaining": 25.0}, 0.0),
    ({"service_life": 70.0, "remaining": None}, None),
    ({"service_life": 10.0, "remaining": 12.0}, None),
    ({}, None),
])
def test_smartcontrol_hours_are_limit_minus_remaining_before_change(before, hours):
    assert tool_changes.sc_worked_hours(before) == hours
