"""Сторож матеріалу (`app/services/material_guard.py`, MATERIAL_GUARD_BRIEF.md).

Червона картка, коли диск програми не той, що замовлено. Випадки — зі звірки
цеху 18.11.26 (`kmill_disc_check days=7`): висота в межах похибки усадки
картки НЕ дає; збіг Sum3D ID з роботою кількох днів тому — теж ні;
Emotions ↔ Z-Nature і A4 ↔ A3.5 — дає; «Погодити весь диск» — для невірно
названого Monolith «A4» x05."""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta

import pytest
from sqlalchemy.orm import Session

from app.models import ActionLog, MachineReading, MaterialGuardAck, Order, User
from app.services import disc_check
from app.services import material_guard as mg
from tests.asgi_client import MiniClient
from tests.test_settings_slabs_render import ADMIN, OPERATOR, app_db  # noqa: F401 — фікстура

NOW = datetime(2026, 11, 18, 4, 0)
TAB = "17.11.26"


@pytest.fixture(autouse=True)
def _fresh_cache():
    mg.invalidate()
    yield
    mg.invalidate()


_REAL_SUM3D_JOBS = mg._sum3d_jobs


@pytest.fixture(autouse=True)
def sum3d_journal(monkeypatch):
    """Журнал Sum3D у тестах — лише те, що тест поклав сам (справжні журнали
    на ПК розробника сторожа не стосуються)."""
    jobs: list = []
    monkeypatch.setattr(mg, "_sum3d_jobs", lambda block=False: list(jobs))
    return jobs


def _job(at: datetime, blank: str, items: int = 1):
    from app.services.disc_history import Job

    return Job(at=at, project=at.strftime("%Y-%m-%d_%H-%M-%S"), machine="", blank=blank,
               thickness=0.0, shrink=1.25, items=items)


@pytest.fixture
def tracks(tmp_path, monkeypatch):
    """Кеш слідів програм — як його пише `program_tracks` (без тек верстатів)."""
    folder = tmp_path / "program_tracks"
    folder.mkdir()
    from app.services import program_tracks

    monkeypatch.setattr(program_tracks, "cache_dir", lambda: folder)
    monkeypatch.setattr(program_tracks, "known_folders", lambda db: [])
    return folder


def _track(folder, name: str, source: str = r"\\250i-sec\programs") -> None:
    (folder / f"{name.lower()}.json").write_text(json.dumps({"name": name, "source": source}), encoding="utf-8")


def _order(db: Session, material: str, sum3d: str, *, tab: str = TAB, client="Маріанна Голій", qty="4") -> Order:
    order = Order(source="sheet_client", client_name=client, material_color=material, quantity=qty,
                  sum3d_id=sum3d, sheet_tab=tab, created_at=NOW - timedelta(hours=3))
    db.add(order)
    db.commit()
    return order


def _disc(name: str) -> disc_check.ProgramDisc:
    disc = disc_check.program_disc(name)
    assert disc is not None
    return disc


# ── Що вважаємо помилкою ────────────────────────────────────────────────────


def test_emotions_vs_z_nature_is_a_line_mismatch(db_session):
    order = _order(db_session, "emo a3", "02-24-01")
    reasons = mg.disc_reasons(_disc("2_16-Z-Nature-A3-x12_2026-11-17_02-24-01.iso"), order)
    assert reasons and reasons[0].startswith("лінія: замовлено Emotions, диск Z-Nature")


def test_wrong_shade_is_caught(db_session):
    order = _order(db_session, "mono a3.5", "16-07-15")
    reasons = mg.disc_reasons(_disc("2_16-Monolith-A4-x05_2026-11-17_16-07-15.iso"), order)
    assert any(r.startswith("колір") for r in reasons)


def test_height_never_raises_a_card(db_session):
    """9 із 20 розбіжностей звірки — висота в межах похибки усадки."""
    order = _order(db_session, "emo a3", "21-59-27")
    order.stl_height_mm = 11.2  # ≈14.0 мм після усадки на диску 14 мм
    db_session.commit()
    assert mg.disc_reasons(_disc("9_14-Emotions-A3-x861PRO_2026-11-17_21-59-27.iso"), order) == []


def test_matching_disc_is_silent(db_session):
    order = _order(db_session, "mono a2", "01-20-28")
    assert mg.disc_reasons(_disc("1_16-Monolith-A2-x26_2026-11-17_01-20-28.iso"), order) == []


def test_old_work_with_the_same_sum3d_id_is_not_matched(db_session):
    """8241 (18.11.26): ПММА 12.11 і цирконієва програма 17.11 з тим самим часом."""
    _order(db_session, "pmma a2", "20-56-55", tab="12.11.26")
    assert mg.orders_on_day(db_session, _disc("2_12-Monolith-A3-5-x14_2026-11-17_20-56-55.iso")) == []


# ── Звідки програми ─────────────────────────────────────────────────────────


def test_program_in_folder_raises_a_card_before_the_machine(db_session, tracks):
    _order(db_session, "emo a3", "02-24-01")
    _track(tracks, "2_16-Z-Nature-A3-x12_2026-11-17_02-24-01.iso")
    alerts = mg.all_alerts(db_session, NOW, use_cache=False)
    assert len(alerts) == 1
    alert = alerts[0]
    assert alert.layer == mg.LAYER_DISC and alert.ordered_label == "Emotions A3"
    assert alert.actual_label == "Z-Nature A3" and alert.where == "тека програм"


