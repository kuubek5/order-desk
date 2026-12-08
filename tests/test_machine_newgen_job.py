"""Назва програми з екрана JOBS верстатів нового покоління (10.09.26).

Що ламається тихо:
- хибний Sum3D ID підсвітив би в черзі ЧУЖУ роботу як «фрезерується» — тому
  будь-який сумнів (стерта цифра, два кружки ▶, чужий екран) дає None, а не
  коротше чи «приблизне» число;
- еталони, на яких навчено, не доводять нічого про НОВІ кадри — тому окремий
  тест будує еталони лише з кадру 250i і читає ними кадр 150i, якого вони
  не бачили (інший верстат, інший розмір шрифту);
- прочитане з кадру стає прив'язкою лише коли такий Sum3D ID є в черзі.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from itertools import product
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app import machine_newgen_job as ng
from app.db import Base
from app.models import Order
from app.services import machines as ms

FIX = Path(__file__).parent / "fixtures"
FRAME_250I = FIX / "newgen_progress_30.png"
FRAME_150I = FIX / "newgen_150i_38.png"

# Кадри з цеху 10.09.26 (Tolik/Soc на 250i, Olejka на 150i). У перший же день
# усі три давали «не прочитано»: «6» у «16» і «4» у «16-14» стояли в позиціях,
# яких еталони не бачили, а крапку перед ISO на 150i (кругла, 4×4, заповнення
# 0.75) відкидав поріг 0.8. Тут вони — контракт: знову перестануть читатись —
# верстати знову мовчки згаснуть.
SHOP_FRAMES = {
    "newgen_250i_15-20-09.png": ("2026-11-23", "15-20-09"),
    "newgen_150i_17-25-10.png": ("2026-11-23", "17-25-10"),
    "newgen_250i_16-38-52.png": ("2026-09-10", "16-38-52"),
    "newgen_250i_16-14-29.png": ("2026-09-10", "16-14-29"),
    "newgen_150i_16-27-26.png": ("2026-09-10", "16-27-26"),
    # 13.09.26, 250i-Sec. Та сама хвороба, інший симптом: «3» у дні «13»
    # стояло на 16 від свого еталона й на 28 від чужої «8» — правильна цифра
    # була найближчою, але відриву бракувало одиниць, і читач чесно змовчав.
    # Три верстати через це не показували, що фрезерують. Вилікувано не
    # порогом (послаблення пустило б «8» замість «3»), а тим самим варіантом.
    "newgen_250i_16-29-49.png": ("2026-09-13", "16-29-49"),
    # 13.09.26, 150i-Olejka. Виглядало як брак еталона («цифру не впізнано»,
    # дистанція 85), а насправді в рядок доклеювалась ТРИВАЛІСТЬ: на 150i назва
    # довша, «00H 38MIN» підходить ближче, і проміжок склав 39 px при порозі 40.
    # Одного пікселя забракло — і хвіст читався з тривалості. Див. BLOCK_GAP.
    "newgen_150i_11-16-16.png": ("2026-09-13", "11-16-16"),
    # 17.09.26, кадри з самих верстатів (теку `newgen_unread` пише застосунок,
    # коли екран JOBS видно, а назву прочитати не вдалось). Три верстати
    # мовчали тижнями: 250i — цифра №2 хвоста, «0» на відстані 36 від свого
    # еталона й 52 від чужої «3»; 150i — цифра №1, «2» рівно на порозі 28 при
    # потрібному відриві 12. Тобто не хибне читання, а чесна відмова: еталонів
    # для ЦИХ накреслень не було. Лікування — варіанти з цих самих кадрів
    # (`scripts/newgen_glyphs.py learn`), набір виріс із 78 до 122 без втрати
    # жодного старого.
    "newgen_250i_16-29-24.png": ("2026-09-17", "16-29-24"),
    "newgen_250i_12-26-09.png": ("2026-09-17", "12-26-09"),
    "newgen_150i_18-07-50.png": ("2026-09-17", "18-07-50"),
    # 02.10.26, 250i-Tolik, диск мультипрорахунку (Середюк ×2 + Басараб).
    # Назва довга, і тривалість «2H 08MIN» перенеслась ПІД неї — хвіст
    # читався з «…ISO2H08MIN», табло не знало, що фрезерується.
    "newgen_250i_03-02-10.png": ("2026-10-02", "03-02-10"),
    # 12.10.26, живі кадри Tolik (250i) і Olejka (150i), зняті для повної
    # назви програми (див. «Повна назва» нижче). Дата й час читаються тими
    # самими еталонами цифр, що й досі, — нових цифр не вчили.
    "newgen_250i_10-09-48.png": ("2026-10-12", "10-09-48"),
    "newgen_150i_09-49-56.png": ("2026-10-12", "09-49-56"),
    # 12.10.26, 16:22 — кадри, на яких випущена повна назва мовчала на всіх
    # трьох верстатах («7» у «7_16», «B» у «B2», «4» у «X45» — нових
    # накреслень не було серед еталонів назви). Дата й час — як і досі.
    "newgen_250i_15-13-42.png": ("2026-10-12", "15-13-42"),
    "newgen_250i_12-38-27.png": ("2026-10-12", "12-38-27"),
    "newgen_150i_15-43-29.png": ("2026-10-12", "15-43-29"),
    "newgen_150i_21-47-58.png": ("2026-10-13", "21-47-58"),
    # 03.11.26, 250i-Tolik (і 250i-Sec — той самий розклад). Назва на ТРИ
    # рядки: «PMMA25_25-» / «…_03-31-40.IS» / «O» — а праворуч від «O», у тому
    # ж рядку, тривалість «5H 53MIN». Вона доклеювалась у кінець назви, і хвіст
    # читався з неї: «цифру №1 не впізнано (8=85)» 3920 разів із 13.09.26 —
    # схоже на брак еталона, хоч еталони були ні до чого.
    "newgen_250i_03-31-40.png": ("2026-11-03", "03-31-40"),
    # 150i-Olejka 09.11.26: «D» в «D3» шрифту 150i не впізнавалась (D=71), назва
    # була лише датою й часом; довчено `learn --letters-only`.
    "newgen_150i_19-19-22.png": ("2026-11-06", "19-19-22"),
    # 250i-Tolik 15.11.26: «5--20-MONOLITH-A3-X55» — після «5--20-» літери стали
    # на іншу частку пікселя, «M» не впізнавалась (M=28 при межі 20), табло
    # показувало лише дату й час і не малювало диск; довчено `--letters-only`.
    "newgen_250i_09-39-27.png": ("2026-11-15", "09-39-27"),
    # 250i-Tolik 17.11.26, 53 % — кадр для смуги прогресу (test_machine_ocr:
    # «половина смуги не стає кнопкою на 100 %»); назва читається як є.
    "newgen_250i_tolik_53.png": ("2026-11-17", "18-23-59"),
    "newgen_250i_sec_prozrach.png": ("2026-11-18", "02-24-01"),
    "newgen_250i_tolik_prozrach.png": ("2026-11-18", "02-03-13"),
    # 250i-Sec 26.11.26: у черзі три програми, над поточною ▶ — зроблена із
    # зеленою ✓. Два кружки = «не знаємо, котра», і ТВ не показував назву.
    "newgen_250i_sec_done_above.png": ("2026-11-26", "17-00-11"),
    # 250i-Tolik 08.12.26: програму скопіювали в Провіднику, на екрані
    # «…_2026-12-08_04-01-26 — КОПИЯ.ISO». Після часу риска, а не «.ISO»,
    # і хвіст брався з кінця рядка — «цифру №2 хвоста не впізнано».
    "newgen_250i_04-01-26_copy.png": ("2026-12-08", "04-01-26"),
}
READABLE = {
    FRAME_250I.name: ("2026-09-04", "12-57-22"),
    "newgen_progress_0.png": ("2026-09-04", "12-57-22"),
    FRAME_150I.name: ("2026-09-04", "14-19-00"),
    **SHOP_FRAMES,
}


def _read(path):
    program = ng.read_newgen_program(Image.open(path))
    return (program.date, program.sum3d_id) if program else None


@pytest.mark.parametrize("name, expected", READABLE.items())
def test_reads_the_running_program_on_both_machines(name, expected):
    assert _read(FIX / name) == expected


def _templates_from(frames: dict[str, str]) -> dict[str, list]:
    """Еталони лише з цих кадрів (назва як на екрані) — без файла еталонів."""
    out: dict[str, list] = {}
    for name, title in frames.items():
        truth = title.replace("_", "")
        glyphs = ng._name_glyphs(Image.open(FIX / name))
        assert glyphs is not None and len(glyphs) == len(truth), name
        for glyph, char in zip(glyphs, truth):
            if char.isdigit():
                out.setdefault(char, []).append(ng._normalise(glyph.bits))
    return out


def test_a_shop_frame_reads_with_templates_that_never_saw_it(monkeypatch):
    """Навчене на кадрі читає сам кадр — це нічого не доводить. Тут 250i
    «16-38-52» читається еталонами з ІНШИХ кадрів: «6» у «16» стоїть у тій
    самій позиції й на сусідньому верстаті, тож один раз навчена — тримає."""
    monkeypatch.setattr(ng, "load_newgen_glyphs", lambda: _templates_from({
        FRAME_250I.name: "1_18-EMOTIONS-A1-X193_2026-09-04_12-57-22.ISO",
        "newgen_250i_16-14-29.png": "ZR18_18-MONOLITH-A2-X38_2026-09-10_16-14-29.ISO",
    }))
    assert _read(FIX / "newgen_250i_16-38-52.png") == ("2026-09-10", "16-38-52")


def test_a_lone_wrapped_letter_is_part_of_the_name():
    """«O» від «.ISO», перенесене саме на третій рядок (250i, 03.11.26).

    У рядку з одного символу немає чотирьох окремих відрізків, за якими
    шукається базова лінія, і він відкидався як уламок — хвіст зсувався на
    символ. Висота та сама, що рядком вище, — значить, це символи."""
    glyphs = ng._name_glyphs(Image.open(FIX / "newgen_250i_03-31-40.png"))
    assert glyphs is not None
    assert [g.line for g in glyphs].count(2) == 1, "третій рядок — рівно «O», без «5H 53MIN»"
    assert glyphs[-1].line == 2


def test_anything_glued_after_the_name_does_not_shift_the_tail(monkeypatch):
    """Сторож класу, а не випадку. Тривалість доклеювалась до назви тричі,
    щоразу інакше (збоку, під, в одному рядку), і кожного разу верстати
    тижнями мовчали. Тут сегментацію навмисно ламають назад — поріг проміжку
    вимкнено, «5H 53MIN» знову в рядку назви, — і хвіст однаково читається:
    він шукається за власною формою (`_tail_start`), а не береться з кінця."""
    monkeypatch.setattr(ng, "BLOCK_GAP", 10**6)
    glyphs = ng._name_glyphs(Image.open(FIX / "newgen_250i_03-31-40.png"))
    assert glyphs is not None and len(glyphs) > len(
        "PMMA25_25-PMMAPROZRACH-391_2026-11-03_03-31-40.ISO".replace("_", "")
    ), "тривалість мала б знову потрапити в рядок"
    picks, why = ng._tail_picks_in(glyphs, ng.load_newgen_glyphs())
    assert why is None
    program, _bad = ng._program_from_text("".join(p.char for p in picks))
    assert (program.date, program.sum3d_id) == ("2026-11-03", "03-31-40")


def test_a_copied_program_reads_as_the_original():
    """« — КОПИЯ» після часу (Провідник Windows) — та сама програма: Sum3D ID
    читається, а в назві приписки немає, як і в Sum3D."""
    image = Image.open(FIX / "newgen_250i_04-01-26_copy.png")
    glyphs = ng._name_glyphs(image)
    assert glyphs is not None
    start, copy = ng._tail_anchor(glyphs)
    assert copy is True
    program, why = ng.read_newgen_program_explained(image)
    assert why is None
    assert program.sum3d_id == "04-01-26" and program.iso_name.endswith("2026-12-08_04-01-26.iso")
    assert "КОПИ" not in program.iso_name.upper()


def test_ordinary_frames_are_not_taken_for_copies():
    """Звичайна назва знаходиться повним шаблоном — гілка копії не потрібна."""
    for name in READABLE:
        if name == "newgen_250i_04-01-26_copy.png":
            continue
        glyphs = ng._name_glyphs(Image.open(FIX / name))
        if glyphs is None:
            continue
        assert ng._tail_anchor(glyphs)[1] is False, name


def _tail_readings(glyphs) -> "list[tuple[str, str]]":
    """Усі правдоподібні (дата, час) хвоста — те, з чого обирає черга
    (`read_newgen_program_variants`), коли шрифт не відрізнив 3 від 8."""
    picks, why = ng._tail_picks_in(glyphs, ng.load_newgen_glyphs())
    assert why is None and picks is not None, why
    texts = ["".join(c) for c in product(*[p.options if p.char is None else (p.char,) for p in picks])]
    return [(p.date, p.sum3d_id) for p in (ng._program_from_text(t)[0] for t in texts) if p is not None]


@pytest.mark.parametrize("name, date, time", [
    ("250i_09-37-48.png", "2026-09-25", "09-37-48"),
    ("250i_15-13-05.png", "2026-10-05", "15-13-05"),
    ("250i_18-13-55.png", "2026-10-09", "18-13-55"),
    ("150i_15-39-01.png", "2026-11-01", "15-39-01"),
])
def test_every_inbox_crop_reads_its_date_and_time(name, date, time):
    """Кожен виріз, що доїхав зі скриньки невідомих екранів і ліг у фікстури,
    мусить читатись — упевнено або з вибором для черги: інакше виправлення
    одного верстата тихо ламає інший. Новий виріз з цеху — новий рядок тут."""
    readings = _tail_readings(ng.glyphs_from_name_row(Image.open(FIX / "newgen_rows" / name)))
    assert (date, time) in readings


def test_olejka_three_line_name_with_a_thin_dot_still_resolves():
    """150i-Olejka, виріз зі скриньки (4693 відмови до 01.11.26): «39-01.ISO»
    на третьому рядку, а крапка 3×3 з п'ятьма пікселями (заповнення 0.56)
    не проходила поріг 0.65 — і зсув на одному символі валив усю назву.

    Тепер хвіст розбирається; «3» у «39» шрифт сам не відрізняє від «8», але з
    двох варіантів правдоподібний лише один (хвилин 89 не буває), і рішення
    все одно за чергою (`read_newgen_program_variants`)."""
    glyphs = ng.glyphs_from_name_row(Image.open(ROWS / "150i_15-39-01.png"))
    dot = glyphs[-len(ng.TAIL):][ng.TAIL.index(".")]
    assert dot.bits.mean() < 0.65, "виріз мав би нести саме тонку крапку"
    assert ng._shape_class(dot) == "."
    assert _tail_readings(glyphs) == [("2026-11-01", "15-39-01")]


def test_the_round_dot_of_the_150i_is_a_dot():
    """Крапка — за формою, без еталонів: перевіряємо саме форму, щоб навчені
    з цього кадру цифри не прикривали її."""
    glyphs = ng._name_glyphs(Image.open(FIX / "newgen_150i_16-27-26.png"))
    dot = glyphs[-len(ng.TAIL):][ng.TAIL.index(".")]
    assert dot.bits.mean() < 0.8, "кадр мав би нести саме ту круглу крапку"
    assert ng._shape_class(dot) == "."


def test_templates_from_one_machine_read_the_other(monkeypatch):
    """Еталони лише з 250i (висота шрифту 18) читають 150i (висота 22).

    Саме на цьому тримається читання цифр, яких на верстаті ще не траплялось:
    у кадрі 150i немає ні 3, ні 5, ні 8, а в часі програми вони майже завжди є."""
    truth = "118-EMOTIONS-A1-X1932026-09-0412-57-22.ISO"
    glyphs = ng._name_glyphs(Image.open(FRAME_250I))
    assert glyphs is not None and len(glyphs) == len(truth)
    only_250i: dict[str, list] = {}
    for glyph, char in zip(glyphs, truth):
        if char.isdigit():
            only_250i.setdefault(char, []).append(ng._normalise(glyph.bits))
    monkeypatch.setattr(ng, "load_newgen_glyphs", lambda: only_250i)
    assert _read(FRAME_150I) == ("2026-09-04", "14-19-00")


def test_every_other_screen_stays_silent():
    """Жоден кадр, що не є JOBS нового покоління, не дає читання: RemiCORE,
    SUMMARY, перевірка програми, SISMA, шпалери."""
    others = [p for p in FIX.glob("*.png") if p.name not in READABLE]
    assert others, "фікстури чужих екранів зникли — тест був би порожнім"
    for path in others:
        assert _read(path) is None, path.name
        # І це не «відмова»: на чужому екрані читати нема чого, в лог — ні слова.
        assert ng.read_newgen_program_explained(Image.open(path)) == (None, None), path.name


def test_an_unread_jobs_screen_says_which_symbol_failed():
    """Екран JOBS видно, а назву не взято — причина з номером символу, щоб
    було видно, що донавчити (10.09.26 відмова була мовчазною)."""
    program, why = ng.read_newgen_program_explained(_paint(FRAME_250I, (525, 305, 545, 330)))
    assert program is None
    assert why and "№" in why


def _paint(path, box, colour=(66, 66, 66)):
    image = Image.open(path).convert("RGB")
    ImageDraw.Draw(image).rectangle(box, fill=colour)
    return image


def test_a_rubbed_out_digit_gives_nothing_not_a_shorter_number():
    # Остання «2» в «12-57-22» (250i): стерли — рядок не читається зовсім.
    image = _paint(FRAME_250I, (525, 305, 545, 330))
    assert ng.read_newgen_program(image) is None


def test_a_second_play_icon_means_we_do_not_know_which_runs():
    image = Image.open(FRAME_250I).convert("RGB")
    ImageDraw.Draw(image).ellipse((129, 430, 170, 471), fill=(0, 104, 178))
    assert ng.read_newgen_program(image) is None


def test_done_check_above_the_play_icon_is_not_a_second_current_job():
    """Зелена ✓ зробленої роботи над ▶ поточної: читається ▶, не мовчимо."""
    program = ng.read_newgen_program(Image.open(FIX / "newgen_250i_sec_done_above.png"))
    assert program is not None
    assert program.iso_name == "5_16-MONOLITH-A3-X110_2026-11-26_17-00-11.iso"


def test_two_play_icons_under_a_done_check_are_still_unknown():
    # ✓ відкинули, але ▶ лишилось дві — котра поточна, все одно не знаємо.
    image = Image.open(FIX / "newgen_250i_sec_done_above.png").convert("RGB")
    ImageDraw.Draw(image).ellipse((131, 529, 168, 566), fill=(0, 104, 188))
    assert ng.read_newgen_program(image) is None


def test_no_templates_no_reading(monkeypatch):
    monkeypatch.setattr(ng, "load_newgen_glyphs", lambda: {})
    assert _read(FRAME_250I) is None


# ── вбудова в опитування ───────────────────────────────────────────────────


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session


@pytest.fixture(autouse=True)
def _clean_states(monkeypatch, tmp_path):
    from app import log_throttle

    monkeypatch.setattr(ms, "_states", {})
    monkeypatch.setattr(ms, "save_frame", lambda *a, **k: None)
    monkeypatch.setattr(ms, "_store_machine_reading", lambda *a, **k: None)
    # Невпізнаний екран відкладає кадр у frames_root() — не в справжню теку.
    monkeypatch.setattr(ms, "frames_root", lambda: tmp_path)
    log_throttle.reset_for_tests()
    yield
    log_throttle.reset_for_tests()


def _agent():
    return ms.MachineTarget(name="250i", host="10.0.0.81", port=8765, agent_token="t")


def test_old_screen_program_needs_the_queue_and_fresh_full_name_does_not(db):
    """Власник 04.11.26: 250i-Tolik годину фрезерував бездоганно прочитану
    програму, а табло було порожнє, бо ID ще не вписали в таблицю. Повна свіжа
    назва показується й без черги; давня чи без позначки диска — лише з чергою."""
    frame = Image.open(FRAME_250I)
    fresh = datetime(2026, 9, 5, 12, 10)  # програма від 04.09 — вчора
    stale = datetime(2026, 9, 6, 0, 10)   # програма позавчорашня

    state = ms.poll_target(db, _agent(), None, now=stale, frame=frame, titles=["CORiTEC 250i PRO+"])
    assert state.sum3d_id is None, "давня програма без роботи в черзі не показується"

    state = ms.poll_target(db, _agent(), None, now=fresh, frame=frame, titles=["CORiTEC 250i PRO+"])
    assert state.sum3d_id == "12-57-22", "повна свіжа назва — і без черги"

    db.add(Order(source="lab", sheet_tab="04.09.26", row_number=3, sum3d_id="12-57-22"))
    db.commit()
    state = ms.poll_target(db, _agent(), None, now=stale, frame=frame, titles=["CORiTEC 250i PRO+"])
    assert state.sum3d_id == "12-57-22"
    assert "12-57-22" in (state.iso_name or "")


@pytest.mark.parametrize("name, today, expected, why", [
    ("13PMMA18_18-A1-X138_2026-11-04_11-59-01.iso", "2026-11-04", True, "бойовий 250i-Tolik"),
    ("13PMMA18_18-A1-X138_2026-11-04_11-59-01.iso", "2026-11-05", True, "учорашня"),
    ("13PMMA18_18-A1-X138_2026-11-04_11-59-01.iso", "2026-11-06", False, "позавчорашня"),
    ("13PMMA18_18-A1-X138_2026-11-05_11-59-01.iso", "2026-11-04", False, "дата з майбутнього"),
    ("2026-11-04_11-59-01.iso", "2026-11-04", False, "без позначки диска — лише цифри"),
])
def test_full_name_is_fresh(name, today, expected, why):
    made_on = name[-23:-13]
    program = ms.MillingProgram(iso_name=name, sum3d_id="11-59-01", date=made_on)
    now = datetime.fromisoformat(f"{today}T12:00:00")
    assert ms._full_name_is_fresh(program, now) is expected, why


@pytest.mark.parametrize("tab, archived, why", [
    ("04.08.26", False, "робота місячної давнини з тим самим часом доби"),
    ("04.09.26", True, "робота вже в архіві"),
])
def test_same_time_of_day_elsewhere_is_not_a_match(db, tab, archived, why):
    """Sum3D ID — лише час доби, і за місяці той самий `12-57-22` трапляється
    в різних роботах. Прив'язка — лише до живої роботи поруч із датою програми."""
    db.add(Order(source="lab", sheet_tab=tab, row_number=3, sum3d_id="12-57-22",
                 archived_at=datetime(2026, 9, 5) if archived else None))
    db.commit()
    state = ms.poll_target(db, _agent(), None, frame=Image.open(FRAME_250I), titles=[])
    assert state.sum3d_id is None, why


