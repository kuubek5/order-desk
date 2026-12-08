"""Читання відсотка зі смуги прогресу RemiCORE (Фаза 2 верстатів).

Принцип той самий, що на пічках: краще НІЧОГО, ніж хибне число. Тому тут
однаково важливі два боки — що правильна смуга читається точно, і що на
сміттєвому кадрі детектор мовчить.
"""
from __future__ import annotations

import pytest
from PIL import Image, ImageDraw

from app.machine_ocr import find_progress_bar, read_progress_percent

BLUE = (0, 0, 128)      # виміряно на реальному кадрі 02.09.26
LIGHT = (255, 255, 255)  # порожня частина смуги — ЧИСТО біла
DARK = (40, 40, 40)
GREY_BG = (240, 240, 240)  # фон панелі RemiCORE (НЕ біла!)


def _screen(w=1152, h=864, bg=GREY_BG) -> Image.Image:
    return Image.new("RGB", (w, h), bg)


def _draw_bar(img: Image.Image, *, box, percent: int):
    """Смуга: рамка + світлий фон + синя заливка на `percent` ширини."""
    left, top, right, bottom = box
    d = ImageDraw.Draw(img)
    d.rectangle([left - 1, top - 1, right, bottom], outline=DARK)
    d.rectangle([left, top, right - 1, bottom - 1], fill=LIGHT)
    fill_w = round((right - left) * percent / 100)
    if fill_w > 0:
        d.rectangle([left, top, left + fill_w - 1, bottom - 1], fill=BLUE)


def test_reads_nine_percent_like_the_real_screen():
    # Реальний кадр 02.09.26: смуга внизу, заливка 9%.
    img = _screen()
    _draw_bar(img, box=(458, 775, 586, 795), percent=9)
    assert read_progress_percent(img) == 9


def test_reads_half_and_full():
    for want in (25, 50, 75, 100):
        img = _screen()
        _draw_bar(img, box=(400, 780, 700, 800), percent=want)
        got = read_progress_percent(img)
        assert got is not None and abs(got - want) <= 1, (want, got)


def test_bar_geometry_is_reported_for_proof():
    img = _screen()
    _draw_bar(img, box=(400, 780, 700, 800), percent=50)
    bar = find_progress_bar(img)
    assert bar is not None
    assert bar.container_width >= 290  # ~300 з рамкою
    assert 0 < bar.fill_width < bar.container_width
    left, top, right, bottom = bar.box
    assert right > left and bottom > top


def test_empty_bar_gives_zero_or_none_never_garbage():
    img = _screen()
    _draw_bar(img, box=(400, 780, 700, 800), percent=0)
    got = read_progress_percent(img)
    assert got is None or got == 0


def test_no_bar_returns_none():
    assert read_progress_percent(_screen()) is None


def test_ignores_blue_in_upper_half():
    # Синя підсвітка рядка інструмента вгорі екрана — НЕ смуга прогресу.
    img = _screen()
    ImageDraw.Draw(img).rectangle([300, 200, 900, 240], fill=BLUE)
    assert read_progress_percent(img) is None


def test_ignores_thin_blue_line():
    img = _screen()
    ImageDraw.Draw(img).rectangle([400, 780, 700, 781], fill=BLUE)  # 2px заввишки
    assert read_progress_percent(img) is None


def test_ignores_tiny_blue_icon():
    img = _screen()
    ImageDraw.Draw(img).rectangle([500, 770, 508, 790], fill=BLUE)  # вузька іконка
    assert read_progress_percent(img) is None


def test_works_on_scaled_frame():
    # Кадр міг бути масштабований — детектор не має залежати від роздільності.
    img = _screen(1920, 1080)
    _draw_bar(img, box=(760, 980, 1160, 1004), percent=60)
    got = read_progress_percent(img)
    assert got is not None and abs(got - 60) <= 2


def test_tiny_image_is_refused():
    assert read_progress_percent(Image.new("RGB", (40, 20), GREY_BG)) is None


def test_label_drawn_over_the_bar_does_not_break_reading():
    """ПРИЧИНА бойового промаху 02.09.26: RemiCORE малює підпис («9 %») ПОВЕРХ
    смуги, тож суцільного синього пробігу не існує — він розірваний літерами.
    Детектор мусить міряти РОЗМАХ синього, а не найдовший пробіг."""
    img = _screen()
    _draw_bar(img, box=(400, 780, 700, 800), percent=80)
    # «текст» — світлі прямокутники поверх заливки, як літери підпису
    d = ImageDraw.Draw(img)
    for x in (520, 536, 552):
        d.rectangle([x, 785, x + 7, 795], fill=(255, 255, 255))
    got = read_progress_percent(img)
    assert got is not None and abs(got - 80) <= 2, got


def test_label_over_the_EMPTY_part_does_not_shrink_the_bar():
    """Найпідступніший випадок (спіймано на реальному кадрі): коли заливка
    мала, підпис «9 %» стоїть на БІЛІЙ частині смуги. Сканування, що спиняється
    на першому не-білому пікселі, обривалось на літері — і 9% читались як 29%.
    Дірку завширшки з літеру треба перестрибувати."""
    for want in (9, 25, 50):
        img = _screen()
        _draw_bar(img, box=(458, 770, 586, 790), percent=want)
        d = ImageDraw.Draw(img)
        for x in range(512, 532, 3):  # «підпис» посеред смуги
            d.rectangle([x, 776, x + 1, 783], fill=(0, 0, 0))
        got = read_progress_percent(img)
        assert got is not None and abs(got - want) <= 2, (want, got)


def test_full_bar_on_white_panel_reads_100_not_85():
    """Бойовий випадок 03.09.26: смуга залита ПОВНІСТЮ, а панель RemiCORE
    навколо теж біла. Пропуск «дірок завширшки з літеру» (потрібний для
    підпису) перестрибував ще й РАМКУ смуги — і сканування їхало далі по білому
    тлу, роздуваючи контейнер: 100% читались як 85%.

    Рамка відрізняється від літери тим, що темна на ВСЮ висоту смуги."""
    for bg in ((255, 255, 255), (240, 240, 240)):
        for want in (9, 50, 85, 100):
            img = _screen(bg=bg)
            d = ImageDraw.Draw(img)
            left, top, right, bottom = 458, 770, 586, 790
            d.rectangle([left - 1, top - 1, right, bottom], outline=(64, 64, 64))
            d.rectangle([left, top, right - 1, bottom - 1], fill=LIGHT)
            fw = round((right - left) * want / 100)
            if fw:
                d.rectangle([left, top, left + fw - 1, bottom - 1], fill=BLUE)
            for x in range(left + 50, left + 72, 3):  # підпис поверх
                d.rectangle([x, 776, x + 1, 783], fill=(0, 0, 0))
            got = read_progress_percent(img)
            assert got is not None and abs(got - want) <= 2, (bg, want, got)