def test_program_folder_is_named_after_its_machine(db_session, tracks, monkeypatch):
    """Тека програм відома (Налаштування → Верстати) — картка називає верстат,
    а не «тека програм». (Перша версія брала неіснуюче поле — mypy спіймав.)"""
    from app.services import program_tracks

    monkeypatch.setattr(program_tracks, "known_folders",
                        lambda db: [program_tracks.MachineFolder("250i-Sec", r"\\250i-sec\programs", ".iso")])
    _order(db_session, "emo a3", "02-24-01")
    _track(tracks, "2_16-Z-Nature-A3-x12_2026-11-17_02-24-01.iso", source="\\\\250I-SEC\\Programs\\")
    assert [a.where for a in mg.all_alerts(db_session, NOW, use_cache=False)] == ["250i-Sec"]


def test_machine_reading_is_the_fallback_source(db_session, tracks):
    from app.models import Machine

    db_session.add(Machine(name="250i-Sec", host="192.168.1.113", port=8765, created_at=NOW))
    db_session.add(MachineReading(host="192.168.1.113-8765", captured_at=NOW - timedelta(hours=1),
                                  iso_name="2_16-Monolith-A4-x05_2026-11-17_16-07-15.iso"))
    db_session.commit()
    _order(db_session, "mono a3.5", "16-07-15")
    alerts = mg.all_alerts(db_session, NOW, use_cache=False)
    assert [a.where for a in alerts] == ["250i-Sec"]


def test_old_programs_are_outside_the_window(db_session, tracks):
    import os

    _order(db_session, "emo a3", "02-24-01")
    _track(tracks, "2_16-Z-Nature-A3-x12_2026-11-17_02-24-01.iso")
    old = (NOW - timedelta(hours=mg.RECENT_HOURS + 2)).timestamp()
    for path in tracks.iterdir():
        os.utime(path, (old, old))
    assert mg.all_alerts(db_session, NOW, use_cache=False) == []


# ── Погоджено ───────────────────────────────────────────────────────────────


def test_agree_one_work_hides_only_it_and_leaves_a_trace(db_session, tracks):
    user = User(username="op", password_hash="x")
    db_session.add(user)
    first = _order(db_session, "mono a3.5", "16-07-15")
    second = _order(db_session, "mono a3.5", "16-07-15", client="Неда")
    _track(tracks, "2_16-Monolith-A4-x05_2026-11-17_16-07-15.iso")
    assert len(mg.all_alerts(db_session, NOW, use_cache=False)) == 2
    mg.acknowledge(db_session, user, layer=mg.LAYER_DISC, order_id=first.id,
                   disc_key="16-monolith-a4-x05", whole_disc=False)
    left = mg.all_alerts(db_session, NOW, use_cache=False)
    assert [a.order_id for a in left] == [second.id]
    log = db_session.query(ActionLog).filter_by(order_id=first.id, action_type="material_guard_ack").one()
    assert log.operator_id == user.id and "погоджено цю роботу" in log.note


def test_agree_whole_disc_for_a_misnamed_disc(db_session, tracks):
    """Власник 18.11.26: Monolith «A4» x05 — невірно названий диск (A3.5)."""
    user = User(username="op", password_hash="x")
    db_session.add(user)
    first = _order(db_session, "mono a3.5", "16-07-15")
    _order(db_session, "mono a3.5", "16-07-15", client="Неда")
    _track(tracks, "2_16-Monolith-A4-x05_2026-11-17_16-07-15.iso")
    mg.acknowledge(db_session, user, layer=mg.LAYER_DISC, order_id=first.id,
                   disc_key="16-monolith-a4-x05", whole_disc=True)
    assert mg.all_alerts(db_session, NOW, use_cache=False) == []
    ack = db_session.query(MaterialGuardAck).one()
    assert ack.order_id is None and ack.disc_key == "Цирконій|16-monolith-a4-x05"
    # Нова робота на тому самому диску пізніше — теж без картки.
    _order(db_session, "mono a3.5", "18-00-00", client="R")
    _track(tracks, "3_16-Monolith-A4-x05_2026-11-17_18-00-00.iso")
    assert mg.all_alerts(db_session, NOW, use_cache=False) == []


def test_whole_disc_without_a_disc_is_refused(db_session):
    with pytest.raises(ValueError):
        mg.acknowledge(db_session, None, layer=mg.LAYER_DISC, order_id=1, disc_key="", whole_disc=True)


# ── Перемикачі на оператора ─────────────────────────────────────────────────


def test_operator_sees_only_the_layers_switched_on(db_session, tracks, monkeypatch):
    disc = mg.Alert(layer=mg.LAYER_DISC, order_id=1, client="", quantity="", ordered="", ordered_label="",
                    actual="", actual_label="")
    letter = mg.Alert(layer=mg.LAYER_LETTER, order_id=2, client="", quantity="", ordered="", ordered_label="",
                      actual="", actual_label="")
    monkeypatch.setattr(mg, "all_alerts", lambda db: [disc, letter])
    user = User(username="op", password_hash="x")
    assert mg.alerts_for(db_session, user) == []
    user.material_guard = True
    assert mg.alerts_for(db_session, user) == [disc]
    user.material_guard_letter = True
    assert mg.alerts_for(db_session, user) == [disc, letter]
    user.material_guard = False
    assert mg.alerts_for(db_session, user) == [letter]


# ── Екран ───────────────────────────────────────────────────────────────────


def _alert(**kw) -> mg.Alert:
    base = dict(layer=mg.LAYER_DISC, order_id=7, client="Маріанна Голій", quantity="4", ordered="emo a3",
                ordered_label="Emotions A3", actual="2_16-Z-Nature-A3-x12", actual_label="Z-Nature A3",
                reasons=["лінія: замовлено Emotions, диск Z-Nature"], disc_key="16-z-nature-a3-x12",
                program="2_16-Z-Nature-A3-x12_2026-11-17_02-24-01.iso", where="250i-Sec", seen_at=NOW)
    base.update(kw)
    return mg.Alert(**base)