def test_unread_jobs_screen_is_logged_once_and_its_frame_kept(db, tmp_path, caplog):
    """Відмова на екрані JOBS — warning у лог і кадр у newgen_unread, але не
    на кожен тік: опитування йде кожні кілька секунд цілими годинами."""
    frame = _paint(FRAME_250I, (525, 305, 545, 330))
    with caplog.at_level("WARNING", logger=ms.logger.name):
        for _ in range(3):
            ms.poll_target(db, _agent(), None, frame=frame, titles=[])
    unread = [r for r in caplog.records if "назву програми не прочитано" in r.getMessage()]
    assert len(unread) == 1, [r.getMessage() for r in caplog.records]
    assert "№" in unread[0].getMessage()
    assert (tmp_path / "newgen_unread" / f"{_agent().key}.png").exists()


def test_other_screens_do_not_log_an_unread_name(db, tmp_path, caplog):
    with caplog.at_level("WARNING", logger=ms.logger.name):
        ms.poll_target(db, _agent(), None, frame=Image.open(FIX / "newgen_summary_done.png"), titles=[])
    assert not [r for r in caplog.records if "назву програми не прочитано" in r.getMessage()]
    assert not (tmp_path / "newgen_unread").exists()


def test_title_program_wins_over_the_screen(db):
    db.add(Order(source="lab", sheet_tab="04.09.26", row_number=3, sum3d_id="12-57-22"))
    db.commit()
    title = "Remote - zr18_18-Monolith-A3-x62_2026-09-02_23-04-33.iso"
    state = ms.poll_target(db, _agent(), None, frame=Image.open(FRAME_250I), titles=[title])
    assert state.sum3d_id == "23-04-33"