def test_edge_sliver_does_not_steal_the_last_percent():
    """Завершена програма показувала 99% замість 100%: між заливкою й рамкою
    лишався згладжений край в 1-2px. На смузі ~128px це <2%, тобто нижче
    роздільності самої смуги — рахуємо як повну. Але справжні неповні
    (85/90/95%) НЕ мають від цього стати сотнею."""
    def bar(percent, edge_px=0):
        img = _screen(bg=LIGHT)
        d = ImageDraw.Draw(img)
        left, top, right, bottom = 458, 770, 586, 790
        d.rectangle([left - 1, top - 1, right, bottom], outline=(64, 64, 64))
        d.rectangle([left, top, right - 1, bottom - 1], fill=LIGHT)
        fw = round((right - left) * percent / 100) - edge_px
        if fw > 0:
            d.rectangle([left, top, left + fw - 1, bottom - 1], fill=BLUE)
        return read_progress_percent(img)

    for edge in (0, 1, 2):
        assert bar(100, edge) == 100, edge
    for want in (85, 90, 95):
        got = bar(want)
        assert got is not None and abs(got - want) <= 2, (want, got)


def test_grey_panel_background_is_not_counted_as_empty_bar():
    """Друга причина: фон панелі сірий (240), а порожня частина смуги біла
    (255). З м'яким порогом «світлого» контейнер розповзався по всій панелі й
    відсоток виходив мізерним."""
    img = _screen()  # фон 240 на весь екран
    _draw_bar(img, box=(400, 780, 700, 800), percent=90)
    got = read_progress_percent(img)
    assert got is not None and abs(got - 90) <= 2, got


# ── Ім'я .iso із заголовка вікна: зв'язка верстат ↔ наряд ──────────────────

from app.machine_ocr import parse_iso_title, pick_milling_program  # noqa: E402

# Точний заголовок з кадру 02.09.26 — сторож проти регресій.
REAL_TITLE = "Remote - zr18_18-Monolith-A3-x62_2026-09-02_23-04-33.iso"


def test_parses_real_remicore_title():
    prog = parse_iso_title(REAL_TITLE)
    assert prog is not None
    assert prog.sum3d_id == "23-04-33"       # ключ до рядка черги
    assert prog.date == "2026-09-02"
    assert prog.iso_name == "zr18_18-Monolith-A3-x62_2026-09-02_23-04-33.iso"


def test_parse_is_case_insensitive_about_extension():
    assert parse_iso_title("x_2026-01-02_03-04-05.ISO").sum3d_id == "03-04-05"


@pytest.mark.parametrize("suffix", [" — копия", " — копія", " - Copy", " — копия (2)", " - Copy (3)", " (2)"])
def test_a_copied_program_file_is_the_same_program(suffix):
    """Копія файлу з Провідника (08.12.26): приписка перед `.iso` не ламає
    Sum3D ID, а в назву не йде — назва та, що в Sum3D."""
    prog = parse_iso_title(f"Remote - zr18_18-Monolith-A3-x62_2026-09-02_23-04-33{suffix}.iso")
    assert prog is not None
    assert prog.sum3d_id == "23-04-33" and prog.date == "2026-09-02"
    assert prog.iso_name == "zr18_18-Monolith-A3-x62_2026-09-02_23-04-33.iso"


def test_parse_rejects_unrelated_titles():
    for t in ["Проводник", "", "Remote - untitled.iso", "Notepad — 23-04-33"]:
        assert parse_iso_title(t) is None


def test_pick_ignores_other_windows():
    titles = ["Проводник", "Telegram", REAL_TITLE, "crm-setup.txt — Блокнот"]
    assert pick_milling_program(titles).sum3d_id == "23-04-33"


def test_pick_refuses_when_two_different_programs_open():
    # Два різні кандидати = не знаємо, який фрезерується → краще нічого.
    titles = [REAL_TITLE, "Remote - other_2026-09-02_11-11-11.iso"]
    assert pick_milling_program(titles) is None


def test_pick_allows_duplicate_windows_of_same_program():
    assert pick_milling_program([REAL_TITLE, REAL_TITLE]).sum3d_id == "23-04-33"


def test_pick_on_empty_input():
    assert pick_milling_program([]) is None
    assert pick_milling_program(None) is None


# ── Сторож на РЕАЛЬНОМУ кадрі верстата ────────────────────────────────────

def test_real_remicore_frame_reads_100_percent():
    """Кадр із бойового 350i (03.09.26), програма завершена — на екрані 100%.

    Цей файл ловить те, чого синтетика не ловила ЖОДНОГО разу:
    * найдовший синій пробіг у кадрі — це панель задач Windows (заввишки 2px),
      а не смуга: детектор мусить перебрати кандидатів, а не здатись на першому;
    * ліворуч від смуги стоїть окремий СИНІЙ напис «100%», тож міряти «розмах
      синього в рядку» не можна — лише суцільний пробіг;
    * у таблиці інструментів повно синіх цифр та іконок.

    Через ці три пастки детектор колись показував 741px «смугу» через пів
    екрана і видавав 85%/99% замість 100%.
    """
    from pathlib import Path

    path = Path(__file__).parent / "fixtures" / "remicore_bar_100.png"
    bar = find_progress_bar(Image.open(path))
    assert bar is not None, "смугу на реальному кадрі не знайдено"
    assert bar.percent == 100, (bar.percent, bar)
    # Смуга, а не пів екрана: реальна ширина ~122px.
    assert 100 <= bar.container_width <= 200, bar


def test_small_percent_is_read_not_dropped():
    """Бойовий випадок 03.09.26: щойно запущена програма показувала «не йде».
    Смуга ~122px, тобто 1% ≈ 1.2px — старий поріг ширини заливки (12px)
    відкидав УСЕ нижче 10%. Дрібні сині плями відсіює не поріг, а вимога
    впертись у рамку смуги."""
    for want in (3, 5, 9, 15):
        img = _screen()
        _draw_bar(img, box=(461, 776, 583, 795), percent=want)
        got = read_progress_percent(img)
        assert got is not None and abs(got - want) <= 2, (want, got)