@pytest.mark.parametrize("view, marker", [("banner", "mguard-banner"), ("card", "mguard-card")])
def test_both_views_render_with_both_buttons(view, marker):
    from app.routers.deps import templates

    html = templates.get_template("_material_guard.html").render(mg_alerts=[_alert()], mg_view=view)
    assert marker in html and 'data-orders="7"' in html
    assert "Відкрити роботу" in html and "Погоджено" in html and "Погодити весь диск" in html
    assert "Z-Nature A3" in html and "Emotions A3" in html


def test_empty_slot_still_tells_queue_js_to_clear_rows():
    from app.routers.deps import templates

    html = templates.get_template("_material_guard.html").render(mg_alerts=[], mg_view="banner")
    assert 'data-orders=""' in html and "mguard-banner" not in html


def test_account_switches_save_only_their_own_field(app_db):  # noqa: F811
    app, factory = app_db
    client = MiniClient(app)
    client.login(*OPERATOR)
    assert client.post("/account/material-guard", {"guard": "on"})[0] == 204
    assert client.post("/account/material-guard", {"view": "card"})[0] == 204
    assert client.post("/account/material-guard", {"letter": "maybe"})[0] == 422
    with factory() as db:
        user = db.query(User).filter_by(username=OPERATOR[0]).one()
        assert user.material_guard is True and user.material_guard_letter is False
        assert user.material_guard_view == "card"
    assert client.post("/account/material-guard", {"guard": "off"})[0] == 204
    with factory() as db:
        user = db.query(User).filter_by(username=OPERATOR[0]).one()
        assert user.material_guard is False and user.material_guard_view == "card"


# ── Доступ від адміна (власник 20.11.26) ────────────────────────────────────


def test_admin_access_overrides_operator_switches(db_session, monkeypatch):
    disc = mg.Alert(layer=mg.LAYER_DISC, order_id=1, client="", quantity="", ordered="", ordered_label="",
                    actual="", actual_label="")
    letter = mg.Alert(layer=mg.LAYER_LETTER, order_id=2, client="", quantity="", ordered="", ordered_label="",
                      actual="", actual_label="")
    monkeypatch.setattr(mg, "all_alerts", lambda db: [disc, letter])
    user = User(username="op", password_hash="x", material_guard=True, material_guard_letter=True)
    # Порожньо (стара база, ніхто не чіпав) = на вибір оператора, як було.
    assert mg.alerts_for(db_session, user) == [disc, letter]
    user.material_guard_access = "deny"
    assert mg.alerts_for(db_session, user) == []
    user.material_guard_access = "force"
    user.material_guard = False
    user.material_guard_letter = False
    # «Завжди» вмикає основну перевірку, але не «лист ↔ вписане».
    assert mg.alerts_for(db_session, user) == [disc]
    user.material_guard_access = "щось"
    assert mg.access_of(user) == mg.ACCESS_CHOICE and mg.alerts_for(db_session, user) == []


def _access(factory, username: str) -> str:
    with factory() as db:
        return db.query(User).filter_by(username=username).one().material_guard_access


def test_admin_sets_access_and_operator_switches_obey(app_db):  # noqa: F811
    app, factory = app_db
    with factory() as db:
        operator_id = db.query(User).filter_by(username=OPERATOR[0]).one().id
    admin = MiniClient(app)
    admin.login(*ADMIN)
    url = f"/settings/users/{operator_id}/feature-access"

    status, _, page = admin.get("/settings")
    assert status == 200 and f'action="{url}"' in page and '<option value="force"' in page
    assert 'name="feature" value="material_guard"' in page

    def set_access(word: str) -> int:
        return admin.post(url, {"feature": "material_guard", "access": word})[0]

    assert set_access("deny") == 303
    assert _access(factory, OPERATOR[0]) == "deny"
    operator = MiniClient(app)
    operator.login(*OPERATOR)
    assert operator.post("/account/material-guard", {"guard": "on"})[0] == 403
    assert operator.post("/account/material-guard", {"letter": "on"})[0] == 403
    assert operator.post("/account/material-guard", {"view": "card"})[0] == 204
    assert operator.post("/material-guard/ack", {"layer": "disc", "order_id": "1"})[0] == 403
    _, _, account = operator.get("/account")
    assert "Адміністратор вимкнув для вас сторож матеріалу" in account
    assert 'data-mguard="guard"' not in account

    assert set_access("force") == 303
    assert operator.post("/account/material-guard", {"guard": "off"})[0] == 403
    assert operator.post("/account/material-guard", {"letter": "on"})[0] == 204
    _, _, account = operator.get("/account")
    assert "Увімкнено адміністратором" in account

    assert set_access("choice") == 303
    assert _access(factory, OPERATOR[0]) == ""
    assert operator.post("/account/material-guard", {"guard": "off"})[0] == 204
    # Невідоме слово, порожнє поле й невідома функція нічого не змінюють.
    assert set_access("") == 303
    assert set_access("maybe") == 303
    assert admin.post(url, {"feature": "nope", "access": "force"})[0] == 303
    assert _access(factory, OPERATOR[0]) == ""
    # Оператор сам собі доступу не дасть.
    assert operator.post(url, {"feature": "material_guard", "access": "force"})[0] == 403
    assert _access(factory, OPERATOR[0]) == ""


