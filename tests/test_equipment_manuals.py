"""Посібники виробника в «Обладнанні» (власник 02.12.26).

Що стережемо:
* розбір вхідної теки на справжніх назвах `D:\\imes` (26 PDF): модель за текою
  чи назвою, тип OM/SH, редакція; німецькі (власник: лише англійські), не-PDF
  і однакові за вмістом — пропуск із причиною; нічого не реєструється без людини;
* прив'язка за моделлю: посібники 250i (RemiCORE) не йдуть на Sec/Tolik
  (SmartControl — рішення власника «жодного»), Loader бачить посібники 350i;
* сервісні (SH) — рівень «Файли», решта — кожен, хто бачить обладнання;
* файл ОДИН на модель: без обладнання, у тих самих сховищах, sha256 і дзеркало;
  правило зберігання посібники не чіпає;
* перегляд — inline PDF, сторінка з урахуванням зсуву.
"""

from __future__ import annotations

import io
import os
from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy import select

from app.models import Equipment, EquipmentAgentCopy, EquipmentFile, EquipmentManual, Machine
from app.services import equipment as eqs
from app.services import equipment_files as eqf
from app.services import equipment_manuals as eqm
from app.settings_store import set_setting
from tests.test_equipment import ADMIN, OPER, _grant, _journal_in_tmp, _login, app_db  # noqa: F401

NOW = datetime(2026, 12, 2, 12, 0)
PDF = b"%PDF-1.4\n% kmill test\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"

# Справжній склад D:\imes (02.12.26), розміри в байтах — як на диску (дублі однакові).
IMES = {
    "150i/181212_Checkliste Installation & Training EN.pdf": 1,
    "150i/BI CAM PC & Machine - Network Set-Up.pdf": 2,
    "150i/BI CORiTEC 150i series - Commissioning.pdf": 3,
    "150i/CORiTEC-one-medentika-holder-calibration_EN.pdf": 4,
    "150i/EL CORiTEC 150i series 1021.pdf": 5,
    "150i/Medentika/CORiTEC-150i(M2)__Medentika_6unit_Ti-wet_calibration_2020-01-21.iso": 6,
    "150i/Netzwerkverbindung_BI Set-Up Network & CAM PC_150i_One(+) serie.pdf": 7,
    "150i/OM CORiTEC 150i series 0321.pdf": 8,
    "150i/Operating Manual CORiTEC 150i series 0321.pdf": 8,
    "150i/SH CORiTEC150i series 0621.pdf": 9,
    "150i/ServiceHandbuch CORiTEC150i series 0621.pdf": 10,
    "250/180130_Servicehandbuch 250i series.pdf": 11,
    "250/OM 250i (DRY) 0118.pdf": 12,
    "250/SH 250i series 0121.pdf": 13,
    "350/OM 350i series 1219.pdf": 14,
    "350/SH 350i series A Axis.pdf": 15,
    "SH 350i series 0823.pdf": 16,
    "SH CORiTEC150i series 0524.pdf": 17,
}