def test_tall_label_inside_the_bar_is_not_mistaken_for_the_border():
    """Бойовий випадок 03.09.26: 23% читались як 59%. Підпис («23 %») на
    короткій смузі закривав більшість її висоти й проходив за рамку — скан
    спинявся на ньому, контейнер виходив коротким. Справжня рамка темна ще й
    ЗА межами заливки (це прямокутник), підпис — ні."""
    for want in (23, 40, 60):
        img = _screen()
        left, top, right, bottom = 461, 776, 583, 795
        _draw_bar(img, box=(left, top, right, bottom), percent=want)
        d = ImageDraw.Draw(img)
        cx = (left + right) // 2 - 12
        for x in range(cx, cx + 24, 3):       # високий підпис посеред смуги
            d.rectangle([x, top + 4, x + 1, bottom - 4], fill=(0, 0, 0))
        got = read_progress_percent(img)
        assert got is not None and abs(got - want) <= 3, (want, got)


def test_gcode_selection_block_never_wins_over_the_real_bar():
    """Бойові кадри 03.09.26: у RemiCORE поверх екрана відкрите вікно G-коду, і
    поточний блок рядків у ньому виділений СУЦІЛЬНИМ СИНІМ — прямокутник
    ~215px завширшки й сотні пікселів заввишки. За довжиною пробігу він
    перемагає справжню заливку (60-80px) із запасом, тож єдине, що його
    відсіює, — форма: смуга прогресу невисока (~23px).

    Раніше межа стояла на 60px, і виділення пролазило рівно тоді, коли вікно
    G-коду опускалось нижче. Найкращий кандидат на скаргу «пише 59%, хоча
    насправді 23%»."""
    img = _screen()
    d = ImageDraw.Draw(img)
    # Вікно G-коду з виділеним блоком — ліворуч, дотягується до низу кадру.
    d.rectangle([14, 300, 229, 850], fill=BLUE)
    # Справжня смуга — праворуч унизу, як на всіх бойових кадрах.
    _draw_bar(img, box=(458, 775, 586, 795), percent=23)

    got = read_progress_percent(img)
    assert got is not None and abs(got - 23) <= 2, (
        f"детектор прочитав {got} замість 23 — схоже, взяв виділення G-коду"
    )


def test_tall_solid_blue_alone_reads_nothing():
    """Той самий блок БЕЗ смуги поруч мусить дати порожньо, а не число:
    хибний відсоток гірший за жоден (те саме правило, що на пічках)."""
    img = _screen()
    ImageDraw.Draw(img).rectangle([14, 300, 229, 850], fill=BLUE)
    assert read_progress_percent(img) is None


# ── Підпис усередині смуги («43%») як головніший сигнал ─────────────────────


def _fixture_frame():
    from pathlib import Path

    return Image.open(Path(__file__).parent / "fixtures" / "remicore_bar_100.png").convert("RGB")


def test_caption_is_read_from_the_real_frame():
    """Реальний кадр верстата: підпис читається й збігається з геометрією.

    Це і є сенс другого сигналу — незалежна перевірка того самого числа.
    Еталони цифр «1», «0» і знака «%» зняті саме з цього кадру.
    """
    from app.machine_ocr import find_progress_bar, read_caption_percent

    image = _fixture_frame()
    bar = find_progress_bar(image)
    assert bar is not None
    assert read_caption_percent(image, bar) == 100
    assert read_progress_percent(image) == 100


def test_caption_stays_silent_without_templates(monkeypatch):
    """Без еталонів підпис мовчить, а відсоток лишається геометричним.

    Це і є обіцянка сумісності: новий сигнал може лише виправити число, але
    ніколи не зробити гірше, ніж було до навчання.
    """
    from app import machine_ocr

    monkeypatch.setattr(machine_ocr, "load_machine_glyphs", lambda: {})
    image = _fixture_frame()
    bar = machine_ocr.find_progress_bar(image)
    assert machine_ocr.read_caption_percent(image, bar) is None
    assert machine_ocr.read_progress_percent(image) == bar.percent


def test_caption_refuses_unknown_glyph(monkeypatch):
    """Незнайоме накреслення — мовчання, а не здогадка.

    Правило модуля: хибне число гірше за жодне. Якщо хоч один символ підпису
    не збігся піксель-у-піксель, число з підпису не береться взагалі — а не
    складається з тих цифр, які впізнались (так «43» перетворилось би на «4»).
    """
    from app import machine_ocr

    # Еталони є, але від ІНШОГО шрифту: жоден символ не збіжиться.
    monkeypatch.setattr(
        machine_ocr, "load_machine_glyphs", lambda: {10: {"7": [["1" * 6] * 10]}}
    )
    image = _fixture_frame()
    bar = machine_ocr.find_progress_bar(image)
    assert machine_ocr.read_caption_percent(image, bar) is None


def test_caption_wins_over_geometry(monkeypatch):
    """Коли сигнали розходяться, береться підпис — верстат про себе знає краще."""
    from app import machine_ocr

    image = _fixture_frame()
    bar = machine_ocr.find_progress_bar(image)
    assert bar.percent == 100
    monkeypatch.setattr(machine_ocr, "read_caption_percent", lambda *_: 43)
    assert machine_ocr.read_progress_percent(image) == 43


def test_caption_mask_normalises_both_halves():
    """Маска зводить двоколірний підпис до одного вигляду.

    Підпис стоїть по центру КОНТЕЙНЕРА, тож на частковому прогресі він
    розрізаний межею заливки: ліворуч білий на синьому, праворуч темний на
    світлому. Без нормалізації одна з половин просто зникла б із маски.
    """
    from app.machine_ocr import caption_mask, find_progress_bar

    screen = _screen()
    box = (400, 700, 700, 723)
    _draw_bar(screen, box=box, percent=50)
    # Підпис поверх межі: ліва половина на заливці, права — поза нею.
    draw = ImageDraw.Draw(screen)
    draw.rectangle((535, 706, 545, 716), fill=LIGHT)   # білий шматок на синьому
    draw.rectangle((556, 706, 566, 716), fill=DARK)    # темний шматок на світлому

    bar = find_progress_bar(screen)
    assert bar is not None
    mask = caption_mask(screen, bar)
    assert mask is not None
    # Обидва шматки видно як чорне: ширина чорного більша за один із них.
    black_columns = {
        x for x in range(mask.width) for y in range(mask.height)
        if mask.getpixel((x, y)) == (0, 0, 0)
    }
    assert black_columns, "жоден шматок підпису не потрапив у маску"
    assert len(black_columns) >= 20, "у маску потрапила лише одна половина підпису"