def test_agree_button_request_records_and_answers_with_the_slot(app_db):  # noqa: F811
    """Те, що шле кнопка (`hx-vals` форма): запис «Погоджено» і новий слот."""
    app, factory = app_db
    with factory() as db:
        order = Order(source="sheet_client", client_name="Неда", material_color="mono a3.5",
                      quantity="1", sum3d_id="16-07-15", sheet_tab=TAB)
        db.add(order)
        db.commit()
        order_id = order.id
    client = MiniClient(app)
    client.login(*OPERATOR)
    status, _, html = client.post("/material-guard/ack", {"layer": "disc", "order_id": str(order_id),
                                                          "disc_key": "16-monolith-a4-x05", "scope": "disc"})
    assert status == 200 and 'class="mguard"' in html
    assert client.post("/material-guard/ack", {"layer": "disc", "order_id": str(order_id),
                                               "disc_key": "x", "scope": "everything"})[0] == 422
    with factory() as db:
        ack = db.query(MaterialGuardAck).one()
        assert ack.disc_key == "Цирконій|16-monolith-a4-x05" and ack.order_id is None and ack.operator_id is not None


def test_slot_is_empty_for_an_operator_with_the_guard_off(app_db):  # noqa: F811
    app, _ = app_db
    client = MiniClient(app)
    client.login(*OPERATOR)
    status, _, html = client.get("/material-guard/slot")
    assert status == 200 and 'data-orders=""' in html


def test_account_page_shows_the_switches(app_db):  # noqa: F811
    app, _ = app_db
    client = MiniClient(app)
    client.login(*OPERATOR)
    status, _, html = client.get("/account")
    assert status == 200 and "Сторож матеріалу" in html and 'data-mguard="letter"' in html


# ── Журнал Sum3D: найраніше джерело (02.12.26) ──────────────────────────────
#
# Наряди 42649 (моно а3 → Monolith A2, Tolik) і 42662 (1000 → 800, Sec): у Tolik і
# Sec теки програм не задано, тож сторож бачив програму лише з екрана верстата,
# коли вона вже фрезерувалась. Журнал Sum3D має диск через хвилину після прорахунку.

LAB_TAB = "02.12.26"
CALC = datetime(2026, 12, 2, 18, 8, 31)


def _lab(db: Session, material: str, sum3d: str, order_no: str) -> Order:
    order = Order(source="lab", work_order_no=order_no, material_color=material, quantity="6",
                  sum3d_id=sum3d, sheet_tab=LAB_TAB, created_at=CALC - timedelta(hours=4))
    db.add(order)
    db.commit()
    return order


def test_sum3d_journal_raises_the_card_before_any_program_or_machine(db_session, tracks, sum3d_journal):
    _lab(db_session, "1000", "18-08-31", "42662")
    sum3d_journal.append(_job(CALC, "14-800-x35", items=6))
    alerts = mg.all_alerts(db_session, CALC + timedelta(minutes=1), use_cache=False)
    assert [(a.client, a.where, a.reasons) for a in alerts] == [
        ("42662", "Sum3D", ["колір: диск A2, замовлено A3"])]


def test_sum3d_journal_catches_the_monolith_shade(db_session, tracks, sum3d_journal):
    _lab(db_session, "моно а3", "16-07-45", "42649")
    sum3d_journal.append(_job(datetime(2026, 12, 2, 16, 7, 45), "14-monolith-a2-x51"))
    alerts = mg.all_alerts(db_session, CALC, use_cache=False)
    assert [(a.client, a.where, a.actual_label, a.reasons) for a in alerts] == [
        ("42649", "Sum3D", "Monolith A2", ["колір: диск A2, замовлено A3"])]


def test_recalculated_on_the_right_disc_leaves_no_card(db_session, tracks, sum3d_journal):
    """Перерахунок проєкту на інший диск скасовує перший вибір."""
    _lab(db_session, "1000", "18-08-31", "42662")
    from dataclasses import replace

    first = _job(CALC, "14-800-x35")
    again = replace(_job(CALC + timedelta(minutes=3), "14-1000-x480"), project=first.project)
    sum3d_journal += [first, again]
    assert mg.all_alerts(db_session, CALC + timedelta(minutes=5), use_cache=False) == []


def test_matching_disc_in_the_journal_is_silent(db_session, tracks, sum3d_journal):
    _lab(db_session, "1000", "18-08-31", "42662")
    sum3d_journal.append(_job(CALC, "14-1000-x480"))
    assert mg.all_alerts(db_session, CALC + timedelta(minutes=1), use_cache=False) == []


def test_journal_and_machine_give_one_card_named_after_the_machine(db_session, tracks, sum3d_journal):
    from app.models import Machine

    _lab(db_session, "1000", "18-08-31", "42662")
    sum3d_journal.append(_job(CALC, "14-800-x35"))
    db_session.add(Machine(name="250i-Sec", host="192.168.1.113", port=8765, created_at=CALC))
    db_session.add(MachineReading(host="192.168.1.113-8765", captured_at=datetime(2026, 12, 2, 19, 5),
                                  iso_name="6_14-800-X35_2026-12-02_18-08-31.iso"))
    db_session.commit()
    alerts = mg.all_alerts(db_session, datetime(2026, 12, 2, 19, 10), use_cache=False)
    assert [a.where for a in alerts] == ["250i-Sec"]


def test_whole_disc_agreement_covers_the_journal_too(db_session, tracks, sum3d_journal):
    user = User(username="op", password_hash="x")
    db_session.add(user)
    order = _lab(db_session, "1000", "18-08-31", "42662")
    sum3d_journal.append(_job(CALC, "14-800-x35"))
    mg.acknowledge(db_session, user, layer=mg.LAYER_DISC, order_id=order.id,
                   disc_key="14-800-x35", whole_disc=True)
    assert mg.all_alerts(db_session, CALC + timedelta(minutes=1), use_cache=False) == []


