import pytest

from app.mail_parser import (
    fuzzy_match_material_color,
    guess_client_from_forward,
    guess_fields_from_text,
    guess_material_color_family,
    guess_service_type,
)


def test_extracts_material_color():
    result = guess_fields_from_text("Добрий день, колір: моно А3.5, дякую")
    assert result["material_color_guess"] == "моно А3.5"


def test_extracts_quantity():
    result = guess_fields_from_text("кількість: 4 шт")
    assert result["quantity_guess"] == "4"


def test_extracts_kind():
    result = guess_fields_from_text("на фрезерування: абатмент")
    assert result["kind_guess"] == "абатмент"


def test_missing_fields_are_none():
    result = guess_fields_from_text("просто текст без підказок")
    assert result["material_color_guess"] is None
    assert result["kind_guess"] is None
    assert result["quantity_guess"] is None


def test_case_insensitive():
    result = guess_fields_from_text("КОЛІР: пмма A2")
    assert result["material_color_guess"] == "пмма A2"


def test_dash_separated_color():
    result = guess_fields_from_text("Колір - А2; Кількість - 4")
    assert result["material_color_guess"] == "А2"


def test_dash_separated_quantity():
    result = guess_fields_from_text("Кількість - 4")
    assert result["quantity_guess"] == "4"


def test_dash_separated_quantity_no_space_after_number():
    result = guess_fields_from_text("Просимо виготовити коронку, кількість - 2шт.")
    assert result["quantity_guess"] == "2"


def test_bare_subject_used_as_material_color_fallback():
    """Real client email: subject 'моно а3', empty body, no keywords at all."""
    result = guess_fields_from_text("моно а3\n", subject="моно а3")
    assert result["material_color_guess"] == "моно а3"


def test_long_subject_not_used_as_material_color_fallback():
    result = guess_fields_from_text(
        "Просимо прорахувати роботу якнайшвидше, дякуємо\n",
        subject="Просимо прорахувати роботу якнайшвидше, дякуємо",
    )
    assert result["material_color_guess"] is None


def test_keyword_match_takes_priority_over_subject_fallback():
    result = guess_fields_from_text("колір: пмма A2\n", subject="нове замовлення")
    assert result["material_color_guess"] == "пмма A2"


def test_bare_body_used_as_fallback_when_subject_empty():
    """Real client email: empty subject, body 'емаушан а4', no keywords."""
    result = guess_fields_from_text("\nемаушан а4\r\n", subject="", body="емаушан а4\r\n")
    assert result["material_color_guess"] == "емаушан а4"


def test_subject_fallback_takes_priority_over_body_fallback():
    result = guess_fields_from_text("моно а3\nпмма а2", subject="моно а3", body="пмма а2")
    assert result["material_color_guess"] == "моно а3"


# --- fuzzy_match_material_color -------------------------------------------------


def test_fuzzy_match_material_color_accepts_close_typo():
    known = ["моно А3.5", "пмма A2", "титан корея"]
    assert fuzzy_match_material_color("моно а3.5.", known) == "моно А3.5"


def test_fuzzy_match_material_color_rejects_made_up_word():
    known = ["моно А3.5", "пмма A2", "титан корея", "500", "800"]
    assert fuzzy_match_material_color("емаушан а4", known) is None


def test_fuzzy_match_material_color_no_known_materials_returns_none():
    assert fuzzy_match_material_color("моно а3", []) is None
    assert fuzzy_match_material_color("моно а3", None) is None


def test_fuzzy_match_material_color_latin_subject_maps_to_cyrillic():
    """Clients write email subjects in Latin ('emo a3.5', 'pmma a2') but the
    sheet's materials are Cyrillic ('емо а3.5', 'пмма а2'). Transliteration
    must bridge the two alphabets — a real gap found on the live ukr.net box."""
    known = ["емо а3.5", "пмма а2", "емо а2", "емо а3", "моно а3.5"]
    assert fuzzy_match_material_color("emo a3.5", known) == "емо а3.5"
    assert fuzzy_match_material_color("pmma a2", known) == "пмма а2"
    # colour digits stay distinct: 'emo a2' must not grab 'емо а3'
    assert fuzzy_match_material_color("emo a2", known) == "емо а2"