def test_silent_agent_and_unreadable_screen_keep_the_last_binding(db):
    """Агент не віддав заголовки, а кадр не читається — ми НЕ знаємо, що
    фрезерується, тож стару прив'язку не знімаємо (як і було до читання з екрана)."""
    db.add(Order(source="lab", sheet_tab="04.09.26", row_number=3, sum3d_id="12-57-22"))
    db.commit()
    ms.poll_target(db, _agent(), None, frame=Image.open(FRAME_250I), titles=[])
    state = ms.poll_target(db, _agent(), None, frame=Image.open(FIX / "newgen_summary_done.png"),
                           titles=None)
    assert state.sum3d_id == "12-57-22"
    # А відповів агент без програми і екран без рядка ▶ — знімаємо.
    state = ms.poll_target(db, _agent(), None, frame=Image.open(FIX / "newgen_summary_done.png"),
                           titles=[])
    assert state.sum3d_id is None


def test_name_row_crop_is_what_makes_learning_over_the_wire_possible():
    """Виріз рядка назви — у РІДНОМУ масштабі, і саме він рятує донавчання.

    Скринька невідомих екранів стискає кадр до 640 по довшій стороні, і MCP
    віддає таку саму копію. Тобто єдине, що доїжджає з цеху, — 640. А на 640
    рядок назви не сегментується ВЗАГАЛІ: жодного гліфа, тобто вчити шрифт із
    того, що ми можемо дістати, було неможливо — рівно та петля, заради якої
    скриньку й заводили.

    Виріз важить копійки, лишається в рідному масштабі й береться ТІЄЮ САМОЮ
    геометрією, що й читання, — інакше вчили б одне, а звіряли інше.
    """
    full = Image.open(FRAME_250I).convert("RGB")

    # На повному кадрі рядок читається, і виріз його накриває.
    assert ng._name_glyphs(full)
    crop = ng.name_row_crop(full)
    assert crop is not None
    box = ng._name_box(full)
    assert crop.size == (box[2] - box[0], box[3] - box[1])
    # Рідний масштаб: висота смужки — десятки пікселів, а не одиниці.
    assert crop.size[1] >= 50

    # А ось те, чому виріз узагалі потрібен.
    shrunk = full.resize((640, 400))
    assert ng._name_glyphs(shrunk) is None