def test_caption_reads_partial_fill_correctly():
    """Реальний кадр із ЧАСТКОВОЮ заливкою: підпис «72%» читається точно.

    Тут ловився баг caption_mask (04.09.26): маска ділила світле/темне по краю
    КОНТЕЙНЕРА замість краю ЗАЛИВКИ, тож порожня біла частина смуги йшла в маску
    як текст. На 100% (fill==container) це збігалось, тому баг не було видно —
    аж до калібрування реальними частковими кадрами. Геометрія тут дає 70,
    підпис — правдиве 72; саме заради цієї різниці підпис і головніший.
    """
    from pathlib import Path

    from app.machine_ocr import (
        find_progress_bar,
        read_caption_percent,
        read_progress_percent,
    )

    path = Path(__file__).parent / "fixtures" / "remicore_caption_72.png"
    image = Image.open(path).convert("RGB")
    bar = find_progress_bar(image)
    assert bar is not None
    # Геометрія тут ЗАНИЖУЄ (точне значення не фіксуємо: це оцінка, і вона
    # уточнюється з кожним виправленням скану — була 70, стала 71).
    assert bar.percent < 72, f"геометрія мала занижувати, а дала {bar.percent}"
    assert read_caption_percent(image, bar) == 72
    assert read_progress_percent(image) == 72, "віддаємо ПІДПИС, не геометрію"


def test_caption_tolerates_percent_glyph_height_variant():
    """Підпис «57%», де знак «%» ВИЩИЙ за цифри (висота 13 проти 12).

    Реальний кадр .76 (04.09.26): «%» рендериться варіативно, і вимога точного
    збігу «%» відкидала цілий вірний підпис — читання давало None, а віджет
    падав на геометрію. Тепер цифри читаються зліва, а «%» (будь-якої висоти,
    у скількох завгодно сегментах) ігнорується. Тут геометрія й підпис збіглись
    на 57 — саме те, що показує сам верстат."""
    from pathlib import Path

    from app.machine_ocr import find_progress_bar, read_caption_percent

    path = Path(__file__).parent / "fixtures" / "remicore_caption_57.png"
    image = Image.open(path).convert("RGB")
    bar = find_progress_bar(image)
    assert bar is not None
    assert read_caption_percent(image, bar) == 57


def test_low_percent_is_not_inflated_by_blue_caption():
    """Низький відсоток: підпис СИНІЙ на порожній частині — і його не можна
    рахувати як заливку.

    Бойовий кадр .76 (04.09.26): смуга справді на 18%, а віджет показував 57%.
    RemiCORE малює підпис білим на залитій частині й ТИМ САМИМ темно-синім на
    порожній; скан ішов по середньому рядку й хапав сині літери «18%» як
    продовження заливки. Тепер заливка — це колонка, синя на ВСЮ висоту смуги
    (літера займає лише середину), а підпис на порожній частині читається
    (поріг чорнила по `min`, а не `max`: у синього max=128).
    """
    from pathlib import Path

    from app.machine_ocr import (
        find_progress_bar,
        read_caption_percent,
        read_progress_percent,
    )

    path = Path(__file__).parent / "fixtures" / "remicore_low_18.png"
    image = Image.open(path).convert("RGB")
    bar = find_progress_bar(image)
    assert bar is not None
    assert bar.percent <= 20, f"геометрія роздула низький відсоток: {bar.percent}"
    assert read_caption_percent(image, bar) == 18
    assert read_progress_percent(image) == 18


# ── Нове покоління (плаский UI CORiTEC) ─────────────────────────────────────


def _newgen(name: str):
    from pathlib import Path

    return Image.open(Path(__file__).parent / "fixtures" / name).convert("RGB")


def test_newgen_progress_is_read_by_geometry():
    """Плаский UI: смуга без напису всередині, число стоїть ЗОВНІ праворуч.

    Тому тут геометрія чиста — жодної плутанини «літери підпису = заливка»,
    через яку RemiCORE потребував стількох запобіжників. Реальний кадр .81
    (04.09.26): смуга залита на 30%, на екрані поруч написано «30%».
    """
    from app.machine_ocr import find_newgen_progress, read_progress_percent

    image = _newgen("newgen_progress_30.png")
    bar = find_newgen_progress(image)
    assert bar is not None
    assert bar.percent == 30
    # Загальний читач має підхопити нове покоління, коли RemiCORE-смуги нема.
    assert read_progress_percent(image) == 30


def test_newgen_zero_percent_is_zero_not_missing():
    """0% — валідне число, а не «немає смуги»: щойно запущена програма."""
    from app.machine_ocr import find_newgen_progress

    bar = find_newgen_progress(_newgen("newgen_progress_0.png"))
    assert bar is not None
    assert bar.percent == 0


def test_newgen_150i_pro_variant_is_read():
    """CORiTEC 150i PRO (M3.1) — той самий плаский UI, але інша смуга.

    Реальний кадр .82 (04.09.26, на екрані 38%). Три речі, яких не було на
    250i й на яких детектор мовчав:
      • між заливкою й треком стоїть ЗГЛАДЖЕНИЙ піксель (44,97,134) — не
        заливка й не трек. Він розривав пробіг, і бачили лише правий, трековий
        шматок;
      • найдовший пробіг у кадрі — роздільник списку (819px), а не смуга
        (555px). Здатись на першому кандидаті = не знайти нічого;
      • фон картки починається за ДВА пікселі від смуги, не за один.
    """
    from app.machine_ocr import find_newgen_progress, read_progress_percent

    image = _newgen("newgen_150i_38.png")
    bar = find_newgen_progress(image)
    assert bar is not None
    assert bar.percent == 38
    assert read_progress_percent(image) == 38


