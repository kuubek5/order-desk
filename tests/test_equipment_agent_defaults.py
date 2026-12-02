"""Типові теки автокопії агентом за системою верстата (власник 02.12.26):
«зроби по замовчуванню, але щоб папки дійсно існували; на старих версіях
верстатів інша система».

Профілі звірено з посібниками imes-icore (`IMES_MANUALS_NOTES.md` §2): старий
RemiCORE копіюється теками ЦІЛКОМ, як велить виробник; у SmartControl теки —
додатковий захист до офіційного файла Service UI → Backup.

Дані — справжні переліки агентів цеху (`tests/fixtures/agent_listings/*.json`,
`kmill_machine_files`, лише читання): нові CORiTEC на SmartControl (250i-Sec,
250i-Tolik, 150i-Olejka — користувач Windows різний) і старий RemiCORE
(350i Loader). Що стережемо:

* система впізнається за тим, що є на диску, а не за назвою верстата;
* КОЖНА запропонована тека існує в переліку агента, має хоч один файл, що
  ввійде в копію, і лежить у теках програми, які назвав сам агент (інакше
  агент відмовив би на весь запит);
* порожня чи відсутня тека не пропонується; невпізнане — не пропонується
  нічого;
* автомат створює налаштування лише там, де його ще немає, і ніколи не
  чіпає рядок людини.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from app.models import Equipment, EquipmentAgentCopy, Machine
from app.services import equipment_agent_copy as eqac
from app.services import equipment_agent_defaults as eqd
from tests.test_equipment import ADMIN, _journal_in_tmp, _login, app_db  # noqa: F401 — фікстури Ф1

LISTINGS = Path(__file__).parent / "fixtures" / "agent_listings"
NOW = datetime(2026, 12, 2, 11, 0)


def _listing(name: str) -> dict:
    return json.loads((LISTINGS / f"{name}.json").read_text(encoding="utf-8"))


ALL = sorted(p.stem for p in LISTINGS.glob("*.json"))


def test_every_machine_generation_has_a_real_listing():
    systems = {_listing(n)["system"] for n in ALL}
    assert {"smartcontrol", "remicore"} <= systems, "потрібні і нові, і старі верстати"


@pytest.mark.parametrize("name", ALL)
def test_suggested_folders_really_exist_on_that_machine(name):
    data = _listing(name)
    found = eqd.suggest(data["roots"], data["files"])
    assert found is not None and found.system == data["system"], name
    assert found.folders, name
    skip = [e for e in found.skip_ext.split(",") if e]
    for folder in found.folders:
        assert eqd.within(folder, data["roots"]), f"{name}: {folder} поза теками програми — агент відмовить"
        taken = eqd.files_in(folder, data["files"], skip)
        assert taken, f"{name}: {folder} — у переліку агента немає жодного файлу, який увійде в копію"
    assert len({f.lower() for f in found.folders}) == len(found.folders)


SMARTCONTROL = [n for n in ALL if _listing(n)["system"] == "smartcontrol"]


@pytest.mark.parametrize("name", SMARTCONTROL)
def test_smartcontrol_copy_takes_settings_not_the_program_itself(name):
    data = _listing(name)
    found = eqd.suggest(data["roots"], data["files"])
    skip = found.skip_ext.split(",")
    for ext in (".dll", ".exe", ".bmp", ".zip", ".pfx"):
        if ext == ".pfx":
            assert ext not in skip, "сертифікати — окремий перемикач, не фільтр профілю"
        else:
            assert ext in skip
    taken = [f for folder in found.folders for f in eqd.files_in(folder, data["files"])]
    assert any(eqd.ext_of(f) == ".ini" for f in taken), "налаштування верстата — це насамперед .ini"
    assert not any(eqd.ext_of(f) in (".dll", ".exe", ".bmp") for f in taken)


def test_smartcontrol_folders_follow_the_windows_user_of_each_machine():
    lib = r"C:\Program Files (x86)\imes-icore\SmartControl\Server\Lib"
    sec = eqd.suggest(**_args("sec_250i_pro_plus"))
    assert sec.folders == (lib, r"C:\Users\SmartControlAdmin\AppData\Local\imes-icore_GmbH")
    olejka = eqd.suggest(**_args("olejka_150i_pro"))
    assert olejka.folders == (lib, r"C:\Users\SmartControl\AppData\Local\imes-icore_GmbH")


def test_old_remicore_is_copied_whole_as_the_manufacturer_says():
    r"""SH 350i 08/23 с.149, 303–307: копіювати `C:\CNCWorkbench`, `C:\imes-icore`,
    для Loader ще `C:\CNCManager` — цілком, відновлення = скопіювати назад."""
    data = _listing("loader_350i_remicore")
    found = eqd.suggest(data["roots"], data["files"])
    assert found.system == "remicore"
    assert found.folders == (r"C:\CNCWorkbench", r"C:\imes-icore", r"C:\CNCManager")
    assert found.skip_ext == "", "без фільтра: інакше з копії не відновити, як велить виробник"
    # imes-icore_GmbH на Loader є, але файлів у ньому агент не бачив — не пропонуємо.
    assert not any("imes-icore_GmbH" in f for f in found.folders)
    taken = eqd.files_in(r"C:\CNCWorkbench", data["files"], ())
    assert any(f.endswith("ToolProperties.INI") for f in taken), "облік фрез старого верстата"
    assert any(f.lower().endswith(".bmp") for f in taken), "цілком — разом із картинками програми"


def test_remicore_needs_cnc_workbench_not_just_an_imes_icore_folder():
    # `C:\imes-icore` буває й поруч з іншим ПЗ — старим верстатом робить лише CNC Workbench.
    assert eqd.suggest([r"C:\imes-icore"], [r"C:\imes-icore\Move.bat"]) is None
    # `Program Files\imes-icore` — не тека з диска C:\, у старий профіль не йде.
    found = eqd.suggest([r"C:\CNCWorkbench", r"C:\Program Files\imes-icore"],
                        [r"C:\CNCWorkbench\Bin\RemiCore.INI", r"C:\Program Files\imes-icore\a.ini"])
    assert found.folders == (r"C:\CNCWorkbench",)


def _args(name: str) -> dict:
    data = _listing(name)
    return {"roots": data["roots"], "files": data["files"]}


def test_other_drive_letter_and_missing_parts_are_handled():
    data = _listing("sec_250i_pro_plus")
    moved = {"roots": [r.replace("C:", "D:", 1) for r in data["roots"]],
             "files": [f.replace("C:", "D:", 1) for f in data["files"]]}
    found = eqd.suggest(**moved)
    assert found.folders[0].startswith("D:\\") and found.system == "smartcontrol"

    # Server\Lib зник — SmartControl не впізнано, а RemiCORE тут немає.
    without_lib = [f for f in data["files"] if "\\Server\\Lib\\" not in f]
    assert eqd.suggest(data["roots"], without_lib) is None

    # Лише програми в Server\Lib — для SmartControl вона «порожня» (фільтр профілю).
    lib_bin = [r"C:\Program Files (x86)\imes-icore\SmartControl\Server\Lib\Mtasc\Mtasc.dll"]
    assert eqd.suggest([r"C:\Program Files (x86)\imes-icore"], lib_bin) is None

    # Порожня тека CNC Workbench (агент не бачить файлів) — нічого.
    assert eqd.suggest([r"C:\CNCWorkbench"], []) is None


def test_unknown_machine_gets_nothing():
    assert eqd.suggest([], []) is None
    assert eqd.suggest([r"C:\SISMA"], [r"C:\SISMA\objWiz\config.ini"]) is None


def test_folder_outside_agent_roots_is_never_suggested():
    # Агент не назвав CNCManager своєю текою (наприклад, інша назва на диску) —
    # тека не пропонується, хоч файли й видно.
    data = _listing("loader_350i_remicore")
    roots = [r for r in data["roots"] if not r.endswith("CNCManager")]
    found = eqd.suggest(roots, data["files"])
    assert found.folders and all(not f.startswith(r"C:\CNCManager") for f in found.folders)


# ── Автомат ─────────────────────────────────────────────────────────────────


class FakeTarget:
    host, port, agent_token, is_agent, machine_id = "10.0.0.1", 8765, "t", True, 1


def _machine_with_passport(db, name="250i-Sec", *, enabled=True):
    host = f"10.0.0.{db.query(Machine).count() + 1}"
    machine = Machine(name=name, host=host, created_at=NOW, enabled=enabled)
    db.add(machine)
    db.flush()
    eq = Equipment(kind="mill", name=name, machine_id=machine.id, created_at=NOW)
    db.add(eq)
    db.commit()
    return eq


def _factory(db):
    class _Ctx:
        def __enter__(self):
            return db

        def __exit__(self, *exc):
            return False

    return lambda: _Ctx()


@pytest.fixture
def fresh_auto(monkeypatch):
    monkeypatch.setattr(eqac, "_auto_tried", {})
    monkeypatch.setattr(eqac, "target_for", lambda db, eq: FakeTarget())


def test_auto_configures_a_machine_without_settings(db_session, fresh_auto):
    db = db_session
    eq = _machine_with_passport(db)
    sec = _listing("sec_250i_pro_plus")
    made = eqac.auto_configure(_factory(db), now=NOW, list_files=lambda t: (sec["roots"], sec["files"], False))
    assert made == 1
    cfg = eqac.config_of(db, eq.id)
    assert cfg.enabled and not cfg.with_certs and cfg.interval_days == 14
    assert cfg.system == "smartcontrol" and ".dll" in cfg.skip_ext
    assert eqac.folders_of(cfg) == list(eqd.suggest(sec["roots"], sec["files"]).folders)
    assert eqac.due(cfg, NOW), "перша копія — щойно верстат не фрезерує"


def test_auto_never_touches_a_row_set_by_a_person(db_session, fresh_auto):
    db = db_session
    eq = _machine_with_passport(db)
    db.add(EquipmentAgentCopy(equipment_id=eq.id, folders=r"C:\imes-icore\x", enabled=False))
    db.commit()
    calls = []
    eqac.auto_configure(_factory(db), now=NOW, list_files=lambda t: calls.append(t) or ([], [], False))
    assert calls == [], "агента навіть не питаємо"
    cfg = eqac.config_of(db, eq.id)
    assert cfg.folders == r"C:\imes-icore\x" and not cfg.enabled


def test_auto_skips_retired_untracked_and_disabled_machines(db_session, fresh_auto):
    db = db_session
    off = _machine_with_passport(db, "350i-Off", enabled=False)
    gone = _machine_with_passport(db, "250-Gone")
    gone.status = "retired"
    quiet = _machine_with_passport(db, "250-Quiet")
    quiet.tracked = False
    db.commit()
    calls = []
    eqac.auto_configure(_factory(db), now=NOW, list_files=lambda t: calls.append(t) or ([], [], False))
    assert calls == []
    assert all(eqac.config_of(db, e.id) is None for e in (off, gone, quiet))


def test_old_agent_or_unknown_system_leaves_nothing_and_retries_later(db_session, fresh_auto):
    db = db_session
    eq = _machine_with_passport(db)

    def old_agent(_target):
        raise eqac.CopyError("Агент не дав перелік тек: агент старий.")

    assert eqac.auto_configure(_factory(db), now=NOW, list_files=old_agent) == 0
    assert eqac.config_of(db, eq.id) is None
    calls = []
    sec = _listing("sec_250i_pro_plus")
    listing = lambda t: calls.append(t) or (sec["roots"], sec["files"], False)  # noqa: E731
    assert eqac.auto_configure(_factory(db), now=NOW + timedelta(hours=1), list_files=listing) == 0
    assert calls == [], "не смикати агента щохвилини після відмови"
    assert eqac.auto_configure(_factory(db), now=NOW + eqac.AUTO_RETRY, list_files=listing) == 1

    other = _machine_with_passport(db, "Sisma")
    assert eqac.auto_configure(_factory(db), now=NOW + 2 * eqac.AUTO_RETRY,
                               list_files=lambda t: ([r"C:\SISMA"], [r"C:\SISMA\a.ini"], False)) == 0
    assert eqac.config_of(db, other.id) is None


def test_hand_edited_folders_drop_the_profile_filter(db_session, fresh_auto):
    db = db_session
    eq = _machine_with_passport(db)
    sec = _listing("sec_250i_pro_plus")
    found = eqd.suggest(sec["roots"], sec["files"])
    cfg = eqac.apply_defaults(db, eq, found, now=NOW)
    assert cfg.skip_ext
    # Той самий склад (адмін лише вимкнув) — профіль лишається.
    eqac.save_config(db, eq, enabled=False, folders_raw="\n".join(found.folders), with_certs=False,
                     interval_days=14, user=None)
    assert cfg.system == "smartcontrol" and cfg.skip_ext
    # Інші теки (журнали з архівами .zip) — фільтр профілю вже не пасує.
    eqac.save_config(db, eq, enabled=False, folders_raw=r"C:\ProgramData\imes-icore", with_certs=False,
                     interval_days=14, user=None)
    assert cfg.system == "" and cfg.skip_ext == ""


def test_copy_sends_the_profile_filter_to_the_agent(db_session, fresh_auto, tmp_path):
    cfg = EquipmentAgentCopy(equipment_id=1, folders="C:\\x", skip_ext=".dll,.exe", with_certs=True)
    assert eqac._skip(cfg, certs=True) == ".dll,.exe,.pfx,.der"
    assert eqac._skip(cfg, certs=False) == ".dll,.exe"
    assert eqac._skip(EquipmentAgentCopy(equipment_id=1, folders="C:\\x"), certs=True) == ".pfx,.der"


# ── Екран ───────────────────────────────────────────────────────────────────


def test_defaults_button_fills_real_folders(app_db, monkeypatch):  # noqa: F811
    from app.services import equipment as eqs

    app, session_factory = app_db
    with session_factory() as db:
        eqs.ensure_passports(db)
        db.commit()
        eq_id = db.scalars(select(Equipment.id).where(Equipment.machine_id.is_not(None))).first()
    monkeypatch.setattr(eqac, "target_for", lambda db, eq: FakeTarget())
    loader = _listing("loader_350i_remicore")
    monkeypatch.setattr(eqac, "_list_files", lambda t: (loader["roots"], loader["files"], False))
    admin = _login(app, ADMIN)
    status, _h, body = admin.post(f"/equipment/{eq_id}/agent-copy/defaults", {})
    assert status == 200, body
    assert r"C:\CNCManager" in body and "RemiCORE" in body and "цілком" in body
    with session_factory() as db:
        cfg = eqac.config_of(db, eq_id)
        assert cfg.enabled and cfg.system == "remicore" and cfg.interval_days == 14 and not cfg.with_certs

    monkeypatch.setattr(eqac, "_list_files", lambda t: ([], [], True))
    status, _h, body = admin.post(f"/equipment/{eq_id}/agent-copy/defaults", {})
    assert status == 200 and "не впізнано" in body and "неповний" in body
    with session_factory() as db:
        assert eqac.config_of(db, eq_id).system == "remicore", "невдала спроба не стирає збережене"