def test_unreadable_screen_puts_the_native_crop_into_the_inbox(db, monkeypatch):
    """Кадр, на якому цифра не впізналась, лишає у скриньці ОБИДВА: зменшений
    кадр (щоб людина побачила екран) і виріз рядка в рідному масштабі (щоб було
    з чого вчити шрифт)."""
    from app.services import screen_inbox

    seen = {}

    def fake_note(db, **kw):
        seen.update(kw)
        return 1

    monkeypatch.setattr(screen_inbox, "note", fake_note)
    # Ламаємо розпізнавання одного символу, лишаючи екран самим собою.
    monkeypatch.setattr(ng, "MIN_MARGIN", 10_000.0)

    ms._program_from_screen(db, _agent(), Image.open(FRAME_250I).convert("RGB"))

    assert seen.get("reason") == "newgen_unread"
    crop = seen.get("zone_crop")
    assert crop is not None, "виріз рядка назви мусить їхати у скриньку"
    assert crop.size[1] >= 50, "виріз мусить бути в рідному масштабі"


@pytest.mark.parametrize("name, expected_chars", [
    ("newgen_150i_11-16-16.png", len("1_18-EMOTIONS-A2-X354_2026-09-13_11-16-16.ISO".replace("_", ""))),
    ("newgen_250i_16-29-49.png", len("2_16-MONOLITH-A3-5-X46_2026-09-13_16-29-49.ISO".replace("_", ""))),
    # Тривалість ПІД назвою, а не збоку (02.10.26).
    ("newgen_250i_03-02-10.png", len("PMMA16_16-A2-X184_2026-10-02_03-02-10.ISO".replace("_", ""))),
    # Тривалість у ТОМУ Ж рядку, що й перенесене «O» від «.ISO» (03.11.26).
    ("newgen_250i_03-31-40.png",
     len("PMMA25_25-PMMAPROZRACH-391_2026-11-03_03-31-40.ISO".replace("_", ""))),
])
def test_duration_is_not_glued_to_the_program_name(name, expected_chars):
    """У рядок назви не сміє потрапити тривалість («00H 38MIN»).

    Саме через це 150i не читався: там назва довша, тривалість підходить
    ближче, і проміжок склав 39 px при порозі 40 — одного пікселя забракло.
    Символи тривалості доклеювались у кінець, а хвіст беруть саме з кінця, тож
    читалась тривалість замість дати й часу. Виглядало це як брак еталона
    (дистанція 85), і шукати можна було довго.

    Вимір, на якому стоїть поріг: найширший проміжок УСЕРЕДИНІ назви — 16 px,
    найвужчий ДО тривалості — 39 px, на всіх бойових кадрах обох поколінь.
    """
    glyphs = ng._name_glyphs(Image.open(FIX / name))
    assert glyphs is not None
    assert len(glyphs) == expected_chars


@pytest.mark.parametrize("name", ["newgen_150i_11-16-16.png", "newgen_250i_16-29-49.png"])
def test_learning_from_the_crop_is_the_same_as_from_the_frame(name):
    """Виріз рядка назви дає ТІ САМІ символи, що й цілий кадр.

    Це і є та петля, заради якої виріз кладеться у скриньку: з цеху доїжджає
    лише він (кадр і скринька, і MCP віддають зменшеним до 640, а на 640 рядок
    не сегментується взагалі). Доти `_name_glyphs` на вирізі повертала
    порожньо — кружок ▶ шукається часткою ширини КАДРУ, а у вирізі його немає,
    — тож подивитись на виріз було можна, а навчити на ньому нічого.

    Символи звіряються побітово: якби виріз давав «майже такі самі» гліфи,
    еталон з нього був би еталоном не того, що читають.
    """
    full = Image.open(FIX / name).convert("RGB")
    from_frame = ng._name_glyphs(full)
    from_crop = ng.glyphs_from_name_row(ng.name_row_crop(full))

    assert from_frame and from_crop
    assert len(from_crop) == len(from_frame)
    for a, b in zip(from_frame, from_crop):
        assert a.cap == b.cap
        assert (a.bits == b.bits).all()