def test_old_journal_projects_are_outside_the_window(db_session, tracks, sum3d_journal):
    _lab(db_session, "1000", "18-08-31", "42662")
    sum3d_journal.append(_job(CALC, "14-800-x35"))
    late = CALC + timedelta(hours=mg.RECENT_HOURS + 1)
    assert mg.all_alerts(db_session, late, use_cache=False) == []


def _journal_block(at: datetime, blank_path: str) -> str:
    """Блок `jobs_list.txt` у форматі Sum3D (як `tests/test_disc_choice.block`)."""
    lines = ["-" * 51, f"date             : {at:%Y-%m-%d}", f"time             : {at:%H:%M:%S}",
             f"project          : D:\\CAM-work\\{at:%Y-%m-%d_%H-%M-%S}.cam", "machine          : 250i",
             "material         : Zirconium", "thickness        : 14.000",
             f"blank            : {blank_path}", "lot              : ", "shrink factor    : 1.25000",
             "item 001         : TS01 - crown_cad.stl"]
    return "\r\n".join([*lines, "calculation time : 00:01:02", ""])


@pytest.fixture
def real_loader(monkeypatch):
    """Справжній `_sum3d_jobs` / `_load_sum3d` на чистому знімку (фікстура
    `sum3d_journal` підміняє його в решті тестів, conftest вимикає джерело)."""
    monkeypatch.setattr(mg, "SUM3D_SOURCE", True)
    monkeypatch.setattr(mg, "_sum3d_jobs", _REAL_SUM3D_JOBS)
    monkeypatch.setattr(mg, "_sum3d_cache", (-mg.SUM3D_TTL_SECONDS, []))
    monkeypatch.setattr(mg, "_sum3d_paths", {})
    monkeypatch.setattr(mg, "_sum3d_busy", False)
    monkeypatch.setattr(mg, "_sum3d_since", 0.0)
    monkeypatch.setattr(mg, "_sum3d_gen", 0)


def _write_journal(path, *blocks: tuple[datetime, str]) -> None:
    path.write_bytes("".join(_journal_block(at, blank) for at, blank in blocks).encode("cp1251"))


BLK_800 = r"C:\sum\DENTAL\CAM-blanks\Doceram\14-800-X35.blk"


def test_real_journal_file_reaches_the_card(db_session, tracks, real_loader, tmp_path, monkeypatch):
    """Увесь шлях: `jobs_list.txt` → `_load_sum3d` → назва програми → картка.
    Диск у журналі — повний шлях до `.blk`, проєкт — `<дата_час>.cam`."""
    from app.services import disc_history

    journal = tmp_path / "jobs_list.txt"
    _write_journal(journal, (CALC, BLK_800))
    monkeypatch.setattr(disc_history, "files", lambda db: [str(journal)])
    mg._load_sum3d()
    _lab(db_session, "1000", "18-08-31", "42662")
    alerts = mg.all_alerts(db_session, CALC + timedelta(minutes=1), use_cache=False)
    assert [(a.where, a.reasons) for a in alerts] == [("Sum3D", ["колір: диск A2, замовлено A3"])]


def test_journal_on_a_dropped_share_keeps_its_last_tail(real_loader, tmp_path, monkeypatch, caplog):
    """Шара одного Sum3D відпала (`files()` її вже не бачить, читання падає) —
    його завдання лишаються зі знімка, сусідній журнал оновлюється, картки не
    блимають; у лозі WARNING."""
    from app import log_throttle
    from app.services import disc_history

    monkeypatch.setattr(log_throttle, "due", lambda key, **kw: 0)
    far, near = tmp_path / "far" / "jobs_list.txt", tmp_path / "near" / "jobs_list.txt"
    far.parent.mkdir()
    near.parent.mkdir()
    _write_journal(far, (CALC, BLK_800))
    _write_journal(near, (CALC - timedelta(hours=1), r"C:\b\14-1000-x480.blk"))
    monkeypatch.setattr(disc_history, "files", lambda db: [str(far), str(near)])
    mg._load_sum3d()
    assert sorted(j.blank for j in mg._sum3d_cache[1]) == ["14-1000-x480", "14-800-x35"]

    far.unlink()  # шара відпала: файла «немає», `files()` його не повертає
    _write_journal(near, (CALC - timedelta(hours=1), r"C:\b\14-1000-x480.blk"), (CALC, r"C:\b\16-500-x2.blk"))
    monkeypatch.setattr(disc_history, "files", lambda db: [str(near)])
    with caplog.at_level("WARNING", logger=mg.__name__):
        mg._load_sum3d()
    assert sorted(j.blank for j in mg._sum3d_cache[1]) == ["14-1000-x480", "14-800-x35", "16-500-x2"]
    assert "не прочитано" in caplog.text


def test_unreadable_journal_keeps_the_last_snapshot_and_warns(real_loader, monkeypatch, caplog):
    """Збій ще до читання (налаштування, тека) — сторож не падає, лишає
    попередній знімок і пише WARNING (у проді рівень INFO, DEBUG не видно)."""
    from app import log_throttle
    from app.services import disc_history

    kept = [_job(CALC, "14-1000-x480")]
    monkeypatch.setattr(mg, "_sum3d_cache", (0.0, kept))
    monkeypatch.setattr(log_throttle, "due", lambda key, **kw: 0)

    def boom(db):
        raise ValueError("налаштування зіпсовано")

    monkeypatch.setattr(disc_history, "files", boom)
    with caplog.at_level("WARNING", logger=mg.__name__):
        mg._load_sum3d()
    assert mg._sum3d_cache[1] == kept and mg._sum3d_busy is False
    assert "Sum3D не прочитано" in caplog.text