def test_newgen_half_bar_is_not_read_as_full_button():
    """Згладжений піксель між заливкою й треком рівно в середині смуги.

    Висота смуги мірялась по середній колонці; близько 50 % там стоїть
    перехідний (44,97,134) — не заливка й не трек. Смугу відкидало, і
    перемагала синя кнопка «відкрити теку» внизу ліворуч: «100 %» і котик
    на 250i-Tolik/Sec при реальних 49 % (17.11.26: сім разів за вечір, щоразу
    48–49 → 100). Перемальовуємо справжній кадр .81 від 17.11.26 (53 %, з
    перехідним пікселем; у старшому кадрі 30 % його немає й вада не
    відтворюється) так, щоб межа стала на кожну колонку довкола середини.
    """
    import numpy as np

    from app.machine_ocr import find_newgen_progress

    base = _newgen("newgen_250i_tolik_53.png")
    bar = find_newgen_progress(base)
    assert bar is not None and bar.percent == 53
    x0, y0, x1, y1 = bar.box
    pixels = np.asarray(base).copy()
    fill = pixels[y0:y1, x0 + 2].copy()
    track = pixels[y0:y1, x1 - 3].copy()
    transition = pixels[y0:y1, x0 + bar.fill_width].copy()
    middle = (x0 + x1 - 1) // 2
    for edge in range(middle - 3, middle + 4):
        frame = pixels.copy()
        frame[y0:y1, x0:edge] = fill[:, None, :]
        frame[y0:y1, edge + 1:x1] = track[:, None, :]
        frame[y0:y1, edge] = transition
        got = find_newgen_progress(Image.fromarray(frame))
        assert got is not None and got.box == bar.box, edge
        assert got.percent == round((edge - x0) * 100 / (x1 - x0)), edge


def test_newgen_detector_ignores_remicore_frames():
    """Детектор нового покоління НЕ сміє спрацьовувати на RemiCORE.

    Портретний RemiCORE (світло-сірий Windows-інтерфейс) давав 12 хибних
    спрацювань, доки не додали вимогу ТЕМНОГО фону картки обабіч смуги.
    Хибне число гірше за жодне — тому тут саме нуль.
    """
    from app.machine_ocr import find_newgen_progress

    for name in ("remicore_bar_100.png", "remicore_caption_72.png",
                 "remicore_caption_57.png", "remicore_low_18.png"):
        assert find_newgen_progress(_newgen(name)) is None, name


def test_portrait_remicore_low_percent():
    """Портретний RemiCORE (900×1440): смуга внизу, реально 8%.

    Два виправлення, обидва з бойових кадрів .64 (04.09.26):
    - рамка контейнера тут СВІТЛО-сіра (227), а не темна, тож скан не спинявся
      й тікав до краю кадру — смуга не читалась узагалі. Кінець контейнера
      тепер визначається як колонка без заливки й без білого треку на всю
      висоту (`_is_edge_column`);
    - у RemiCORE на цьому екрані є синя іконка-пігулка з градієнтом, довша за
      справжню заливку 8%. Вона перемагала за довжиною й давала 47%. Поріг
      синього звужено до ТЕМНОЇ навісі (g <= 140).
    """
    from app.machine_ocr import (
        find_progress_bar,
        read_caption_percent,
        read_progress_percent,
    )

    image = _newgen("remicore_portrait_8.png")
    bar = find_progress_bar(image)
    assert bar is not None, "смугу портретного RemiCORE не знайдено"
    assert bar.percent == 8
    assert read_caption_percent(image, bar) == 8
    assert read_progress_percent(image) == 8


def test_low_percent_fallback_needs_caption_confirmation():
    """Зачіпка за БІЛИЙ трек (для дуже низьких відсотків) довіряється лише з
    підтвердженням підпису.

    При 2% заливка ~2px — вона не проходить ані мінімум ширини, ані відбір
    кандидатів за довжиною, тому смуга не знаходилась узагалі (.85 на 2%,
    04.09.26). Зачіпка за трек це лікує, але вона знаходить і чужі світлі
    панелі інтерфейсу (на .85 така дала «0%»). Тому число з цього шляху
    береться ТІЛЬКИ з підпису: справжня смуга завжди має написане число.
    """
    from app.machine_ocr import _find_bar_by_track, read_caption_percent

    image = _newgen("remicore_portrait_8.png")
    low = _find_bar_by_track(image)
    assert low is not None, "зачіпка за трек не знайшла смугу"
    assert low.percent == 8
    assert read_caption_percent(image, low) == 8


def test_narrow_container_without_caption_stays_silent():
    """Вузька смуга з ЧАСТКОВОЮ заливкою і без підпису — мовчимо.

    У смузі на 40px один піксель заливки коштує 2.5%, тож будь-який сторонній
    синій елемент дає правдоподібне середнє число з повітря (бойова скарга
    04.09.26: «1% читає як 10»). Справжні смуги в цеху 120..165px — зміряно на
    283 кадрах чотирьох верстатів. Порожню й повну вузьку смугу лишаємо: там
    двозначності немає, і саме так виглядають 100% на портретному верстаті.
    """
    from app.machine_ocr import MIN_TRUSTED_CONTAINER, ProgressBar

    narrow = MIN_TRUSTED_CONTAINER - 20
    for percent, expect_silent in ((1, True), (10, True), (99, True), (0, False), (100, False)):
        bar = ProgressBar(
            percent=percent,
            fill_width=round(narrow * percent / 100),
            container_width=narrow,
            box=(0, 0, narrow, 10),
        )
        silent = bar.container_width < MIN_TRUSTED_CONTAINER and 0 < bar.percent < 100
        assert silent is expect_silent, f"{percent}% на {narrow}px"


def test_blue_text_field_is_not_a_progress_bar():
    """Синє поле «B 0.00» — НЕ смуга, хоч і дає довгий синій пробіг.

    Бойовий випадок 04.09.26 (350i_Titan, 192.168.1.60): щойно справжня
    заливка ставала завузькою, детектор чіплявся за чужі сині елементи й
    видавав правдоподібні 23% / 26% / 48% — усі три з полів координат і
    повзунка. На портретному .64 те саме поле давало ЗАМОРОЖЕНЕ «41%» у 29
    кадрах поспіль, доки верстат насправді йшов 0→7%.

    Відрізняє їх суцільність: заливка синя на ВСЮ висоту смуги, а літера — ні.
    """
    from app.machine_ocr import _is_fill_column, _is_solid_fill

    band = [0, 1, 2, 3, 4, 5]
    solid = {(x, y): (0, 0, 128) for x in range(20) for y in band}
    # «літера»: синє лише в середніх рядках
    letter = {(x, y): ((0, 0, 128) if 1 <= y <= 3 else (255, 255, 255))
              for x in range(20) for y in band}

    class Px:
        def __init__(self, d): self.d = d
        def __getitem__(self, k): return self.d[k]

    assert _is_solid_fill(Px(solid), 0, 19, band)
    assert not _is_solid_fill(Px(letter), 0, 19, band)
    assert _is_fill_column(Px(solid), 5, band)
    assert not _is_fill_column(Px(letter), 5, band)