def test_a_named_idle_screen_beats_a_percent_conjured_from_nothing(db):
    """Верстат на екрані вибору файлу СТОЇТЬ, хоч геометрія й малює «0 %».

    Бойовий кадр 150i-Olejka (14.09.26): екран SELECT JOBS із порожньою текою
    завдань. Справжньої смуги там немає — `find_progress_bar` мовчить, — але
    геометричний читач нового покоління знаходить «0 %» на порожньому місці. А
    нуль це не None, тож стан ставав «фрезерує 0 %»: єдиний верстат, що висів
    окремим станом, поки решта чесно показувала «завершено» (скарга власника).

    Правило, яке це закриває: коли екран НАЗВАВ себе, його слово старше за
    число з геометрії. На екрані вибору файлу програми немає взагалі — отже й
    відсотка бути не може.
    """
    from app.machine_ocr import read_progress_percent, screen_meaning

    frame = Image.open(FIX / "newgen_150i_select_jobs.png").convert("RGB")
    # Те, з чого все почалось: екран упізнано, а число взялося з повітря.
    assert screen_meaning(frame) == "idle"
    assert read_progress_percent(frame) == 0

    state = ms.poll_target(db, _agent(), None, frame=frame, titles=[])
    assert state.idle_known is True
    assert state.percent is None, "слово екрана мусить відкинути вигадане число"

    card = ms.MachineCard(target=state.target, state=state, now=state.frame_at,
                          reads_percent=True)
    assert card.state_key == "idle"
    assert card.state_word == "стоїть"


def test_a_band_without_a_baseline_does_not_kill_the_whole_frame():
    """Смуга-уламок (підкреслення, облямівка) не валить читання кадру.

    Бойовий слід: у лозі цеху тричі з 13.09.26 лежав `ValueError: max() arg is
    an empty sequence` із `_program_from_screen` — сегментація шукала базову
    лінію серед рядків із ≥4 відрізками чорнила, а в такій смузі їх нема
    жодного. Кадр тоді не читався ВЗАГАЛІ, замість чесної відмови.
    """
    image = Image.new("RGB", (60, 24), (18, 18, 18))
    # Одна світла риска: у кожному рядку пікселів рівно один відрізок.
    ImageDraw.Draw(image).rectangle((8, 10, 40, 12), fill=(230, 230, 230))
    assert ng._glyphs_in_zone(image) == []


# ── Коли шрифт не дав відриву, вирішує черга ─────────────────────────────────
#
# `3` і `8` цього шрифту після зведення до спільного розміру розходяться на
# 12-16 при порозі відриву 12, тож кожне нове накреслення робило читання
# мовчазним: 2520 відмов на 150i-Olejka, 1102 на 250i-Sec, 926 на 250i-Tolik
# (скринька екранів, 27.09.26). Тут ту саму ситуацію відтворено чесно: еталони
# зліплено так, щоб одна цифра хвоста не мала відриву.


def _blurred_templates(ambiguous="7", twin="1"):
    """Еталони, у яких `ambiguous` не відрізнити від `twin`.

    Бітмапу справжньої цифри дописуємо ВАРІАНТОМ чужої — рівно те, що робить
    нове накреслення в цеху: дві цифри опиняються на однаковій відстані, і
    відриву немає.
    """
    truth = "118-EMOTIONS-A1-X1932026-09-0412-57-22.ISO"
    glyphs = ng._name_glyphs(Image.open(FRAME_250I))
    assert glyphs and len(glyphs) == len(truth)
    templates: dict[str, list] = {}
    for glyph, char in zip(glyphs, truth):
        if char.isdigit():
            templates.setdefault(char, []).append(ng._normalise(glyph.bits))
    templates[twin].extend(templates[ambiguous])
    return templates


def test_an_ambiguous_digit_alone_still_reads_nothing(monkeypatch):
    """Сам читач мовчить, як і раніше: варіанти — не прочитання."""
    monkeypatch.setattr(ng, "load_newgen_glyphs", lambda: _blurred_templates())
    program, why = ng.read_newgen_program_explained(Image.open(FRAME_250I))
    assert program is None
    assert why and "не впізнано" in why
    # Але правдоподібні прочитання є, і їх рівно два: 12-57-22 і 12-51-22.
    variants = {p.sum3d_id for p in ng.read_newgen_program_variants(Image.open(FRAME_250I))}
    assert variants == {"12-57-22", "12-51-22"}


def test_the_queue_resolves_the_digit_when_exactly_one_work_fits(db, monkeypatch):
    monkeypatch.setattr(ng, "load_newgen_glyphs", lambda: _blurred_templates())
    db.add(Order(source="lab", sheet_tab="04.09.26", row_number=3, sum3d_id="12-57-22"))
    db.commit()
    state = ms.poll_target(db, _agent(), None, frame=Image.open(FRAME_250I), titles=[])
    assert state.sum3d_id == "12-57-22"


def test_two_fitting_works_keep_the_machine_silent(db, monkeypatch):
    """Обидва прочитання є в черзі — вибирати між чужими роботами не можна."""
    monkeypatch.setattr(ng, "load_newgen_glyphs", lambda: _blurred_templates())
    db.add(Order(source="lab", sheet_tab="04.09.26", row_number=3, sum3d_id="12-57-22"))
    db.add(Order(source="lab", sheet_tab="04.09.26", row_number=4, sum3d_id="12-51-22"))
    db.commit()
    state = ms.poll_target(db, _agent(), None, frame=Image.open(FRAME_250I), titles=[])
    assert state.sum3d_id is None


def test_nothing_in_the_queue_keeps_the_old_unread_path(db, tmp_path, monkeypatch, caplog):
    """Жодне з прочитань не стоїть у черзі — поводимось як досі: мовчимо,
    пишемо причину в лог і кладемо кадр у скриньку."""
    monkeypatch.setattr(ng, "load_newgen_glyphs", lambda: _blurred_templates())
    with caplog.at_level("WARNING", logger=ms.logger.name):
        state = ms.poll_target(db, _agent(), None, frame=Image.open(FRAME_250I), titles=[])
    assert state.sum3d_id is None
    assert [r for r in caplog.records if "назву програми не прочитано" in r.getMessage()]
    assert (tmp_path / "newgen_unread" / f"{_agent().key}.png").exists()


def test_a_glyph_that_is_no_digit_at_all_gives_no_variants(monkeypatch):
    """Стерта цифра (у цеху — «8=85, 5=96») лишається мовчанням: черга тут
    ні до чого, вгадувати з нічого ми не починаємо."""
    monkeypatch.setattr(ng, "load_newgen_glyphs", lambda: _blurred_templates())
    assert ng.read_newgen_program_variants(_paint(FRAME_250I, (525, 305, 545, 330))) == []


def test_too_many_unsure_digits_give_no_variants(monkeypatch):
    """Дві непевні цифри — стеля: на трьох перебір дає до восьми прочитань, і
    «рівно одне збіглося» перестає бути рідкісною подією."""
    blurred = _blurred_templates()
    # Ще одна пара без відриву: тепер непевних цифр у хвості більше за дві
    # (нулів у «2026-09-04» кілька).
    blurred["9"].extend(blurred["0"])
    monkeypatch.setattr(ng, "load_newgen_glyphs", lambda: blurred)
    assert ng.read_newgen_program_variants(Image.open(FRAME_250I)) == []


def _picks_for(text, unsure_at, options):
    """Хвіст «2026-09-0412-57-22.I??» посимвольно, з однією непевною цифрою."""
    picks = []
    for index, char in enumerate(text):
        if index == unsure_at:
            picks.append(ng._Pick(None, tuple(options)))
        else:
            picks.append(ng._Pick(char, (char,)))
    return picks


TAIL_TEXT = "2026-09-0412-57-22.I??"


def test_the_helper_test_itself_reads_a_valid_tail(monkeypatch):
    """Сторож для двох тестів нижче: хвіст справді складається в програму.

    Перша версія тесту стелі була зелена й БЕЗ стелі — вона годувала читачу
    несправжній хвіст, той не складався в дату, і порожній список означав
    «сміття на вході», а не «перебір зупинено».
    """
    monkeypatch.setattr(
        ng, "_tail_picks", lambda image, templates: (_picks_for(TAIL_TEXT, 5, "09"), None)
    )
    monkeypatch.setattr(ng, "load_newgen_glyphs", lambda: {"0": []})
    got = {p.sum3d_id for p in ng.read_newgen_program_variants(Image.open(FRAME_250I))}
    assert got == {"12-57-22"}, "дві дати, один час — обидві мусять прочитатись"