def _blocking_loader(monkeypatch):
    """Підмінений прохід, що висить на шарі, доки тест не відпустить."""
    import threading

    entered, gate, threads = threading.Event(), threading.Event(), []

    def slow_load(gen: int = 0):
        threads.append(threading.current_thread().name)
        entered.set()
        gate.wait(5)

    monkeypatch.setattr(mg, "_load_sum3d", slow_load)
    return entered, gate, threads


def test_request_never_waits_for_the_journal(real_loader, monkeypatch):
    """Запит бере знімок одразу, без очікування; перечитує ОДИН фоновий потік,
    навіть коли запитів багато, а шара висить."""
    entered, gate, threads = _blocking_loader(monkeypatch)
    began = time.monotonic()
    for _ in range(5):
        assert mg._sum3d_jobs() == []
    assert time.monotonic() - began < 1.0  # жоден запит не чекав на прохід
    assert entered.wait(2)
    gate.set()
    assert threads == ["kuubmill-guard-sum3d"]


def test_hung_pass_is_replaced_after_the_deadline(real_loader, monkeypatch, caplog):
    """Прохід висить понад `SUM3D_DEADLINE_SECONDS` (SMB без таймауту) —
    починається новий, у лозі WARNING; зомбі, що прокинувся пізніше, не знімає
    «зайнято» з нового проходу."""
    from app import log_throttle

    monkeypatch.setattr(log_throttle, "due", lambda key, **kw: 0)
    entered, gate, threads = _blocking_loader(monkeypatch)
    mg._sum3d_jobs()
    assert entered.wait(2)
    monkeypatch.setattr(mg, "_sum3d_since", time.monotonic() - mg.SUM3D_DEADLINE_SECONDS - 1)
    entered.clear()
    with caplog.at_level("WARNING", logger=mg.__name__):
        mg._sum3d_jobs()
    assert entered.wait(2) and len(threads) == 2
    assert "висить" in caplog.text
    gate.set()
    # Зомбі першого проходу (gen 1) не має права зняти «зайнято» з другого (gen 2).
    monkeypatch.setattr(mg, "_load_sum3d", _REAL_LOAD)
    monkeypatch.setattr(mg, "_sum3d_busy", True)
    monkeypatch.setattr(mg, "_sum3d_gen", 2)
    from app.services import disc_history

    monkeypatch.setattr(disc_history, "files", lambda db: [])
    mg._load_sum3d(1)
    assert mg._sum3d_busy is True
    mg._load_sum3d(2)
    assert mg._sum3d_busy is False


def test_thread_refused_does_not_stick_busy(real_loader, monkeypatch, caplog):
    """Windows не дала потоку — запит не падає, «зайнято» знімається, наступний
    запит пробує знову."""
    import threading

    from app import log_throttle

    monkeypatch.setattr(log_throttle, "due", lambda key, **kw: 0)

    class Refused:
        def __init__(self, *a, **kw):
            pass

        def start(self):
            raise RuntimeError("can't start new thread")

    monkeypatch.setattr(threading, "Thread", Refused)
    with caplog.at_level("WARNING", logger=mg.__name__):
        assert mg._sum3d_jobs() == []
    assert mg._sum3d_busy is False and "не запустився" in caplog.text


def test_disc_with_underscore_gives_one_card_with_the_machine(db_session, tracks, sum3d_journal):
    """Диск із `_` у назві (`pmma25_25-…`): ключ із журналу мусить збігтися з
    ключем `.iso` верстата (`1_pmma25_25-…`), інакше дві картки і «Погодити
    весь диск» на одній не покриває другу."""
    from app.models import Machine

    _lab(db_session, "pmma a2", "18-08-31", "42700")
    sum3d_journal.append(_job(CALC, "pmma25_25-a1-x9"))
    db_session.add(Machine(name="250-pmma", host="192.168.1.35", port=8765, created_at=CALC))
    db_session.add(MachineReading(host="192.168.1.35-8765", captured_at=datetime(2026, 12, 2, 18, 30),
                                  iso_name="1_pmma25_25-a1-x9_2026-12-02_18-08-31.iso"))
    db_session.commit()
    alerts = mg.all_alerts(db_session, datetime(2026, 12, 2, 18, 40), use_cache=False)
    # Ключ — без коду матеріалу (`canon_disc_key`, 10.12.26): так його дає і журнал, і верстат.
    assert [(a.where, a.disc_key) for a in alerts] == [("250-pmma", "25-a1-x9")]


def test_calculation_without_parts_is_not_a_program(db_session, tracks, sum3d_journal):
    """Обірваний прорахунок (жодної деталі в блоці) — не програма, картки немає."""
    _lab(db_session, "1000", "18-08-31", "42662")
    sum3d_journal.append(_job(CALC, "14-800-x35", items=0))
    assert mg.all_alerts(db_session, CALC + timedelta(minutes=1), use_cache=False) == []


_REAL_LOAD = mg._load_sum3d


# ── Швидкість: запит не рахує картки (на проді 2–3 с на опит, 09.12.26) ─────


def test_stale_cache_is_recounted_in_background_and_request_gets_the_last(db_session, tracks, monkeypatch):
    _order(db_session, "emo a3", "02-24-01")
    _track(tracks, "2_16-Z-Nature-A3-x12_2026-11-17_02-24-01.iso")
    first = mg.all_alerts(db_session, NOW)               # найперший — синхронно
    assert len(first) == 1
    started: list = []
    monkeypatch.setattr(mg, "REFRESH_IN_BACKGROUND", True)
    monkeypatch.setattr(mg.threading, "Thread",
                        lambda **kw: type("T", (), {"start": lambda self: started.append(kw)})())
    monkeypatch.setattr(mg, "compute", lambda *a, **k: pytest.fail("запит не має рахувати"))
    monkeypatch.setattr(mg, "_cache", (time.monotonic() - mg.CACHE_SECONDS - 1, mg._cache[1]))
    again = mg.all_alerts(db_session, NOW)
    assert [a.order_id for a in again] == [first[0].order_id]
    assert len(started) == 1 and started[0]["name"] == "kuubmill-guard-refresh"
    mg.all_alerts(db_session, NOW)                       # потік ще йде — другого не буде
    assert len(started) == 1


