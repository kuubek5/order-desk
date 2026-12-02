"""Обладнання, етап Ф2: регламент ТО і лічильники з телеметрії.

Що стережемо (EQUIPMENT_BRIEF.md §2 п.7, §4.2–4.3, §11):
* лічильник — лише з показів: години фрезерування, цикли печі, шари SLM;
  розрив у показах не вигадує роботу; верстат без відсотка — «не знаємо»;
* денний рядок, старший за вчора, не перераховується (покази живуть 30 днів —
  перерахунок після прибирання дав би нуль);
* стартові пункти — ЧЕРНЕТКА і не нагадують, доки адмін не підтвердить;
* «✓ Виконано» — один клік = запис із пунктом, і строк пункту починається знову;
  видалений запис строк повертає;
* знімок лічильника в записі не «вручну», поки людина його не змінила;
* права: «✓ Виконано» — записи, регламент — адмін; бейдж рейки рахує те саме,
  що банер.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import select

from app.models import Equipment, EquipmentRuntimeDay, Machine, MachineReading, MaintenancePlan, User
from app.services import equipment as eqs
from app.services import equipment_plan as eqp
from app.services import equipment_runtime as rt
from tests.test_equipment import (  # noqa: F401 — фікстури й помічники Ф1
    ADMIN, OPER, _grant, _journal_in_tmp, _login, _user, app_db,
)

NOW = datetime(2026, 12, 1, 15, 30)


def _machine_eq(db, name="250i-Sec", kind="mill", host="10.0.0.9"):
    m = Machine(name=name, host=host, created_at=NOW)
    db.add(m)
    db.flush()
    e = Equipment(kind=kind, name=name, machine_id=m.id, created_at=NOW)
    db.add(e)
    db.flush()
    return m, e


def _read(db, host, at, **fields):
    db.add(MachineReading(host=host, captured_at=at, **fields))


# ── Згортка показів ─────────────────────────────────────────────────────────


def test_mill_hours_count_only_running_steps_and_skip_gaps():
    t0 = datetime(2026, 12, 1, 8, 0)
    rows = [
        (t0, 10, "a.iso", None),
        (t0 + timedelta(minutes=1), 20, "a.iso", None),          # 1 хв роботи
        (t0 + timedelta(minutes=2), 100, "a.iso", None),         # 1 хв роботи
        (t0 + timedelta(minutes=30), 100, "a.iso", None),        # стоїть на 100 % — не рахується
        (t0 + timedelta(minutes=31), 5, "b.iso", None),          # 1 хв на 100 % — ні
        (t0 + timedelta(minutes=90), 50, "b.iso", None),         # розрив 59 хв — не вигадуємо
        (t0 + timedelta(minutes=91), None, None, "timeout"),     # 1 хв роботи до обриву
    ]
    tally = rt.tally_mill(rows)
    assert sum(tally.hours[t0.date()]) == pytest.approx(3 / 60)
    assert tally.known[t0.date()] is True


def test_mill_without_percent_is_unknown_not_zero():
    t0 = datetime(2026, 12, 1, 8, 0)
    tally = rt.tally_mill([(t0, None, "a.iso", None), (t0 + timedelta(minutes=1), None, "a.iso", None)])
    assert tally.known[t0.date()] is False


def test_furnace_cycles_count_transitions_into_run():
    from app.furnace_ocr import STATUS_RUN, STATUS_WAIT

    t0 = datetime(2026, 12, 1, 17, 0)
    rows = [
        (t0, STATUS_WAIT, None),
        (t0 + timedelta(minutes=1), STATUS_RUN, None),     # цикл 1
        (t0 + timedelta(minutes=2), "?", None),            # невідомий — не рве
        (t0 + timedelta(minutes=3), STATUS_RUN, None),
        (t0 + timedelta(minutes=4), None, "no frame"),     # кадр не знявся
        (t0 + timedelta(minutes=5), STATUS_RUN, None),
        (t0 + timedelta(minutes=6), STATUS_WAIT, None),
        (t0 + timedelta(minutes=7), STATUS_RUN, None),     # цикл 2
    ]
    assert sum(rt.tally_furnace(rows).hours[t0.date()]) == 2


def test_slm_layers_count_increments_and_new_print_but_not_jumps():
    t0 = datetime(2026, 12, 1, 9, 0)
    rows = [
        (t0, 10, None),
        (t0 + timedelta(minutes=1), 15, None),     # +5
        (t0 + timedelta(minutes=2), 2015, None),   # хибне читання — не рахується
        (t0 + timedelta(minutes=3), 20, None),     # спад → «новий друк» на 20 шарів
        (t0 + timedelta(minutes=4), 22, None),     # +2
    ]
    assert sum(rt.tally_layers(rows).hours[t0.date()]) == 27


def test_refresh_keeps_old_days_after_readings_are_pruned(db_session):
    db = db_session
    m, eq = _machine_eq(db)
    old = NOW - timedelta(days=5)
    for minute in range(61):
        _read(db, m.host, old.replace(hour=10, minute=0) + timedelta(minutes=minute), percent=50, iso_name="a.iso")
    db.commit()
    assert rt.refresh(db, NOW) > 0
    row = db.scalars(select(EquipmentRuntimeDay).where(EquipmentRuntimeDay.day == old.date())).one()
    assert row.value == pytest.approx(1.0) and row.unit == "h" and row.known

    # Покази прибрано (30-денне зберігання) — день лишається, не стає нулем.
    db.query(MachineReading).delete()
    db.commit()
    rt.refresh(db, NOW)
    db.refresh(row)
    assert row.value == pytest.approx(1.0)
    counter = rt.counter(db, eq, NOW)
    assert counter is not None and counter.total == pytest.approx(1.0) and counter.since_day == old.date()


def test_used_since_takes_only_the_rest_of_the_anchor_day(db_session):
    db = db_session
    _m, eq = _machine_eq(db)
    hours = [0.0] * 24
    hours[9] = 1.0
    hours[14] = 1.0
    db.add(EquipmentRuntimeDay(equipment_id=eq.id, day=date(2026, 11, 30), unit="h", value=2.0,
                               hours_json=json.dumps(hours), known=True, computed_at=NOW))
    db.add(EquipmentRuntimeDay(equipment_id=eq.id, day=date(2026, 12, 1), unit="h", value=3.0,
                               hours_json=json.dumps([0.0] * 23 + [3.0]), known=True, computed_at=NOW))
    db.commit()
    # Запис о 12:00 30.11: ранкова година вже не рахується, 14-та й наступний день — так.
    assert rt.used_since(db, eq, "h", datetime(2026, 11, 30, 12, 0)) == pytest.approx(4.0)


def test_limu_without_machine_has_no_counter(db_session):
    db = db_session
    eq = Equipment(kind="slm", name="Limu", created_at=NOW)
    db.add(eq)
    db.flush()
    assert rt.telemetry_unit(eq) is None and rt.counter(db, eq) is None
    assert eqp.allowed_measures(eq) == {"days": "за календарем"}


# ── Регламент ───────────────────────────────────────────────────────────────


def test_starters_are_drafts_and_do_not_remind(db_session):
    db = db_session
    user = _user(db, "Адмін", "адмін")
    _m, eq = _machine_eq(db)
    added = eqp.add_starters(db, eq, user, now=NOW - timedelta(days=400))
    db.commit()
    assert added == len(eqp.STARTERS["mill"])
    assert eqp.add_starters(db, eq, user) == 0, "вдруге стартові не додаються"
    items = eqp.statuses(db, eq, NOW)
    assert {s.tone for s in items} <= {"draft"}, "чернетка не має кольору строку"
    assert eqp.attention(db, NOW) == {}, "чернетка не нагадує"


def test_limu_starters_fall_back_to_calendar(db_session):
    db = db_session
    eq = Equipment(kind="slm", name="Limu", created_at=NOW)
    db.add(eq)
    db.flush()
    eqp.add_starters(db, eq, None, now=NOW)
    assert {p.measure for p in eqp.plans_of(db, eq.id)} == {"days"}


def _plan(db, eq, user, **over):
    data = {"title": "Чистка камери", "measure": "days", "interval": 7.0, "warn_before": 1.0,
            "instruction": "", "start_on": None}
    data.update(over)
    return eqp.create_plan(db, eq, data, user, now=NOW - timedelta(days=10))


def test_calendar_plan_goes_soon_then_overdue_and_reminds(db_session):
    db = db_session
    user = _user(db, "Адмін", "адмін")
    _m, eq = _machine_eq(db)
    plan = _plan(db, eq, user, start_on=date(2026, 11, 25))
    db.commit()
    s = eqp.status_of(db, plan, eq, NOW)                  # 6.6 дня з 7: «скоро»
    assert s.tone == "soon" and s.due == date(2026, 12, 2)
    s = eqp.status_of(db, plan, eq, NOW + timedelta(days=2))
    assert s.tone == "over" and s.label.startswith("прострочено")
    assert eqp.attention(db, NOW + timedelta(days=2)) == {eq.id: "over"}
    assert [r["status"].plan.id for r in eqp.attention_rows(db, NOW + timedelta(days=2))] == [plan.id]


def test_retired_or_untracked_equipment_does_not_remind(db_session):
    db = db_session
    user = _user(db, "Адмін", "адмін")
    _m, eq = _machine_eq(db)
    _plan(db, eq, user, start_on=date(2026, 10, 1))
    eq.tracked = False
    db.commit()
    assert eqp.attention(db, NOW) == {}


def test_done_click_writes_entry_and_restarts_the_term(db_session):
    db = db_session
    user = _user(db, "Стас")
    _m, eq = _machine_eq(db)
    plan = _plan(db, eq, user, start_on=date(2026, 11, 1))
    db.add(EquipmentRuntimeDay(equipment_id=eq.id, day=date(2026, 11, 30), unit="h", value=12.5,
                               hours_json=json.dumps([0.0] * 23 + [12.5]), known=True, computed_at=NOW))
    db.commit()
    assert eqp.status_of(db, plan, eq, NOW).tone == "over"

    entry = eqp.mark_done(db, plan, eq, user, now=NOW)
    db.commit()
    assert entry.plan_id == plan.id and entry.kind == "planned" and entry.title == plan.title
    assert entry.performer_id == user.id
    assert entry.runtime_value == pytest.approx(12.5) and entry.runtime_unit == "h"
    assert entry.runtime_manual is False, "знімок лічильника — не ручне значення"
    s = eqp.status_of(db, plan, eq, NOW)
    assert s.tone == "ok" and s.done is not None and s.done.id == entry.id

    # Видалений запис строк не закриває.
    eqs.delete_entry(db, entry, "помилково натиснули", user)
    db.commit()
    assert eqp.status_of(db, plan, eq, NOW).tone == "over"


def test_edited_entry_keeps_closing_the_plan(db_session):
    db = db_session
    user = _user(db, "Стас")
    _m, eq = _machine_eq(db)
    plan = _plan(db, eq, user, start_on=date(2026, 11, 1))
    entry = eqp.mark_done(db, plan, eq, user, now=NOW)
    db.commit()
    form = {"kind": "planned", "title": plan.title, "description": "дописав деталі",
            "started_at": NOW.strftime("%Y-%m-%dT%H:%M"), "plan_id": str(plan.id)}
    eqs.edit_entry(db, entry, eqs.entry_input(form, eq), user)
    db.commit()
    s = eqp.status_of(db, plan, eq, NOW)
    assert s.tone == "ok" and s.done is not None and s.done.supersedes_id == entry.id


def test_hours_plan_estimates_due_date_from_pace(db_session):
    db = db_session
    user = _user(db, "Адмін", "адмін")
    _m, eq = _machine_eq(db)
    plan = _plan(db, eq, user, measure="h", interval=100.0, warn_before=10.0, start_on=date(2026, 11, 17))
    for back in range(14):
        day = NOW.date() - timedelta(days=back)
        db.add(EquipmentRuntimeDay(equipment_id=eq.id, day=day, unit="h", value=5.0,
                                   hours_json=json.dumps([5.0] + [0.0] * 23), known=True, computed_at=NOW))
    db.commit()
    s = eqp.status_of(db, plan, eq, NOW)
    assert s.used == pytest.approx(70.0) and s.tone == "ok"
    assert s.due_estimated and s.due == date(2026, 12, 7), "30 год при 5 год/день — через 6 днів"
    assert "≈ 07.12" in s.label


def test_hours_plan_waits_when_telemetry_has_no_percent(db_session):
    db = db_session
    user = _user(db, "Адмін", "адмін")
    _m, eq = _machine_eq(db)
    plan = _plan(db, eq, user, measure="h", interval=100.0, warn_before=10.0)
    db.add(EquipmentRuntimeDay(equipment_id=eq.id, day=NOW.date(), unit="h", value=0.0,
                               hours_json=json.dumps([0.0] * 24), known=False, computed_at=NOW))
    db.commit()
    assert eqp.status_of(db, plan, eq, NOW).tone == "nodata"
    assert eqp.attention(db, NOW) == {}


def test_plan_input_rejects_telemetry_measure_without_telemetry_and_bad_warn(db_session):
    db = db_session
    eq = Equipment(kind="slm", name="Limu", created_at=NOW)
    db.add(eq)
    db.flush()
    with pytest.raises(eqp.PlanError, match="телеметрії"):
        eqp.plan_input({"title": "Ракель", "measure": "layers", "interval": "100"}, eq)
    with pytest.raises(eqp.PlanError, match="менше"):
        eqp.plan_input({"title": "Фільтр", "measure": "days", "interval": "10", "warn_before": "10"}, eq)


def test_runtime_auto_unchanged_is_not_manual_changed_is(db_session):
    db = db_session
    _m, eq = _machine_eq(db)
    base = {"kind": "repair", "started_at": "2026-12-01T10:00", "runtime_unit": "h"}
    same = eqs.entry_input({**base, "runtime_value": "120.5", "runtime_auto": "120.5"}, eq)
    changed = eqs.entry_input({**base, "runtime_value": "130", "runtime_auto": "120.5"}, eq)
    typed = eqs.entry_input({**base, "runtime_value": "130"}, eq)
    assert (same.runtime_manual, changed.runtime_manual, typed.runtime_manual) == (False, True, True)


def test_journal_payload_carries_plans(db_session):
    db = db_session
    user = _user(db, "Стас")
    _m, eq = _machine_eq(db)
    plan = _plan(db, eq, user)
    eqp.mark_done(db, plan, eq, user, now=NOW)
    db.commit()
    payload = eqs.journal_payload(db, eq, "250i-Sec")
    assert payload["plans"][0]["title"] == plan.title
    assert payload["entries"][0]["plan_id"] == plan.id and payload["entries"][0]["plan"] == plan.title
    assert "Пункт регламенту" in eqs.journal_csv(db, eq)


# ── HTTP ────────────────────────────────────────────────────────────────────


def _setup_plan(session_factory, start_on=date(2026, 1, 1)):
    with session_factory() as db:
        eqs.ensure_passports(db)
        db.commit()
        eq = db.scalars(select(Equipment)).first()
        admin = db.scalars(select(User).where(User.username == ADMIN[0])).one()
        plan = eqp.create_plan(db, eq, {"title": "Чистка камери", "measure": "days", "interval": 7.0,
                                        "warn_before": 1.0, "instruction": "", "start_on": start_on}, admin)
        db.commit()
        return eq.id, plan.id


def test_done_requires_write_level_and_admin_owns_the_plan(app_db):  # noqa: F811
    app, session_factory = app_db
    eq_id, plan_id = _setup_plan(session_factory)
    hx = {"HX-Request": "true"}

    _grant(session_factory, eqs.VIEW)
    client = _login(app, OPER)
    status, _, html = client.get(f"/equipment/{eq_id}?tab=plan")
    assert status == 200 and "Чистка камери" in html and "✓ Виконано" not in html
    status, _, _ = client.post(f"/equipment/plans/{plan_id}/done", {}, headers=hx)
    assert status == 403

    _grant(session_factory, eqs.WRITE)
    status, _, _ = client.post(f"/equipment/plans/{plan_id}/done", {}, headers=hx)
    assert status == 200
    status, _, _ = client.post(f"/equipment/{eq_id}/plans", {"title": "X", "measure": "days", "interval": "5"},
                               headers=hx)
    assert status == 403, "регламент складає лише адмін розділу"
    with session_factory() as db:
        entries = eqs.current_entries(db, eq_id)
        assert [e.plan_id for e in entries] == [plan_id]


def test_rail_badge_and_banner_show_overdue_equipment(app_db):  # noqa: F811
    app, session_factory = app_db
    eq_id, plan_id = _setup_plan(session_factory)
    client = _login(app, ADMIN)
    status, _, html = client.get("/equipment")
    assert status == 200
    assert 'title="Потребує ТО: 1"' in html, "бейдж рейки"
    assert 'id="eqp-attn"' in html and "Чистка камери" in html and "прострочено" in html
    assert "ТО прострочено" in html, "мітка в списку"

    status, _, html = client.post(f"/equipment/plans/{plan_id}/done", {}, headers={"HX-Request": "true"})
    assert status == 200
    assert 'id="eqp-attn"' in html and 'hx-swap-oob="true"' in html
    status, _, html = client.get("/discs")
    assert 'title="Потребує ТО:' not in html, "після «✓ Виконано» бейдж зникає"


def test_admin_adds_starters_and_confirms(app_db):  # noqa: F811
    app, session_factory = app_db
    with session_factory() as db:
        eqs.ensure_passports(db)
        db.commit()
        eq_id = db.scalars(select(Equipment)).first().id
    client = _login(app, ADMIN)
    hx = {"HX-Request": "true"}
    status, _, html = client.post(f"/equipment/{eq_id}/plans/starters", {}, headers=hx)
    assert status == 200 and "чернетка" in html
    with session_factory() as db:
        plans = db.scalars(select(MaintenancePlan).where(MaintenancePlan.equipment_id == eq_id)).all()
        assert plans and {p.state for p in plans} == {"draft"}
    status, _, _ = client.post(f"/equipment/{eq_id}/plans/confirm-all", {}, headers=hx)
    assert status == 200
    with session_factory() as db:
        plans = db.scalars(select(MaintenancePlan).where(MaintenancePlan.equipment_id == eq_id)).all()
        assert {p.state for p in plans} == {"confirmed"} and all(p.confirmed_by_id for p in plans)


def test_due_in_another_year_shows_the_year(db_session):
    db = db_session
    user = _user(db, "Адмін", "адмін")
    _m, eq = _machine_eq(db)
    plan = _plan(db, eq, user, interval=60.0, warn_before=5.0, start_on=date(2026, 12, 1))
    db.commit()
    s = eqp.status_of(db, plan, eq, NOW)
    assert s.due == date(2027, 1, 30) and s.due_text == "30.01.27" and s.label.endswith("30.01.27")


# ── Стартові пункти за виробником (власник 02.12.26) ────────────────────────


def _starter_plans(db, name, *, portrait=""):
    m, eq = _machine_eq(db, name=name, host=f"10.0.1.{db.query(Machine).count() + 1}")
    m.portrait_model = portrait
    eqp.add_starters(db, eq, None, now=NOW)
    return {p.title: p for p in eqp.plans_of(db, eq.id)}


def test_mill_starters_follow_the_manufacturer_calendar(db_session):
    """IMES_MANUALS_NOTES.md §1: годин шпинделя виробник не дає — усе в днях."""
    plans = _starter_plans(db_session, "350i-Boris")
    by_word = {word: next(p for t, p in plans.items() if word in t) for word in (
        "Цанга", "Водовідділювач", "вентилятора", "Калібрувальне", "Заземлення", "Сервіс", "МОР")}
    assert {w: p.interval for w, p in by_word.items()} == {
        "Цанга": 7, "Водовідділювач": 1, "вентилятора": 7, "Калібрувальне": 30,
        "Заземлення": 182, "Сервіс": 182, "МОР": 14}
    assert {p.measure for p in plans.values()} == {"days"}
    assert {p.state for p in plans.values()} == {eqp.DRAFT}
    assert "після поломки фрези" in by_word["Цанга"].title
    assert "365" in by_word["Сервіс"].instruction, "при одній зміні адмін ставить 12 місяців"


def test_starter_points_to_the_manual_page_of_its_series(db_session):
    db = db_session
    plans_350 = _starter_plans(db, "350i-Boris")
    plans_150 = _starter_plans(db, "150i-Olejka")
    plans_loader = _starter_plans(db, "Loader", portrait="350i-loader")
    collet = "Цанга й конус шпинделя — щотижня й після поломки фрези"
    assert "Посібник оператора 350i (OM), с. 140" in plans_350[collet].instruction
    assert "Посібник оператора 150i (OM), с. 112" in plans_150[collet].instruction
    assert "350i (OM), с. 140" in plans_loader[collet].instruction, "Loader — серія 350i"
    calib = next(p for t, p in plans_150.items() if "Калібрувальне" in t)
    assert "с. 110" in calib.instruction


def test_dry_machine_gets_no_coolant_item(db_session):
    plans = _starter_plans(db_session, "250i-dry")
    assert not any("МОР" in t for t in plans)
    assert len(plans) == len(eqp.STARTERS["mill"]) - 1


def test_existing_drafts_are_never_rewritten(db_session):
    db = db_session
    _m, eq = _machine_eq(db, name="250i-Old", host="10.0.2.1")
    db.add(MaintenancePlan(equipment_id=eq.id, title="Чистка цанги й конуса шпинделя", measure="h",
                           interval=60, warn_before=10, state=eqp.DRAFT, active=True, sort_order=0,
                           created_at=NOW))
    db.flush()
    assert eqp.add_starters(db, eq, None, now=NOW) == 0
    plans = eqp.plans_of(db, eq.id)
    assert [(p.title, p.measure, p.interval) for p in plans] == [("Чистка цанги й конуса шпинделя", "h", 60)]