def test_a_smeared_digit_with_many_candidates_is_not_brute_forced(monkeypatch):
    """Розмазаний гліф може лягти в межі MAX_DISTANCE від пів десятка цифр.

    Кожне прочитання коштує запиту в базу НА КОЖНОМУ тіку опитування, доки
    екран не прочитається, тож перебір має стелю: краще мовчати, ніж
    перебирати. На наявних еталонах більше двох претендентів не буває жодного
    разу — тут це відтворено штучно.
    """
    monkeypatch.setattr(
        ng, "_tail_picks",
        lambda image, templates: (_picks_for(TAIL_TEXT, 17, "0123456789"), None),
    )
    monkeypatch.setattr(ng, "load_newgen_glyphs", lambda: {"0": []})
    assert ng.read_newgen_program_variants(Image.open(FRAME_250I)) == []


def test_two_candidates_still_go_through(monkeypatch):
    """Звичайний випадок (двоє претендентів) стеля не чіпає."""
    monkeypatch.setattr(
        ng, "_tail_picks",
        lambda image, templates: (_picks_for(TAIL_TEXT, 17, "28"), None),
    )
    monkeypatch.setattr(ng, "load_newgen_glyphs", lambda: {"0": []})
    got = {p.sum3d_id for p in ng.read_newgen_program_variants(Image.open(FRAME_250I))}
    assert got == {"12-57-22", "12-57-28"}


@pytest.mark.parametrize("size", [(60, 20), (200, 40), (5, 5), (300, 1)])
def test_degenerate_zone_never_raises(size):
    """`_glyphs_in_zone` на вироджених/порожніх зонах не кидає ValueError.

    Бойовий випадок 27.09.26: `max(pieces)` на порожній смузі падав
    «max() arg is an empty sequence» із `_program_from_screen` — 398 разів за
    2 год на цеховому ПК, кожне будувало traceback і крутило numpy намарно.
    Guard `if not bases` нижче ставили саме проти цього, але на другий max;
    падав перший. Тут — усі краї: біле, чорне, вузьке, однопіксельне."""
    for colour in ((255, 255, 255), (0, 0, 0), (128, 128, 128)):
        zone = Image.new("RGB", size, colour)
        # Не має кидати — повертає None або список гліфів.
        result = ng._glyphs_in_zone(zone)
        assert result is None or isinstance(result, list)


def test_thin_ink_stripe_does_not_crash():
    """Смуга з тонкою горизонтальною рискою чорнила (підкреслення/рамка без
    рядка символів) — саме той клас входу, що давав порожній `pieces`."""
    zone = Image.new("RGB", (120, 30), (255, 255, 255))
    draw = ImageDraw.Draw(zone)
    draw.line((0, 15, 119, 15), fill=(20, 20, 20), width=1)
    result = ng._glyphs_in_zone(zone)
    assert result is None or isinstance(result, list)


def test_broken_frame_read_error_is_throttled(db, monkeypatch, caplog):
    """Виняток читання кадру логується РАЗ на годину, не щотіку.

    Битий кадр читається кожні 5-6 с на кожному верстаті; без глушника він
    спамив повний traceback — 398 разів за 2 год у цеху 27.09.26, кожен коштує
    форматування стеку. Тут: 10 підряд винятків → рівно один запис у лог."""
    import logging

    def boom(_frame):
        raise ValueError("max() arg is an empty sequence")

    monkeypatch.setattr(ms, "read_newgen_program_explained", boom)
    frame = Image.open(FRAME_250I)
    target = _agent()

    with caplog.at_level(logging.ERROR, logger="app.services.machines"):
        for _ in range(10):
            assert ms._program_from_screen(db, target, frame) is None

    errors = [r for r in caplog.records if "не прочитано" in r.getMessage()]
    assert len(errors) == 1, f"очікував 1 запис, було {len(errors)}"


# ── Повна назва програми: початок до дати (12.10.26) ─────────────────────────
#
# Табло цеху показує біля диска весь рядок програми. Що ламається тихо:
# - вгадана літера чи загублене `_` показали б на телевізорі назву, якої на
#   верстаті немає, — тому будь-який сумнів дає назву БЕЗ початку (дата й
#   час, як досі), а не «майже правильну»;
# - літеру, якої ще не вчили, читач мусить не впізнати, а не підставити
#   найсхожішу (D замість O, Q замість O) — це перевіряється викиданням
#   кожного символу з еталонів по черзі;
# - дата, час і прив'язка до черги від початку назви не залежать ніяк.
#
# Назви нижче прочитано з кадрів очима (як на екрані; `.ISO` стає `.iso`).
FULL_NAMES = {
    FRAME_250I.name: "1_18-EMOTIONS-A1-X193_2026-09-04_12-57-22",
    "newgen_progress_0.png": "1_18-EMOTIONS-A1-X193_2026-09-04_12-57-22",
    FRAME_150I.name: "1_14-EMOTIONS-B1-X71_2026-09-04_14-19-00",
    "newgen_250i_16-14-29.png": "ZR18_18-MONOLITH-A2-X38_2026-09-10_16-14-29",
    "newgen_250i_16-38-52.png": "333316-MONOLITH-C3-X03_2026-09-10_16-38-52",
    "newgen_150i_16-27-26.png": "2_14-MONOLITH-A3-X78_2026-09-10_16-27-26",
    "newgen_250i_16-29-49.png": "2_16-MONOLITH-A3-5-X46_2026-09-13_16-29-49",
    "newgen_150i_11-16-16.png": "1_18-EMOTIONS-A2-X354_2026-09-13_11-16-16",
    "newgen_250i_16-29-24.png": "2_16-MONOLITH-A3-X83_2026-09-17_16-29-24",
    "newgen_250i_12-26-09.png": "1_14-MONOLITH-A3-X80_2026-09-17_12-26-09",
    "newgen_150i_18-07-50.png": "ZR16_16-MONOLITH-A3-5-X48_2026-09-17_18-07-50",
    "newgen_250i_10-09-48.png": "6PMMA25_25-BL3-X36_2026-10-12_10-09-48",
    "newgen_150i_09-49-56.png": "1_12-MONOLITH-A3-5-X12_2026-10-12_09-49-56",
    # Цифра «2» в «A2» мала накреслення, якого не було серед еталонів, —
    # доти початок назви тут не читався; довчено в `name_digits` 12.10.26.
    "newgen_250i_03-02-10.png": "PMMA16_16-A2-X184_2026-10-02_03-02-10",
    "newgen_250i_15-13-42.png": "7_16-MONOLITH-A3-X92_2026-10-12_15-13-42",
    "newgen_250i_12-38-27.png": "14_25-MONOLITH-B2-X04_2026-10-12_12-38-27",
    "newgen_150i_15-43-29.png": "7_18-MONOLITH-A2-X45_2026-10-12_15-43-29",
    "newgen_150i_21-47-58.png": "3_14-MONOLITH-A1-X17_2026-10-13_21-47-58",
    "newgen_150i_19-19-22.png": "5_20-MONOLITH-D3-X06_2026-11-06_19-19-22",
    "newgen_250i_09-39-27.png": "5--20-MONOLITH-A3-X55_2026-11-15_09-39-27",
    # 250i-Sec 18.11.26: «R» після «P» і «C» у PROZRACH мали накреслення, яких
    # не було серед еталонів, — табло показувало лише дату й час і не знало
    # диска («давній симптом», власник). Довчено `--letters-only`.
    "newgen_250i_sec_prozrach.png": "PMMA25_25-PMMAPROZRACH-399_2026-11-18_02-24-01",
    # 250i-Tolik того ж дня: «Z» у PROZRACH (еталон «Z» був лише з MONOLITH-ZNATURE).
    "newgen_250i_tolik_prozrach.png": "PMMA20_20-PROZRACH-875_2026-11-18_02-03-13",
}
# Вирізи рядка назви зі скриньки невідомих екранів (kmill_frame part="zone",
# рідний масштаб, 250i-Sec 25.09–09.10.26). Кружка ▶ у них немає, тож тут
# перевіряється саме розбір рядка.
ROWS = FIX / "newgen_rows"
ROW_NAMES = {
    "250i_09-37-48.png": "ZR18_18-MONOLITH-A2-X42_2026-09-25_09-37-48",
    "250i_15-13-05.png": "DDD_14-MONOLITH-A3-X86_2026-10-05_15-13-05",
    "250i_18-13-55.png": "1--18-ZNATURE-A3-5-X06_2026-10-09_18-13-55",
}