def test_agree_hides_the_card_at_once_without_a_recount(db_session, tracks, monkeypatch):
    user = User(username="op", password_hash="x")
    db_session.add(user)
    order = _order(db_session, "emo a3", "02-24-01")
    _track(tracks, "2_16-Z-Nature-A3-x12_2026-11-17_02-24-01.iso")
    assert len(mg.all_alerts(db_session, NOW)) == 1
    monkeypatch.setattr(mg, "REFRESH_IN_BACKGROUND", True)
    monkeypatch.setattr(mg, "_kick_refresh", lambda db, now: None)
    mg.acknowledge(db_session, user, layer=mg.LAYER_DISC, order_id=order.id,
                   disc_key="16-z-nature-a3-x12", whole_disc=False)
    assert mg.all_alerts(db_session, NOW) == []


def test_new_card_is_written_to_the_log_once(db_session, tracks, caplog):
    """Лог — що сторож реально показав: лише непогоджене й лише коли шар
    комусь увімкнено, один раз на картку."""
    import logging

    db_session.add(User(username="op", password_hash="x", material_guard=True))
    order = _order(db_session, "emo a3", "02-24-01")
    _track(tracks, "2_16-Z-Nature-A3-x12_2026-11-17_02-24-01.iso")
    shown: set[str] = set()
    with caplog.at_level(logging.INFO, logger=mg.logger.name):
        mg.watch_pass(db_session, shown, NOW)
        mg.invalidate()
        mg.watch_pass(db_session, shown, NOW)
    lines = [r.getMessage() for r in caplog.records if "картка" in r.getMessage()]
    assert len(lines) == 1 and f"робота {order.id}" in lines[0] and "Маріанна" not in lines[0]


def test_letter_verdict_is_judged_once_per_unchanged_work(db_session, monkeypatch):
    from app.models import EmailMessage
    from app.services import mail_learn

    email = EmailMessage(uid="1", subject="s", from_address="a@b", body_text="emax", material_color_guess="emo a2",
                         status="прийнято", received_at=NOW)
    db_session.add(email)
    db_session.commit()
    order = Order(source="email", source_email_id=email.id, client_name="K", material_color="emo a3",
                  quantity="1", created_at=NOW - timedelta(hours=1))
    db_session.add(order)
    db_session.commit()
    calls: list = []

    def judge(db, e, o, habit):
        calls.append(o.id)
        return {"висновок": mail_learn.OTHER_SHADE, "система": "emo a2"}

    monkeypatch.setattr(mail_learn, "_judge", judge)
    assert len(mg.letter_alerts(db_session, NOW)) == 1
    assert len(mg.letter_alerts(db_session, NOW)) == 1
    assert calls == [order.id]
    order.material_color = "emo a2"
    db_session.commit()
    mg.letter_alerts(db_session, NOW)
    assert calls == [order.id, order.id]



@pytest.mark.parametrize(("journal_blank", "machine_iso"), [
    # Sec 10.12.26: позначка верстата зливається з кодом матеріалу.
    ("zr20_20-monolith-a1-x20", "9ZR20_20-MONOLITH-A1-X20_2026-12-02_18-08-31.iso"),
    ("pmma18_18-a2-x287", "21----pmma18_18-a2-x287_2026-12-02_18-08-31.iso"),
    ("zr14_14-monolith-a2-x53", "1_14-MONOLITH-A2-X53_2026-12-02_18-08-31.iso"),
])
def test_journal_and_machine_name_of_one_disc_give_one_card(db_session, tracks, sum3d_journal,
                                                             journal_blank, machine_iso):
    """Журнал Sum3D дає ім'я файлу диска (`zr20_20-…`), верстат — `9ZR20_20-…`:
    до 10.12.26 це були два різні «диски» — дві картки на одну роботу, і
    «Погодити весь диск» на одній не знімав другу."""
    from app.models import Machine

    user = User(username="op", password_hash="x")
    db_session.add(user)
    _lab(db_session, "моно b1" if "a2-x287" not in journal_blank else "pmma a3", "18-08-31", "42700")
    sum3d_journal.append(_job(CALC, journal_blank))
    db_session.add(Machine(name="250i-Sec", host="192.168.1.113", port=8765, created_at=CALC))
    db_session.add(MachineReading(host="192.168.1.113-8765", captured_at=datetime(2026, 12, 2, 18, 30),
                                  iso_name=machine_iso))
    db_session.commit()
    at = datetime(2026, 12, 2, 18, 40)
    alerts = mg.all_alerts(db_session, at, use_cache=False)
    # Одна картка. Назву `21----pmma…` з верстата `disc_check` не розбирає —
    # тоді картка тримається на журналі Sum3D (він розбирає диск чисто).
    assert len(alerts) == 1 and alerts[0].where in ("250i-Sec", "Sum3D")
    mg.acknowledge(db_session, user, layer=mg.LAYER_DISC, order_id=alerts[0].order_id,
                   disc_key=journal_blank, whole_disc=True)
    assert mg.all_alerts(db_session, at, use_cache=False) == []