def test_fuzzy_match_never_swaps_the_shade_the_client_named():
    """07.10.26, Островський: тема «Monolith BL3» нечітко збігалась із
    «моноліт а3» зі словника таблиці (87 балів — відтінок лише дві літери з
    дванадцяти), і картка підставила `mono a3`. Названий відтінок мусить
    збігтись, інакше здогад іде запасним шляхом — родиною матеріалу з BL."""
    known = ["моноліт а3", "моноліт д3", "моно а3", "емо а2", "моно а3.5"]
    assert fuzzy_match_material_color("Monolith BL3", known) is None
    assert fuzzy_match_material_color("monolith a3", known) == "моноліт а3"
    assert fuzzy_match_material_color("моно а3.5.", known) == "моно а3.5"
    guesses = guess_fields_from_text(
        "Monolith BL3", subject="Monolith BL3", body="", known_materials=known
    )
    assert guesses["material_color_guess"] == "Monolith BL3"


def test_fuzzy_match_material_color_latin_garbage_still_rejected():
    """Transliteration must not turn nonsense into a false positive."""
    known = ["емо а3.5", "пмма а2", "500", "800"]
    assert fuzzy_match_material_color("xyzzy", known) is None


# --- guess_fields_from_text + known_materials integration -----------------------


def test_bare_subject_fallback_maps_typo_to_known_material():
    """Client typo 'моно а3 ' (trailing space/dot) should map to the sheet's
    canonical 'моно А3.5' when that's the closest known reference value."""
    known_materials = ["моно А3.5", "пмма A2", "титан корея"]
    result = guess_fields_from_text(
        "моно а3.5.\n", subject="моно а3.5.", known_materials=known_materials
    )
    assert result["material_color_guess"] == "моно А3.5"


def test_bare_body_fallback_made_up_word_not_accepted_with_known_materials():
    """The 'емаушан а4' test email from the user: a made-up word that isn't
    close to anything real should NOT be accepted as material_color_guess
    when a reference list is supplied."""
    known_materials = ["моно А3.5", "пмма A2", "титан корея", "500", "800"]
    result = guess_fields_from_text(
        "\nемаушан а4\r\n",
        subject="",
        body="емаушан а4\r\n",
        known_materials=known_materials,
    )
    assert result["material_color_guess"] is None


def test_bare_fallback_without_known_materials_keeps_old_behaviour():
    """No known_materials passed at all (None, the default) — regression
    guard: existing behaviour of accepting the short phrase as-is must not
    change, since existing callers/tests don't pass this argument."""
    result = guess_fields_from_text("емаушан а4\n", subject="емаушан а4")
    assert result["material_color_guess"] == "емаушан а4"


def test_bare_fallback_with_empty_known_materials_keeps_old_behaviour():
    """Explicit empty list behaves the same as None (old behaviour)."""
    result = guess_fields_from_text(
        "емаушан а4\n", subject="емаушан а4", known_materials=[]
    )
    assert result["material_color_guess"] == "емаушан а4"


def test_keyword_takes_priority_over_fuzzy_fallback_regardless_of_known_materials():
    """A keyword match ('колір:') must win even when known_materials is
    supplied and even when the keyword's own value wouldn't fuzzy-match
    anything in known_materials."""
    known_materials = ["зовсім інша назва"]
    result = guess_fields_from_text(
        "колір: пмма A2\n", subject="нове замовлення", known_materials=known_materials
    )
    assert result["material_color_guess"] == "пмма A2"


# --- guess_service_type -----------------------------------------------------
#
# This is a display-only hint for the mail triage screen (CLAUDE.md screen
# 2), never a filter that removes a message from the list — see the
# function's docstring. Tests below only cover the return value, not any
# hiding behaviour, because there is none to test: guess_service_type never
# sees the full email list, only free text.


def test_guess_service_type_detects_3d_print_ukrainian():
    assert guess_service_type("Добрий день, потрібен 3D друк моделі щелепи") == "3d_print"


def test_guess_service_type_detects_3d_print_surzhyk_short():
    assert guess_service_type("3д друк, дякую") == "3d_print"


def test_guess_service_type_detects_hyphenated_and_verb_form():
    assert guess_service_type("Прошу надрукувати модель, файл додаю") == "3d_print"


def test_guess_service_type_detects_english_phrasing():
    assert guess_service_type("Hi, could you do 3D printing of these models?") == "3d_print"


def test_guess_service_type_milling_email_returns_none():
    """A normal milling order with no mention of printing at all — the
    default assumption for this mailbox, so None (not a milling-specific
    string) is the expected 'no signal' result."""
    result = guess_service_type(
        "Добрий день, на фрезерування: колір пмма A2, кількість: 3 шт, дякую"
    )
    assert result is None


def test_guess_service_type_unrelated_text_returns_none():
    assert guess_service_type("Дзвоніть, будь ласка, після обіду") is None