def _head(full: str) -> str:
    return full.rsplit("_", 2)[0]


@pytest.mark.parametrize("name, full", FULL_NAMES.items())
def test_the_whole_program_line_is_read(name, full):
    """Перенос на другий рядок, `_`, літери й цифри — назва як на екрані."""
    program = ng.read_newgen_program(Image.open(FIX / name))
    assert program is not None
    assert program.iso_name == f"{full}.iso"
    # Sum3D ID і дата — ті самі, що й без початку назви.
    assert (program.date, program.sum3d_id) == READABLE[name]


@pytest.mark.parametrize("name, full", FULL_NAMES.items())
def test_an_unreadable_head_leaves_date_and_time_alone(monkeypatch, name, full):
    """Символ початку назви не впізнано (тут — «M» викинуто з еталонів, так
    виглядає нове накреслення): назва — лише дата й час, і саме ті."""
    without = {k: v for k, v in ng.load_newgen_name_glyphs().items() if k != "M"}
    monkeypatch.setattr(ng, "load_newgen_name_glyphs", lambda: without)
    program = ng.read_newgen_program(Image.open(FIX / name))
    assert (program.date, program.sum3d_id) == READABLE[name]
    date_time = full[len(_head(full)) + 1:]
    expected = f"{full}.iso" if "M" not in _head(full) else f"{date_time}.iso"
    assert program.iso_name == expected


def test_prefix_from_name_row_crops():
    for name, full in ROW_NAMES.items():
        layout = ng._layout_in_zone(Image.open(ROWS / name))
        assert ng._name_prefix(layout) == (_head(full), None), name


def test_name_templates_never_touch_the_date_and_time_set():
    """Еталони назви (`letters`, `name_digits`) — окремі розділи: набір, яким
    читаються дата й час, від навчання назви не змінюється ні на бітмапу."""
    import json

    raw = json.loads((Path(__file__).resolve().parents[1] / ng.NEWGEN_GLYPHS_PATH).read_text(encoding="utf-8"))
    tail = ng.load_newgen_glyphs()
    assert {k: len(v) for k, v in tail.items()} == {k: len(v) for k, v in raw["digits"].items()}
    for char, variants in raw.get("name_digits", {}).items():
        assert char.isdigit()
        for rows in variants:
            assert rows not in raw["digits"].get(char, []), "дубль еталона хвоста в name_digits"


def _all_layouts():
    for name, full in FULL_NAMES.items():
        yield name, full, ng._name_layout(Image.open(FIX / name).convert("RGB"))
    for name, full in ROW_NAMES.items():
        yield name, full, ng._layout_in_zone(Image.open(ROWS / name))


def test_a_symbol_never_learned_is_never_guessed(monkeypatch):
    """Кожен символ початку назви по черзі викидаємо з еталонів — так
    виглядає літера, якої ще не вчили. Читач мусить змовчати, а не підставити
    найсхожішу (D замість O, 8 замість 3): назва або точна, або порожня."""
    full_templates = ng.load_newgen_name_glyphs()
    checked = 0
    for name, full, layout in _all_layouts():
        for char in sorted(set(_head(full)) - set("-_.")):
            without = {k: v for k, v in full_templates.items() if k != char}
            monkeypatch.setattr(ng, "load_newgen_name_glyphs", lambda t=without: t)
            prefix, why = ng._name_prefix(layout)
            assert prefix == "", f"{name}: без «{char}» прочитано {prefix!r}"
            assert why
            checked += 1
    assert checked > 150


def test_the_exact_copy_shortcut_changes_no_answer(monkeypatch):
    """Точна копія вивченої бітмапи береться зі словника, без порівнянь
    (−6 мс на кадр). Відповідь мусить бути тією самою, що й повним
    порівнянням, — разом із причиною відмови."""
    full_templates = ng.load_newgen_name_glyphs()
    assert full_templates.exact, "без словника тест нічого не перевіряв би"
    plain = dict(full_templates)
    for _name, _full, layout in _all_layouts():
        fast = ng._name_prefix(layout)
        monkeypatch.setattr(ng, "load_newgen_name_glyphs", lambda: plain)
        assert ng._name_prefix(layout) == fast
        monkeypatch.setattr(ng, "load_newgen_name_glyphs", lambda: full_templates)


def test_head_read_with_letters_that_never_saw_the_frame(monkeypatch):
    """Еталони з ІНШИХ кадрів читають живий кадр 150i 12.10.26 цілком.

    Навчене на кадрі читає сам кадр — це нічого не доводить. Тут еталони
    літер зібрано з решти кадрів (обох верстатів), а цифри — ті самі, що й для
    хвоста, і цього кадру вони теж не бачили."""
    import json

    target = "newgen_150i_09-49-56.png"
    raw = json.loads((Path(__file__).resolve().parents[1] / ng.NEWGEN_GLYPHS_PATH).read_text(encoding="utf-8"))
    # Цифри — лише набір хвоста (його вчили задовго до цього кадру) і цифри
    # назви з ІНШИХ кадрів; `name_digits` з файла не беремо: там є й цей кадр.
    pool: dict[str, list] = {
        char: [ng._name_norm(np.array([[c == "1" for c in row] for row in rows], dtype=bool)) for rows in variants]
        for char, variants in raw["digits"].items()
    }
    for name, full, layout in _all_layouts():
        if name == target:
            continue
        for glyph, char in zip(layout.glyphs, full.replace("_", "")):
            if char.isalnum():
                pool.setdefault(char, []).append(ng._name_norm(glyph.bits))
    templates = {k: np.stack(v) for k, v in pool.items()}
    monkeypatch.setattr(ng, "load_newgen_name_glyphs", lambda: templates)
    program = ng.read_newgen_program(Image.open(FIX / target))
    assert program.iso_name == f"{FULL_NAMES[target]}.iso"


def test_no_letter_templates_means_todays_name(monkeypatch):
    """Еталонів для назви немає — назва рівно така, як до 12.10.26."""
    monkeypatch.setattr(ng, "load_newgen_name_glyphs", lambda: {})
    for name, (day, time) in READABLE.items():
        program = ng.read_newgen_program(Image.open(FIX / name))
        assert program.iso_name == f"{day}_{time}.iso", name


def test_ink_below_the_baseline_that_is_no_underscore_drops_the_head():
    """Пляма під літерою (хвіст Q, кома, уламок) — не `_`: початку немає, а
    дата й час читаються як завжди. Малюємо її під «M» у «EMOTIONS»."""
    image = _paint(FRAME_250I, (280, 288, 283, 290), colour=(240, 240, 240))
    program = ng.read_newgen_program(image)
    assert (program.date, program.sum3d_id) == ("2026-09-04", "12-57-22")
    assert program.iso_name == "2026-09-04_12-57-22.iso"
    assert "не підкреслення" in ng.read_newgen_name_prefix_explained(image)[1]


def _layout_250i():
    return ng._name_layout(Image.open(FRAME_250I).convert("RGB"))


def test_a_lost_underscore_is_not_glued_over():
    """`_` у початку назви не знайшлося — злите «118-EMOTIONS» було б
    вигадкою. Проміжок на його місці ширший за будь-який між літерами."""
    layout = _layout_250i()
    assert ng._name_prefix(layout)[0] == "1_18-EMOTIONS-A1-X193"
    assert [m for m in layout.marks if m.line == 0], "у кадрі мало б бути «1_18»"
    broken = replace(layout, marks=[m for m in layout.marks if m.line != 0])
    prefix, why = ng._name_prefix(broken)
    assert prefix == "" and "пробіл" in why