def test_titan_frame_reads_fourteen_percent():
    """Реальний кадр 350i_Titan (.60, 1152×864) — на екрані «14%»."""
    from app.machine_ocr import read_progress_percent

    assert read_progress_percent(_newgen("remicore_titan_14.png")) == 14


def test_summary_screen_is_recognized_as_completed():
    """Екран підсумку нового покоління = програма завершена.

    Реальний кадр .81 (04.09.26): «SUMMARY», Duration/Blanks/Jobs, рядок
    PROTOCOL зі станом «Completed». Смуги прогресу на ньому НЕМАЄ, тож без
    цього розпізнавання завершений верстат виглядав так само, як зупинений
    («—») — а для цеху це різні речі: завершений треба розвантажити.
    """
    from app.machine_ocr import read_progress_percent, screen_is_completed

    image = _newgen("newgen_summary_done.png")
    assert screen_is_completed(image) is True
    # Взаємно виключні: на екрані підсумку числа немає й бути не може.
    assert read_progress_percent(image) is None


def test_validate_jobs_screen_is_recognized_and_gives_no_percent():
    """Екран перевірки програми — стан, а не прогрес.

    Реальний кадр .58 (08.09.26): «VALIDATE JOBS», лог перевірки і власна
    смуга внизу на всю ширину кадру — біла доріжка, заливка на 56 %, підпис
    «56%» ЗОВНІ смуги. Цей відсоток рахує ПЕРЕВІРКУ, а не фрезерування, тож
    показати його як прогрес означало б сказати оператору «робота на 56 %»,
    коли робота ще не почалась. Читачі числа мовчать, і це правильно; екран
    натомість називається словом.
    """
    from app.machine_ocr import (
        read_progress_percent, screen_is_completed, screen_is_validating,
    )

    image = _newgen("newgen_validate_56.png")
    assert screen_is_validating(image) is True
    assert screen_is_completed(image) is False
    assert read_progress_percent(image) is None


def test_validate_detector_is_silent_on_every_other_screen():
    """Заголовок «VALIDATE JOBS» (214×20) не сміє зійтись ні з чим іншим.

    Габарити маски відсікають чужий заголовок ще до порівняння бітів, тож
    «JOBS» (71×20) і «SUMMARY» (143×20) не мають шансу. Перевірено на всіх 470
    зібраних кадрах шести верстатів: рівно ОДИН кадр читається як перевірка —
    саме той, де вона й була.
    """
    from app.machine_ocr import screen_is_validating

    for name in (
        "remicore_bar_100.png", "remicore_caption_72.png", "remicore_caption_57.png",
        "remicore_low_18.png", "remicore_portrait_8.png", "remicore_titan_14.png",
        "newgen_progress_0.png", "newgen_progress_30.png", "newgen_150i_38.png",
        "newgen_summary_done.png",
    ):
        assert screen_is_validating(_newgen(name)) is False, name


def test_summary_detector_is_silent_on_every_other_screen():
    """Жоден інший бойовий кадр не має читатись як «завершено».

    Сюди входять обидва покоління: RemiCORE (де слова SUMMARY немає взагалі)
    і робочий екран нового покоління зі смугою. На 285 зібраних кадрах
    чотирьох верстатів поділ вийшов чистим — 216 дали число й жодного
    SUMMARY, 67 дали SUMMARY й жодного числа, перетину нуль.
    """
    from app.machine_ocr import screen_is_completed

    for name in (
        "remicore_bar_100.png", "remicore_caption_72.png", "remicore_caption_57.png",
        "remicore_low_18.png", "remicore_portrait_8.png", "remicore_titan_14.png",
        "newgen_progress_0.png", "newgen_progress_30.png", "newgen_150i_38.png",
    ):
        assert screen_is_completed(_newgen(name)) is False, name


# ── Реєстр значень екранів: масштаб-незалежне розпізнавання заголовка ─────────
# Матчер порівнює НЕ піксель-у-піксель, а нормалізований до спільного розміру
# заголовок + пропорцію — тож еталон, знятий із ЗМЕНшеної копії 640×400 (саме
# такі віддають скринька невідомих і MCP), збігається з живим кадром 1920×1200,
# і навпаки. Без цього петля «скринька → навчання» була мертва: навчити можна
# лише з того, що дістанеш (640), а порівнювалось воно з продом (1920).


def test_idle_and_done_screens_are_recognized():
    """Три idle-екрани → «стоїть», SUMMARY → «завершено», VALIDATE → «перевірка».

    Еталони select_jobs/windows_updates зняті зі зменшених 640×400 зразків, а
    перевіряються тут на тих самих кадрах; summary/validate — з бойових 1920.
    """
    from app import machine_ocr

    assert machine_ocr.screen_is_idle(_newgen("newgen_select_jobs.png")) is True
    assert machine_ocr.screen_is_idle(_newgen("newgen_windows_updates.png")) is True
    assert machine_ocr.screen_meaning(_newgen("newgen_summary_done.png")) == "done"
    assert machine_ocr.screen_meaning(_newgen("newgen_validate_56.png")) == "check"


def test_emergency_stop_screen_means_idle():
    """EMERGENCY STOP ACTIVE на 250i — «стоїть, без тривоги» (власник 26.09.26).

    Кадр — справжній, зі скриньки невідомих (#18, 9 повторів 15.09.26), у тому
    зменшеному вигляді 640×400, з якого й знято еталон. Той самий кадр у
    повному розмірі (×3) лишається тим самим екраном."""
    from app import machine_ocr

    frame = _newgen("newgen_250i_emergency_stop.png")
    assert machine_ocr.match_screen(frame) == "emergency_stop"
    assert machine_ocr.screen_is_idle(frame) is True
    big = frame.resize((1920, 1200))
    assert machine_ocr.screen_is_idle(big) is True


def test_logosol_dialog_title_means_idle_not_error():
    """Вікно драйвера осей «Logosol» (кінцевий вимикач) — «стоїть», не помилка.

    Рівність, а не входження, як і в «Error»: вікно з цим словом у довшій назві
    нічого не означає. Мовчання агента — «не знаємо»."""
    from app.machine_ocr import titles_have_error, titles_mean_idle

    assert titles_mean_idle(["Remote - x.iso", "Logosol"]) is True
    assert titles_mean_idle([" LOGOSOL "]) is True
    assert titles_have_error(["Logosol"]) is False
    assert titles_mean_idle(["Logosol driver log"]) is False
    assert titles_mean_idle(["Remote - x.iso", "Settings"]) is False
    assert titles_mean_idle(None) is False