def test_guess_service_type_empty_text_returns_none():
    assert guess_service_type("") is None
    assert guess_service_type(None) is None


def test_guess_service_type_mixed_milling_and_printing_flags_as_3d_print():
    """Decision: when a message mentions BOTH milling and 3D printing, we
    still flag it as '3d_print' rather than None/milling. This is a
    deliberate choice, not an oversight — see the docstring. An operator
    double-checking a mixed email that turns out to be milling-only costs
    nothing (this is only a visual hint, the email stays in the list either
    way); silently treating a mixed request as pure milling could mean the
    3D-print half of the request gets missed entirely."""
    mixed_text = (
        "Добрий день, на фрезерування: колір пмма A2, кількість 3 шт. "
        "Також окремо потрібен 3d друк моделі щелепи."
    )
    assert guess_service_type(mixed_text) == "3d_print"


# --- Deterministic material-family recogniser (sheet-independent backstop) ---

@pytest.mark.parametrize("text,expected", [
    ("emo a2", "emo a2"),
    ("pmma a3.5", "pmma a3.5"),
    ("моно а3", "моно а3"),
    ("monolight a3", "monolight a3"),
    ("Fwd: pmma a2", "pmma a2"),
    ("цирконій 800", "цирконій 800"),
    ("титан корея", "титан корея"),
    ("pmma", "pmma"),            # family without colour still recognised
])
def test_material_family_recognises_real_subjects(text, expected):
    assert guess_material_color_family(text).lower() == expected.lower()


@pytest.mark.parametrize("text", ["ky", "hello world", "", None, "замовлення на завтра"])
def test_material_family_ignores_non_materials(text):
    assert guess_material_color_family(text) is None


def test_family_backstop_fires_when_sheet_fuzzy_misses():
    # "emo a2" never in the lab sheet vocab → fuzzy returns nothing, family wins.
    result = guess_fields_from_text("emo a2", subject="emo a2", body="",
                                    known_materials=["моно а3", "титан корея"])
    assert result["material_color_guess"].lower() == "emo a2"


# --- Client from forwarded headers ---

@pytest.mark.parametrize("body,expected", [
    ("---------- Forwarded message ---------\nFrom: Ivan Petrov <ivan@x.com>\n", "Ivan Petrov"),
    ("Від: Петро Іваненко <p@ukr.net>\nтекст", "Петро Іваненко"),
    ("From: client@example.com\n", "client@example.com"),
    ('From: "Клініка Люмі" <lumi@ukr.net>', "Клініка Люмі"),
])
def test_client_from_forward_extracts_sender(body, expected):
    assert guess_client_from_forward(body) == expected


@pytest.mark.parametrize("body", ["", None, "звичайний текст без заголовків"])
def test_client_from_forward_none_when_absent(body):
    assert guess_client_from_forward(body) is None


def test_guess_fields_sets_client_from_forwarded_body():
    result = guess_fields_from_text(
        "Fwd: pmma a2\nFrom: Стоматологія Люмі <lumi@ukr.net>\nфайли у вкладенні",
        subject="Fwd: pmma a2",
        body="From: Стоматологія Люмі <lumi@ukr.net>\nфайли у вкладенні",
    )
    assert result["client_name_guess"] == "Стоматологія Люмі"
    assert result["material_color_guess"].lower() == "pmma a2"


def test_quantity_written_after_the_number():
    r"""«5 шт» — найчастіша форма в живих листах, і вона раніше не розпізнавалась
    ЗОВСІМ: регекс вимагав ключове слово ПЕРЕД числом (аудит 05.09.26, M-9).

    Регрес, який ловить тест: повернути патерн
    r"(?:кількість|к-сть|шт\.?)[:\s]*[-–]?\s*(\d+)" — quantity_guess стане None.
    """
    assert guess_fields_from_text("Доброго дня, 5 шт коронок")["quantity_guess"] == "5"
    assert guess_fields_from_text("12 штук")["quantity_guess"] == "12"
    assert guess_fields_from_text("потрібно 3 одиниці")["quantity_guess"] == "3"
    assert guess_fields_from_text("7 од")["quantity_guess"] == "7"


def test_quantity_does_not_fire_on_a_random_number():
    """Число саме по собі — не кількість; «од» мусить бути окремим словом."""
    assert guess_fields_from_text("замовлення 24122")["quantity_guess"] is None
    assert guess_fields_from_text("2026 однак не вийшло")["quantity_guess"] is None