def test_watch_pass_gives_a_new_card_once_and_only_when_someone_watches(db_session, tracks):
    """Фоновий сторож: нова картка — у спливаюче вікно один раз; нікому не
    ввімкнено — нічого (власник 10.12.26: повідомляти того, у кого ввімкнено)."""
    user = User(username="op", password_hash="x", material_guard=False)
    db_session.add(user)
    order = _order(db_session, "emo a3", "02-24-01")
    _track(tracks, "2_16-Z-Nature-A3-x12_2026-11-17_02-24-01.iso")
    shown: set[str] = set()
    fresh, visible = mg.watch_pass(db_session, shown, NOW)
    assert fresh == [] and visible == []
    user.material_guard = True
    db_session.commit()
    fresh, visible = mg.watch_pass(db_session, shown, NOW)
    assert [a.order_id for a in fresh] == [order.id] and len(visible) == 1
    title, body = mg.popup_text(fresh, len(visible))
    assert title == "Не той диск: Маріанна Голій"
    assert body == "Z-Nature A3 замість Emotions A3"
    fresh, visible = mg.watch_pass(db_session, shown, NOW)
    assert fresh == [] and len(visible) == 1


def test_watch_pass_drops_an_agreed_card(db_session, tracks):
    user = User(username="op", password_hash="x", material_guard=True)
    db_session.add(user)
    order = _order(db_session, "emo a3", "02-24-01")
    _track(tracks, "2_16-Z-Nature-A3-x12_2026-11-17_02-24-01.iso")
    shown: set[str] = set()
    assert len(mg.watch_pass(db_session, shown, NOW)[1]) == 1
    mg.acknowledge(db_session, user, layer=mg.LAYER_DISC, order_id=order.id,
                   disc_key="16-z-nature-a3-x12", whole_disc=False)
    assert mg.watch_pass(db_session, shown, NOW) == ([], [])


def test_whole_disc_ack_does_not_silence_a_disc_of_another_material(db_session, sum3d_journal):
    """Рев'ю 11.12.26: ПММА `pmma25_25-a1-x9` і цирконій `zr25_25-a1-x9` мають
    один хвіст `25-a1-x9`. «Погодити весь диск» на ПММА не глушить цирконій."""
    user = User(username="op", password_hash="x")
    db_session.add(user)
    pm = _order(db_session, "pmma a2", "05-24-01")
    zr = _order(db_session, "pmma a1", "06-30-00", client="Інший")
    sum3d_journal.extend([
        _job(datetime(2026, 11, 17, 5, 24, 1), "pmma25_25-a1-x9"),
        _job(datetime(2026, 11, 17, 6, 30, 0), "zr25_25-a1-x9"),
    ])
    found = {a.order_id: a for a in mg.all_alerts(db_session, NOW, use_cache=False)}
    assert set(found) == {pm.id, zr.id}
    assert found[pm.id].disc_family != found[zr.id].disc_family
    mg.acknowledge(db_session, user, layer=mg.LAYER_DISC, order_id=pm.id,
                   disc_key=found[pm.id].disc_ack, whole_disc=True)
    left = mg.all_alerts(db_session, NOW, use_cache=False)
    assert [a.order_id for a in left] == [zr.id]
    # Старе погодження без матеріалу (`25-a1-x9`) цирконій теж не глушить.
    db_session.query(MaterialGuardAck).delete()
    db_session.add(MaterialGuardAck(order_id=None, disc_key="25-a1-x9", layer=mg.LAYER_DISC))
    db_session.commit()
    assert {a.order_id for a in mg.all_alerts(db_session, NOW, use_cache=False)} == {pm.id, zr.id}


def test_a_failing_letter_layer_keeps_disc_cards_and_its_own_previous(db_session, tracks, monkeypatch):
    """Рев'ю 11.12.26: збій одного шару не валить перерахунок."""
    _order(db_session, "emo a3", "02-24-01")
    _track(tracks, "2_16-Z-Nature-A3-x12_2026-11-17_02-24-01.iso")
    before = mg.all_alerts(db_session, NOW)
    assert len(before) == 1

    def boom(*a, **k):
        raise RuntimeError("дивний лист")

    monkeypatch.setattr(mg, "letter_alerts", boom)
    mg._store(mg.compute(db_session, NOW))
    assert [a.layer for a in mg.all_alerts(db_session, NOW)] == [mg.LAYER_DISC]


def test_zombie_refresh_does_not_overwrite_a_newer_result():
    mg._store([], None)
    stamp = mg._cache[0]
    mg._store([mg.Alert(layer="disc", order_id=1, client="", quantity="", ordered="", ordered_label="",
                        actual="", actual_label="")], gen=mg._refresh_gen - 1)
    assert mg._cache == (stamp, [])


def test_guard_worker_sends_a_new_card_to_the_desktop_window(monkeypatch):
    """Воркер `kuubmill-material-guard`: нова картка → вікно KuubMill поверх усіх
    програм, навіть коли браузер у фокусі (тривога, не новина)."""
    from threading import Event

    from app import web
    from app.services import desktop_popup as dp

    alert = mg.Alert(layer="disc", order_id=7, client="К", quantity="1", ordered="emo a3",
                     ordered_label="Emotions A3", actual="x", actual_label="Z-Nature A3")
    calls: list = []
    stop = Event()

    class FakeUI:
        def show(self, *args):
            calls.append(args)
            stop.set()

    monkeypatch.setattr(web, "MATERIAL_GUARD_INITIAL_DELAY_SECONDS", 0)
    monkeypatch.setattr(mg, "watch_pass", lambda db, shown: ([alert], [alert]))
    monkeypatch.setattr(dp, "supported", lambda: True)
    monkeypatch.setattr(dp, "load_settings", lambda db: dp.PopupSettings(enabled=True))
    monkeypatch.setattr(dp, "get_popup_ui", lambda: FakeUI())
    web._material_guard_worker(stop)
    assert calls == [("guard", 1, "Не той диск: К", "Z-Nature A3 замість Emotions A3", "/")]