def _inbox(db, tmp_path, files: dict[str, int]):
    inbox = tmp_path / "inbox"
    for rel, tag in files.items():
        path = inbox.joinpath(*rel.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(PDF + str(tag).encode() * 50)
        old = NOW.timestamp() - 3600  # від NOW, не від годинника: інакше після 13:00 «ще копіюється»
        os.utime(path, (old, old))
    set_setting(db, eqf.INBOX_KEY, str(inbox))
    db.commit()
    return inbox


def _storages(db, tmp_path):
    main = eqf.save_storage(db, storage=None, name="ПК", path=str(tmp_path / "pc"), role="primary", user=None)
    mirror = eqf.save_storage(db, storage=None, name="NAS", path=str(tmp_path / "nas"), role="mirror", user=None)
    db.commit()
    return main, mirror


def _mill(db, name, *, portrait="", system=""):
    m = Machine(name=name, host=f"10.0.3.{db.query(Machine).count() + 1}", created_at=NOW, portrait_model=portrait)
    db.add(m)
    db.flush()
    eq = Equipment(kind="mill", name=name, machine_id=m.id, created_at=NOW)
    db.add(eq)
    db.flush()
    if system:
        db.add(EquipmentAgentCopy(equipment_id=eq.id, folders="C:\\x", system=system))
        db.flush()
    return eq


def _manual(db, title, models, *, kind="operator", software=""):
    f = EquipmentFile(equipment_id=None, category=eqf.MANUALS, name=f"{title}.pdf", rel_path=f"m/{title}.pdf",
                      created_at=NOW)
    db.add(f)
    db.flush()
    m = EquipmentManual(file_id=f.id, title=title, models=",".join(models), kind=kind, software=software,
                        created_at=NOW)
    db.add(m)
    db.flush()
    return m


# ── Розбір вхідної теки ─────────────────────────────────────────────────────


def test_import_proposal_on_the_real_imes_folder(db_session, tmp_path):
    db = db_session
    _inbox(db, tmp_path, IMES)
    cands = {c.item: c for c in eqm.import_candidates(db, NOW)}
    assert set(cands) == set(IMES)

    om150 = cands["150i/OM CORiTEC 150i series 0321.pdf"]
    assert (om150.meta.models, om150.meta.kind, om150.meta.edition, om150.skip) == (["150i"], "operator", "03/2021", "")
    twin = cands["150i/Operating Manual CORiTEC 150i series 0321.pdf"]
    assert twin.skip.startswith("той самий файл"), "однакові за вмістом — один"

    om250 = cands["250/OM 250i (DRY) 0118.pdf"]
    assert om250.meta.models == ["250i", "250i-dry"] and om250.meta.software == "remicore"
    assert cands["250/SH 250i series 0121.pdf"].meta.kind == "service"
    assert cands["350/OM 350i series 1219.pdf"].meta.models == ["350i", "350i-loader"]
    assert cands["SH 350i series 0823.pdf"].meta.models == ["350i", "350i-loader"], "модель — з назви в корені"
    assert cands["SH CORiTEC150i series 0524.pdf"].meta.models == ["150i"]

    for german in ("150i/ServiceHandbuch CORiTEC150i series 0621.pdf", "250/180130_Servicehandbuch 250i series.pdf",
                   "150i/Netzwerkverbindung_BI Set-Up Network & CAM PC_150i_One(+) serie.pdf"):
        assert "німецька" in cands[german].skip, german
    assert "не PDF" in cands["150i/Medentika/CORiTEC-150i(M2)__Medentika_6unit_Ti-wet_calibration_2020-01-21.iso"].skip
    assert cands["150i/CORiTEC-one-medentika-holder-calibration_EN.pdf"].meta.kind == "calibration"
    assert cands["150i/BI CAM PC & Machine - Network Set-Up.pdf"].meta.kind == "network"
    assert cands["150i/181212_Checkliste Installation & Training EN.pdf"].meta.title.startswith("Checkliste")
    assert db.scalars(select(EquipmentManual)).first() is None, "пропозиція нічого не реєструє"


def test_imported_manual_is_one_shared_file_in_both_storages(db_session, tmp_path):
    db = db_session
    main, mirror = _storages(db, tmp_path)
    inbox = _inbox(db, tmp_path, {"350/OM 350i series 1219.pdf": 1})
    meta = eqm.clean_meta({"title": "OM 350i series", "models": ["350i", "350i-loader"], "kind": "operator",
                           "edition": "12/2019"})
    manual = eqm.register_import(db, "350/OM 350i series 1219.pdf", meta, None, NOW)
    db.commit()
    file = db.get(EquipmentFile, manual.file_id)
    assert file.equipment_id is None and file.category == eqf.MANUALS
    assert Path(file.ingest_from) == inbox / "350" / "OM 350i series 1219.pdf"
    assert "Посібники виробника" in file.rel_path

    eqf.replicate_once(db, NOW)
    db.refresh(file)
    assert file.sha256 and file.ingest_from == ""
    assert not (inbox / "350" / "OM 350i series 1219.pdf").exists()
    assert eqf.download_path(db, file) is not None
    assert {s.id for s in (main, mirror)} == {r.storage_id for r in db.scalars(
        select(eqf.FileReplica).where(eqf.FileReplica.file_id == file.id, eqf.FileReplica.state == "ok"))}
    assert file not in eqf.retention_preview(db), "правило зберігання посібники не чіпає"


def test_upload_refuses_the_same_content_twice(db_session, tmp_path):
    db = db_session
    _storages(db, tmp_path)
    meta = eqm.clean_meta({"title": "OM 150i", "models": ["150i"], "kind": "operator"})
    eqm.add_upload(db, name="OM 150i 0321.pdf", stream=io.BytesIO(PDF), meta=meta, user=None, now=NOW)
    db.commit()
    with pytest.raises(eqm.ManualError, match="уже є"):
        eqm.add_upload(db, name="Operating Manual 150i 0321.pdf", stream=io.BytesIO(PDF), meta=meta, user=None)
    with pytest.raises(eqm.ManualError, match="PDF"):
        eqm.add_upload(db, name="cal.iso", stream=io.BytesIO(b"x"), meta=meta, user=None)


def test_meta_is_validated():
    with pytest.raises(eqm.ManualError, match="модель"):
        eqm.clean_meta({"title": "x", "models": ["999i"], "kind": "operator"})
    with pytest.raises(eqm.ManualError, match="тип"):
        eqm.clean_meta({"title": "x", "models": ["150i"], "kind": "poem"})
    with pytest.raises(eqm.ManualError, match="Зсув"):
        eqm.clean_meta({"title": "x", "models": ["150i"], "kind": "operator", "page_offset": "abc"})


# ── Прив'язка й доступ ──────────────────────────────────────────────────────


def test_manuals_follow_model_and_software_generation(db_session):
    db = db_session
    om250 = _manual(db, "OM 250i", ["250i", "250i-dry"], software="remicore")
    om150 = _manual(db, "OM 150i", ["150i"])
    om350 = _manual(db, "OM 350i", ["350i", "350i-loader"])
    sec = _mill(db, "250i-Sec", system="smartcontrol")
    tolik = _mill(db, "250i-Tolik", system="smartcontrol")
    new = _mill(db, "250-New")                       # старий агент — покоління невідоме
    olejka = _mill(db, "150i-Olejka", system="smartcontrol")
    loader = _mill(db, "Loader", portrait="350i-loader", system="remicore")

    def titles(eq):
        return [v.manual.title for v in eqm.manuals_for(db, eq, eqs.ADMIN)]

    assert titles(sec) == [] and titles(tolik) == [], "Sec/Tolik — жодного (власник)"
    assert titles(new) == ["OM 250i"]
    assert titles(olejka) == ["OM 150i"]
    assert titles(loader) == ["OM 350i"]
    assert {om150.id, om250.id, om350.id} == {m.id for m in db.scalars(select(EquipmentManual))}


def test_service_handbook_needs_files_level(db_session):
    db = db_session
    _manual(db, "OM 350i", ["350i"])
    _manual(db, "SH 350i", ["350i"], kind="service")
    eq = _mill(db, "350i-Boris")
    assert [v.manual.title for v in eqm.manuals_for(db, eq, eqs.VIEW)] == ["OM 350i"]
    assert [v.manual.title for v in eqm.manuals_for(db, eq, eqs.FILES)] == ["OM 350i", "SH 350i"]


def test_plan_page_reference_and_offset():
    m = EquipmentManual(page_offset=6)
    assert eqm.page_of("Цанга… Посібник оператора 350i (OM), с. 140.") == 140
    assert eqm.page_of("без посилання") is None
    assert eqm.pdf_page(m, 140) == 146
    assert eqm.pdf_page(EquipmentManual(page_offset=-200), 3) == 1


# ── Екран ───────────────────────────────────────────────────────────────────


def test_manuals_tab_viewer_and_inline_pdf(app_db, tmp_path):  # noqa: F811
    app, session_factory = app_db
    with session_factory() as db:
        eqs.ensure_passports(db)
        _storages(db, tmp_path)
        eq_id = db.scalars(select(Equipment.id).where(Equipment.machine_id.is_not(None))).first()
    admin = _login(app, ADMIN)
    hx = {"HX-Request": "true"}
    status, _h, html = admin.post_multipart("/equipment/manuals/upload", {
        "eq_id": eq_id, "title": "OM 250i", "models": "250i", "kind": "operator", "software": "",
        "language": "en", "edition": "01/2018", "page_offset": "4"}, {"upload": ("OM 250i.pdf", PDF)}, headers=hx)
    assert status == 200 and "OM 250i" in html, html[:400]
    with session_factory() as db:
        manual = db.scalars(select(EquipmentManual)).one()
        file = db.get(EquipmentFile, manual.file_id)
        assert file.equipment_id is None and manual.page_offset == 4

    status, _h, html = admin.get(f"/equipment/{eq_id}?tab=manuals")
    assert status == 200 and "Посібники" in html and f"/equipment/manuals/{manual.id}?eq={eq_id}" in html
    status, _h, html = admin.get(f"/equipment/{eq_id}?tab=files")
    assert 'value="manuals"' not in html, "посібники не додаються як файл одного верстата"

    status, _h, html = admin.get(f"/equipment/manuals/{manual.id}?page=109&eq={eq_id}")
    assert status == 200 and f"/equipment/manuals/{manual.id}/pdf#page=113&view=FitH" in html, "109 + зсув 4"
    status, headers, body = admin.get(f"/equipment/manuals/{manual.id}/pdf")
    assert status == 200 and headers.get("content-type") == "application/pdf"
    assert headers.get("content-disposition", "").startswith("inline")

    with session_factory() as db:
        sh = _manual(db, "SH 250i", ["250i"], kind="service")
        db.commit()
        sh_id = sh.id
    _grant(session_factory, eqs.VIEW)
    oper = _login(app, OPER)
    status, _h, html = oper.get(f"/equipment/{eq_id}?tab=manuals")
    assert status == 200 and "OM 250i" in html and "SH 250i" not in html
    status, _h, _b = oper.get(f"/equipment/manuals/{sh_id}/pdf", headers=hx)
    assert status == 403
    status, _h, _b = oper.post(f"/equipment/manuals/{manual.id}/remove", {"eq_id": str(eq_id)}, headers=hx)
    assert status == 403, "прибирати — рівень «адмін»"


def test_import_route_registers_only_ticked_rows(app_db, tmp_path):  # noqa: F811
    app, session_factory = app_db
    with session_factory() as db:
        eqs.ensure_passports(db)
        _storages(db, tmp_path)
        _inbox(db, tmp_path, {"350/OM 350i series 1219.pdf": 1, "350/SH 350i series A Axis.pdf": 2})
        eq_id = db.scalars(select(Equipment.id).where(Equipment.machine_id.is_not(None))).first()
    admin = _login(app, ADMIN)
    hx = {"HX-Request": "true"}
    status, _h, html = admin.get(f"/equipment/manuals/import/candidates?eq_id={eq_id}", headers=hx)
    assert status == 200 and "OM 350i series 1219.pdf" in html and "Прийняти позначені" in html
    status, _h, _html = admin.post("/equipment/manuals/import", {
        "eq_id": str(eq_id), "pick": "0", "item_0": "350/OM 350i series 1219.pdf",
        "m0_title": "OM 350i series", "m0_models": "350i", "m0_kind": "operator", "m0_software": "",
        "m0_language": "en", "m0_edition": "12/2019"}, headers=hx)
    assert status == 200
    with session_factory() as db:
        rows = db.scalars(select(EquipmentManual)).all()
        assert [(m.title, m.models) for m in rows] == [("OM 350i series", "350i")]