def test_underscores_must_sit_before_date_and_time():
    layout = _layout_250i()
    last = [m for m in layout.marks if m.line == 1][-1]
    broken = replace(layout, marks=[m for m in layout.marks if m is not last])
    prefix, why = ng._name_prefix(broken)
    assert prefix == "" and "перед датою" in why


def _with_line_break_after(layout, index):
    """Той самий розклад, але перший рядок перенесено після символу `index`."""
    glyphs = [replace(g, line=g.line + 1) if (g.line > 0 or i > index) else g
              for i, g in enumerate(layout.glyphs)]
    marks = [replace(m, line=m.line + 1) if m.line > 0 else m for m in layout.marks]
    return replace(layout, glyphs=glyphs, marks=marks)


def test_a_wrap_not_after_a_dash_could_hide_a_space():
    """Софт переносить назву після «-». Перенос посеред слова («EMO|TIONS»)
    міг би бути переносом на пробілі — склеювати слова навмання не можна."""
    layout = _layout_250i()
    # «1_18-EMOTIONS-A1-»: символи 1,1,8,-,E,M,O,T,I,O,N,S,-,A,1,-
    after_dash = ng._name_prefix(_with_line_break_after(layout, 3))
    assert after_dash[0] == "1_18-EMOTIONS-A1-X193"
    mid_word = ng._name_prefix(_with_line_break_after(layout, 6))
    assert mid_word[0] == "" and "перенос" in mid_word[1]


def test_a_gap_like_a_space_drops_the_head():
    """Пробіл символа не має: без перевірки проміжку «EMO TIONS» прочиталось
    би як «EMOTIONS»."""
    layout = _layout_250i()
    shift = 8  # px при висоті рядка 18 — 0.44: пробіл, а не відступ літер
    cut = layout.glyphs[6].left
    glyphs = [replace(g, left=g.left + shift) if g.line == 0 and i > 6 else g
              for i, g in enumerate(layout.glyphs)]
    marks = [replace(m, left=m.left + shift, right=m.right + shift) if m.line == 0 and m.left > cut else m
             for m in layout.marks]
    prefix, why = ng._name_prefix(replace(layout, glyphs=glyphs, marks=marks))
    assert prefix == "" and "пробіл" in why


def test_one_dash_is_a_dash_two_glued_are_nothing():
    single = ng._Glyph(bits=np.ones((3, 7), dtype=bool), top=8, cap=18)
    glued = ng._Glyph(bits=np.ones((3, 15), dtype=bool), top=8, cap=18)
    assert ng._name_char(single, {})[0] == "-"
    assert ng._name_char(glued, {})[0] is None


def test_an_unsure_tail_digit_does_not_make_the_head_unsure(monkeypatch):
    """Коли хвіст вирішує черга, назва все одно повна: початок від хвоста не
    залежить."""
    monkeypatch.setattr(ng, "load_newgen_glyphs", lambda: _blurred_templates())
    variants = ng.read_newgen_program_variants(Image.open(FRAME_250I))
    assert variants
    assert all(p.iso_name.startswith("1_18-EMOTIONS-A1-X193_2026-09-04_") for p in variants)


@pytest.mark.parametrize("reader", ["read_newgen_program_explained", "read_newgen_program_variants"])
def test_the_frame_is_cut_once_per_read(monkeypatch, reader):
    """Сегментація — ~15 мс із ~20 на кадр JOBS, а читач іде на кожному тіку
    кожного верстата по черзі. Початок назви мусить братися з того самого
    розкладу, що й хвіст, а не різати кадр удруге."""
    # Еталони — заздалегідь: `_blurred_templates` сам ріже кадр, і рахувався б.
    blurred = _blurred_templates()
    monkeypatch.setattr(ng, "load_newgen_glyphs", lambda: blurred)
    calls = []
    real = ng._layout_in_zone

    def counting(zone):
        calls.append(1)
        return real(zone)

    monkeypatch.setattr(ng, "_layout_in_zone", counting)
    getattr(ng, reader)(Image.open(FRAME_250I))
    assert len(calls) == 1


def test_every_reader_of_iso_name_takes_the_full_name(db):
    """Повна назва йде тими самими шляхами, що назва RemiCORE із заголовка:
    розбір `.iso` (видача, «де лежить»), прив'язка до черги, стан верстата."""
    from app.machine_ocr import parse_iso_title

    program = ng.read_newgen_program(Image.open(FRAME_250I))
    parsed = parse_iso_title(program.iso_name)
    assert (parsed.sum3d_id, parsed.date, parsed.iso_name) == (
        program.sum3d_id, program.date, program.iso_name)

    db.add(Order(source="lab", sheet_tab="04.09.26", row_number=3, sum3d_id="12-57-22"))
    db.commit()
    state = ms.poll_target(db, _agent(), None, now=datetime(2026, 9, 4, 12, 10),
                           frame=Image.open(FRAME_250I), titles=[])
    assert state.sum3d_id == "12-57-22"
    assert state.iso_name == "1_18-EMOTIONS-A1-X193_2026-09-04_12-57-22.iso"


def test_learn_refuses_a_typo_that_matches_another_symbol(tmp_path, monkeypatch, capsys):
    """`learn` з одруківкою «0» замість «O» нічого не пише: ця бітмапа вже є
    еталоном «O», а помилковий еталон гірший за жоден."""
    import importlib.util
    import json

    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location("newgen_glyphs_script", root / "scripts" / "newgen_glyphs.py")
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    glyphs_file = tmp_path / "glyphs.json"
    original = (root / ng.NEWGEN_GLYPHS_PATH).read_text(encoding="utf-8")
    glyphs_file.write_text(original, encoding="utf-8")
    monkeypatch.setattr(script, "GLYPHS_FILE", glyphs_file)

    assert script.learn(FRAME_250I, "1_18-EM0TIONS-A1-X193_2026-09-04_12-57-22.ISO") == 1
    assert glyphs_file.read_text(encoding="utf-8") == original
    # Правильна назва — не відмова, і нового нічого (усе вже вивчено).
    assert script.learn(FRAME_250I, FULL_NAMES[FRAME_250I.name] + ".ISO") == 0
    assert json.loads(glyphs_file.read_text(encoding="utf-8")) == json.loads(original)
    capsys.readouterr()


# ── Назва без дати й часу Sum3D (власник 09.11.26) ────────────────────────────
# 250i-Tolik і 250i-Sec фрезерували `DDD.ISO`: строгий читач мовчав (хвоста
# `дата_час` немає), і табло було порожнє. Таку назву показуємо як є.
BARE_NAMES = {
    "newgen_250i_ddd.png": "DDD.ISO",
    "newgen_250i_ddd_sec.png": "DDD.ISO",
}


@pytest.mark.parametrize("name, bare", BARE_NAMES.items())
def test_a_name_without_sum3d_is_read_as_is(name, bare):
    image = Image.open(FIX / name).convert("RGB")
    assert ng.read_newgen_program(image) is None  # строгий читач не змінився
    assert ng.read_newgen_bare_name(image) == (bare, None)


def test_bare_reader_never_touches_a_dated_name_or_another_screen():
    """Назва з датою — справа строгого читача: коли він відмовив, тут нічого
    не вигадується. Чужі екрани — тиша без причини."""
    for path in FIX.glob("*.png"):
        if path.name in BARE_NAMES:
            continue
        name, _why = ng.read_newgen_bare_name(Image.open(path).convert("RGB"))
        assert name is None, path.name


def test_bare_name_with_an_unlearned_letter_stays_silent(monkeypatch):
    without = {k: v for k, v in ng.load_newgen_name_glyphs().items() if k != "D"}
    monkeypatch.setattr(ng, "load_newgen_name_glyphs", lambda: without)
    name, why = ng.read_newgen_bare_name(Image.open(FIX / "newgen_250i_ddd.png").convert("RGB"))
    assert name is None and "символ №1" in why