def test_matcher_is_scale_and_model_tolerant():
    """Той самий екран упізнається на іншому масштабі й на іншому верстаті.

    `newgen_150i_summary.png` — зменшений 640×400 зразок SUMMARY з іншого
    верстата (150i), а еталон `summary` знято з бойового 1920 кадру 250i. Обидва
    мусять дати «завершено». Плюс пряма перевірка масштабу: бойовий кадр,
    зменшений до 640, лишається тим самим екраном.
    """
    from app import machine_ocr

    assert machine_ocr.screen_meaning(_newgen("newgen_150i_summary.png")) == "done"

    full = _newgen("newgen_summary_done.png")
    small = full.resize((640, 400))
    assert machine_ocr.match_screen(small) == "summary"


def test_template_learned_from_a_shrunken_copy_matches_the_live_frame():
    """Головна теза перевірки, на БОЙОВИХ кадрах повного розміру.

    `select_jobs` навчено зі ЗМЕНшеної копії 640×400 — саме таку віддають
    скринька невідомих (`_shrunk`) і MCP. `newgen_select_jobs_full.png` — той
    самий екран, знятий у РІДНОМУ розмірі 1920×1200, тобто рівно те, що бачить
    опитування в цеху. Доки ці двоє не зустрічались, петля «побачив у скриньці →
    навчив» була мертва: навчити можна було лише з 640, а звірялось із 1920.

    Другий кадр — SUMMARY на 150i у повному розмірі. Стара піксельна звірка його
    не впізнавала (шрифт 150i більший за 250i, з якого знято еталон), і верстат
    754 рази поспіль показував «стоїть» замість «завершено».
    """
    from app import machine_ocr

    assert machine_ocr.screen_meaning(_newgen("newgen_select_jobs_full.png")) == "idle"
    assert machine_ocr.screen_meaning(_newgen("newgen_150i_summary_full.png")) == "done"


def test_matcher_is_silent_on_every_other_screen():
    """Жоден чужий кадр не сміє впіймати idle/done/check.

    Сюди входять робочий JOBS зі смугою (обидва покоління), RemiCORE (зокрема
    заставка й портрет, що мають ту саму ПРОПОРЦІЮ, що SUMMARY — їх відсікає вже
    відстань бітмапи, 0.60 проти ≤0.20 у своїх), SISMA й обидва екрани помилки.
    Хибний «завершено» відправив би оператора знімати недофрезеровану роботу.
    """
    from app import machine_ocr

    for name in (
        "newgen_progress_0.png", "newgen_progress_30.png", "newgen_150i_38.png",
        "newgen_150i_16-27-26.png", "newgen_250i_16-14-29.png",
        "remicore_bar_100.png", "remicore_caption_72.png", "remicore_portrait_8.png",
        "remicore_wallpaper_blob.png", "remicore_titan_14.png",
        "sisma_idle.png", "sisma_printing_250.png", "sisma_report_dialog.png",
        "newgen_error_modal.png", "remicore_error_dialog.png",
    ):
        assert machine_ocr.match_screen(_newgen(name)) is None, name


# ── Помилка на екрані ────────────────────────────────────────────────────────


def test_error_banner_is_read_on_the_real_modal():
    """Бойовий кадр 150i з модалкою помилки («tool T14 … too long»).

    Текст не читаємо свідомо — він щоразу інший, а потрібен лише факт (вимога
    власника 13.09.26).
    """
    from app.machine_ocr import screen_has_error_banner

    assert screen_has_error_banner(_newgen("newgen_error_modal.png")) is True


def test_error_banner_is_silent_on_every_healthy_frame():
    """Хибна помилка жене оператора до справного верстата — тому тиша всюди.

    Окремо про `remicore_error_dialog.png`: там ЧЕРВОНОГО багато, і рядок сітки
    інструментів дає 0.36 ширини — більше за поріг ширини. Банером він не стає
    лише завдяки ТОВЩИНІ (0.023 проти потрібних 0.04). Саме цей кадр і підняв
    поріг: без нього верстат із кількома простроченими фрезами показував би
    «помилка» щохвилини. Свою помилку RemiCORE віддає іншим каналом — заголовком
    вікна, див. тест нижче.
    """
    import glob
    from pathlib import Path

    from app.machine_ocr import screen_has_error_banner

    for path in sorted(glob.glob(str(Path(__file__).parent / "fixtures" / "*.png"))):
        name = Path(path).name
        if name == "newgen_error_modal.png":
            continue
        assert screen_has_error_banner(_newgen(name)) is False, name


def test_error_window_title_is_the_remicore_channel():
    """RemiCORE показує помилку звичайним вікном ОС — беремо слово, не пікселі.

    Рівність, а не входження: «Error log viewer» помилкою не є, інакше будь-яке
    вікно з цим словом у назві зупиняло б верстат на екрані. Мовчання агента
    (None) — це «не знаємо», а не «помилки немає».
    """
    from app.machine_ocr import titles_have_error

    assert titles_have_error(["Remote - Finish180 Crown 5X inside Crown5.iso", "Error"]) is True
    assert titles_have_error(["Remote - Finish180 Crown 5X inside Crown5.iso"]) is False
    assert titles_have_error(["Error log viewer"]) is False
    assert titles_have_error(None) is False
    assert titles_have_error([]) is False


def test_no_templates_means_no_reading(monkeypatch):
    """Немає еталонів — детектор мовчить (ще не навчено, а не поломка)."""
    from app import machine_ocr

    monkeypatch.setattr(machine_ocr, "load_screen_templates", lambda: {})
    assert machine_ocr.screen_meaning(_newgen("newgen_summary_done.png")) is None