@pytest.mark.parametrize(
    "text",
    [
        "монополія на ринку",
        "монопольний постачальник",
        "дякуємо, дуже емоційно чекаємо",
        "emotional support",
    ],
)
def test_material_family_needs_a_word_boundary_on_the_right(text):
    """«моно»/«емо» — короткі префікси без правої межі слова, тож звичайні
    слова давали матеріал (аудит 05.09.26, M-9).

    Регрес, який ловить тест: прибрати _NOT_LETTER з альтернатив моно/mono/
    емо/emo — «монополія» знову поверне «моно».
    """
    assert guess_material_color_family(text) is None


@pytest.mark.parametrize(
    "text, expected",
    [
        ("моно а3", "моно а3"),
        ("mono a3", "mono a3"),
        ("емо А2", "емо А2"),
        ("моноліт а 3", "моноліт а 3"),
        ("монолит а2", "монолит а2"),   # рос. написання не мусить загубитись
        ("Emotions a2", "Emotions a2"),  # повна назва лінійки — теж матеріал
        ("pmma a3.5", "pmma a3.5"),
    ],
)
def test_material_family_still_recognises_real_wording(text, expected):
    assert guess_material_color_family(text) == expected


# --- M.6: здогад про клієнта лише для пересланих ----------------------------


def test_quoted_from_line_in_a_plain_letter_does_not_become_the_client():
    """У звичайному листі рядок «From:» цілком може бути цитатою попереднього
    листування або підписом. Здогад показував оператору ЧУЖЕ імʼя, і виглядав
    він так само впевнено, як правильний. Порожнє поле чесніше."""
    result = guess_fields_from_text(
        "pmma a2\nдобрий день, як домовлялись\nFrom: Адмін <admin@lab.ua>",
        subject="pmma a2",
        body="добрий день, як домовлялись\nFrom: Адмін <admin@lab.ua>",
    )

    assert result["client_name_guess"] is None


def test_forward_marker_in_the_body_is_enough():
    """Тему могли переписати руками — тоді пересилання видно лише по
    службовому роздільнику в тілі."""
    result = guess_fields_from_text(
        "pmma a2",
        subject="pmma a2",
        body="---------- Переслане повідомлення ----------\n"
             "From: Стоматологія Люмі <lumi@ukr.net>",
    )

    assert result["client_name_guess"] == "Стоматологія Люмі"


@pytest.mark.parametrize(
    "text, expected",
    [
        # 06.12.26: «колір: А3,5» давало «А3» — кома різала половинку відтінку,
        # і картка ставила A3 замість A3.5 (листи 4087, 4164, 4187, 4926).
        ("колір: А3,5", "А3,5"),
        ("Колір - A3,5 моноліт", "A3,5 моноліт"),
        ("цирконій колір А3,5", "А3,5"),
        ("колір: моноліт А3,5\nкількість 2", "моноліт А3,5"),
        ("колір: B3.5", "B3.5"),
        # Кома як роздільник переліку лишається роздільником.
        ("колір: A2, кількість 3", "A2"),
        ("колір: A3, 5 шт", "A3"),
        ("Матеріал: Monolith, колір A3,5", "Monolith"),
    ],
)
def test_colour_keyword_keeps_the_decimal_half_shade(text, expected):
    assert guess_fields_from_text(text)["material_color_guess"] == expected


def test_family_reads_slash_half_shade():
    assert guess_material_color_family("Multilayer Monolith A3/5 2 коронки") == "Monolith A3/5"
    assert guess_material_color_family("моно А3,5") == "моно А3,5"


def test_colour_keyword_still_splits_on_a_non_half_comma():
    # Половинка у Vita лише «,5»; «A2,3 шт» — колір і кількість через кому.
    assert guess_fields_from_text("колір: A2,3 шт")["material_color_guess"] == "A2"
    assert guess_fields_from_text("колір: A2,50 шт")["material_color_guess"] == "A2"


@pytest.mark.parametrize(
    "text, expected",
    [
        # Ревʼю 06.12.26: кома після НЕ-A3 — це кількість, а не половинка.
        ("колір: A2,5 коронок", "A2"),
        ("колір: А1,5 шт", "А1"),
        ("колір: A3,50 шт", "A3"),
        ("колір: А 3,5", "А 3,5"),
    ],
)
def test_only_a3_has_a_half_shade_in_the_colour_keyword(text, expected):
    assert guess_fields_from_text(text)["material_color_guess"] == expected


def test_family_half_shade_is_only_a3():
    assert guess_material_color_family("моно A2,5 шт") == "моно A2"
    assert guess_material_color_family("Monolith A3/50") == "Monolith A3"
    assert guess_material_color_family("Monolith A3.5") == "Monolith A3.5"