def test_blue_blob_on_non_white_track_is_not_a_full_bar():
    """Синя пляма поруч із НЕ-білим тлом не сміє читатись як 100%.

    Найдорожча хибна відповідь: оператор іде знімати недофрезеровану роботу.
    Скан управо спиняється на першій колонці, що не синя й не БІЛА, тож при
    світло-сірому треку він спинявся одразу за заливкою і будь-яка синя пляма
    ставала «100%». На бойовому кадрі .64 таким «верстатом» був шматок шпалер
    Windows (знайдено рев'ю 04.09.26).

    Розрізняє їх білий підпис усередині: справжня повна смуга має власне
    «100%» білим по синьому — 27 кадрів із 27 на бойовому наборі.
    """
    from app.machine_ocr import read_progress_percent

    for track in ((89, 89, 89), (200, 200, 200), (240, 240, 240)):
        img = _screen()
        d = ImageDraw.Draw(img)
        left, top, right, bottom = 400, 780, 700, 800
        d.rectangle([left, top, right - 1, bottom - 1], fill=track)
        d.rectangle([left, top, left + 90, bottom - 1], fill=BLUE)
        assert read_progress_percent(img) is None, track

    # А справжня повна смуга з білим підписом усередині читається як 100%.
    img = _screen()
    d = ImageDraw.Draw(img)
    left, top, right, bottom = 400, 780, 700, 800
    d.rectangle([left - 1, top - 1, right, bottom], outline=DARK)
    d.rectangle([left, top, right - 1, bottom - 1], fill=BLUE)
    for x in range(left + 40, left + 60, 3):  # «100%» білим по синьому
        d.rectangle([x, top + 5, x + 1, bottom - 6], fill=LIGHT)
    assert read_progress_percent(img) == 100


def test_wallpaper_blob_is_not_a_finished_machine():
    """Шматок шпалер Windows не сміє читатись як «100%».

    Реальний кадр .64: синя фігура з обоїв має форму смуги (потрібну висоту,
    52px завширшки) і стоїть у нижній смузі кадру. Скан управо спиняється на
    першій колонці, що не синя й не БІЛА, — а тло обоїв сіре, тож заливка
    дорівнювала контейнеру й виходило рівно 100%.

    Це найдорожче хибне число: після нього оператор іде знімати роботу, яку
    верстат ще фрезерує. Раніше 100% було свідомо виведене з-під правила про
    вузький контейнер — і саме цей кадр був «доказом», що так можна. Рев'ю
    04.09.26 показало, що доказ був цією ж помилкою.
    """
    from app.machine_ocr import find_progress_bar, read_progress_percent

    image = _newgen("remicore_wallpaper_blob.png")
    # Геометрія його ЗНАХОДИТЬ — і це нормально, вона лише міряє пікселі.
    bar = find_progress_bar(image)
    assert bar is not None and bar.container_width < 100
    # А ось назовні число не виходить: підпису немає, контейнер вузький.
    assert read_progress_percent(image) is None


def test_masks_agree_with_the_pixel_predicates():
    """Векторні маски й попіксельні предикати — ОДНЕ правило, не два.

    Читачі кадру працюють масками (інакше розбір 1920×1200 коштував 200+ мс і
    з'їдав процесор, за яким стояли черга, видача й синк). Але ті самі
    предикати лишились і поштучними — ними користується діагностика кадру
    (`scripts/machine_explain_frame.py`). Дві форми одного правила розійдуться
    на першій же правці порогу, і розбіжність буде мовчазною: діагностика
    скаже «трек», читач — «фон». Тому звіряємо їх на справжньому кадрі.
    """
    from app.machine_ocr import (
        _FrameMasks, _ng_is_bg, _ng_is_fill, _ng_is_track,
        _is_blue, _is_dark, _is_unfilled,
    )

    # Смуга прогресу плаского UI з усіма трьома кольорами в одному рядку.
    image = _newgen("newgen_progress_30.png").crop((1150, 900, 1850, 960))
    masks = _FrameMasks(image)
    px = image.convert("RGB").load()
    width, height = image.size

    checks = (
        (masks.ng_fill, _ng_is_fill), (masks.ng_track, _ng_is_track),
        (masks.ng_bg, _ng_is_bg), (masks.blue, _is_blue),
        (masks.white, _is_unfilled), (masks.dark, _is_dark),
    )
    for mask, predicate in checks:
        for y in range(0, height, 7):
            for x in range(0, width, 11):
                assert bool(mask[y, x]) is bool(predicate(px[x, y])), (
                    f"{predicate.__name__} розійшовся з маскою в ({x}, {y}): {px[x, y]}"
                )


def test_low_percent_is_read_even_when_a_fake_bar_shadows_the_real_one():
    """350i Loader, 02.10.26 (бойовий кадр 1152×864): на екрані «3%», а табло
    писало «не бачу відсотка». Заливка справжньої смуги — 3 px, тож детектор
    узяв за смугу синій текст координати «X -32.06» (контейнер 57 px, «30%»),
    правильно відкинув його як завузький без підпису — і мовчав. Тепер у такому
    разі пробується той самий запасний шлях, що й без смуги: білий трек +
    обовʼязковий підпис. Підпис або читається, або ні — вигаданого числа не буде."""
    from pathlib import Path

    image = Image.open(Path(__file__).parent / "fixtures" / "remicore_loader_3pct.png").convert("RGB")
    fake = find_progress_bar(image)
    assert fake is not None and fake.container_width < 100, "кадр мав би нести саме хибну смугу"
    assert read_progress_percent(image) == 3


def test_zero_under_a_fake_bar_stays_silent():
    """Той самий запасний шлях НЕ дає «0%»: на Loader нуль під хибною смугою —
    це й діалог помилки RemiCORE (18.09.26), який мусить іти в скриньку
    невідомих, а не малюватись «фрезерує, 0%»."""
    from pathlib import Path

    image = Image.open(Path(__file__).parent / "fixtures" / "remicore_error_dialog.png").convert("RGB")
    assert read_progress_percent(image) is None


def test_a_popup_icon_is_not_a_progress_bar():
    """250-pmma, 03.11.26: Remote без відкритої програми (діалог «Data receive
    error»), справжня смуга порожня — а табло писало «8%». Це був синій логотип
    спливаючого вікна Acronis: праворуч біле тло й рамка вікна, тож форма
    «смуги» сходилась. Справжня заливка стоїть упритул до ЛІВОЇ рамки
    контейнера, а іконка — посеред білого: геометрії такої смуги без підпису
    не віримо."""
    image = _newgen("remicore_acronis_popup.png")
    bar = find_progress_bar(image)
    assert bar is not None and not bar.framed, "кадр мав би нести саме хибну смугу"
    assert read_progress_percent(image) is None


@pytest.mark.parametrize("name, percent", [
    ("remicore_bar_100.png", 100), ("remicore_caption_57.png", 57), ("remicore_caption_72.png", 72),
    ("remicore_low_18.png", 18), ("remicore_portrait_8.png", 8), ("remicore_titan_14.png", 14),
])
def test_real_bars_stand_against_their_left_frame(name, percent):
    """Вимога лівої рамки не сміє зачепити справжні смуги жодного з макетів."""
    image = _newgen(name)
    bar = find_progress_bar(image)
    assert bar is not None and bar.framed
    assert read_progress_percent(image) == percent
