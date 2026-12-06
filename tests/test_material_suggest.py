"""app/services/material_suggest.py — підказки матеріалу для ручного вводу:
скорочення (Tab-розгортання) + frecency з накопичених написань, з бейджем
розпізнавання. Плюс ключ звіряння match_key (кирилиця = латиниця)."""

from datetime import timedelta

from sqlalchemy import create_engine
from sqlalchemy.orm import Session
import pytest

from app.db import Base
from app.business_day import utc_now
from app.material_catalog import (
    MaterialCatalogError,
    add_shortcut,
    backfill_orders,
    ensure_seeded,
    list_shortcuts,
)
from app.material_classifier import match_key
from app.models import Order
from app.services.material_suggest import (
    invalidate_cache,
    suggest_materials,
    usage_for_expansion,
)


def make_session() -> Session:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return Session(engine)


def add_orders(session: Session, spellings: dict[str, int], *, days_ago: int = 1) -> None:
    created = utc_now() - timedelta(days=days_ago)
    for text, count in spellings.items():
        for _ in range(count):
            session.add(
                Order(source="lab", status="нове", material_color=text, created_at=created)
            )
    session.flush()
    backfill_orders(session, only_unresolved=False)
    session.commit()


# ── match_key ────────────────────────────────────────────────────────────────


def test_match_key_folds_cyrillic_and_latin_to_one_cluster():
    assert match_key("моно а3") == match_key("mono a3")
    assert match_key("Моно А3,5") == match_key("mono a3.5")
    assert match_key("") == ""


# ── shortcuts ────────────────────────────────────────────────────────────────


def test_add_shortcut_rejects_duplicate_key_across_alphabets():
    with make_session() as session:
        add_shortcut(session, "мл", "mono")
        # `ml` folds to the same key as `мл` — the shortcut is already taken.
        with pytest.raises(MaterialCatalogError):
            add_shortcut(session, "ml", "monolit")
        assert len(list_shortcuts(session)) == 1


def test_add_shortcut_rejects_empty():
    with make_session() as session:
        with pytest.raises(MaterialCatalogError):
            add_shortcut(session, "  ", "mono")
        with pytest.raises(MaterialCatalogError):
            add_shortcut(session, "мл", "  ")


# ── suggestions ──────────────────────────────────────────────────────────────


def test_shortcut_expands_when_unique_and_carries_badge():
    invalidate_cache()
    with make_session() as session:
        ensure_seeded(session)
        add_shortcut(session, "мл", "mono a3")
        items = suggest_materials(session, "мл")
        assert items, "скорочення має знайтись"
        top = items[0]
        assert top.kind == "shortcut"
        assert top.text == "mono a3"
        assert top.is_expand is True  # єдиний збіг → Tab розгортає
        assert top.badge == "Zr"  # `mono` розпізнається як Цирконій


def test_ambiguous_prefix_does_not_expand():
    invalidate_cache()
    with make_session() as session:
        ensure_seeded(session)
        add_shortcut(session, "ма", "mono a3")
        add_shortcut(session, "маб", "mono a3.5")
        # «м» — префікс обох, точний збіг жодного → Tab не розгортає.
        items = suggest_materials(session, "м")
        assert len(items) >= 2
        assert all(it.is_expand is False for it in items), "двозначність → Tab не розгортає"


def test_exact_shortcut_key_expands_despite_longer_neighbor():
    """`ma3` = `mono a3` розгортається, хоча поруч `ma35` = `mono a3,5`
    (скарга 16.09.26: точний збіг ключа мусить вигравати над сусідом-префіксом)."""
    invalidate_cache()
    with make_session() as session:
        ensure_seeded(session)
        add_shortcut(session, "ma3", "mono a3")
        add_shortcut(session, "ma35", "mono a3.5")
        items = suggest_materials(session, "ma3")
        expandable = [it for it in items if it.is_expand]
        assert len(expandable) == 1
        assert expandable[0].text == "mono a3"


def test_frecency_ranks_by_frequency_and_recognizes_material():
    invalidate_cache()
    with make_session() as session:
        ensure_seeded(session)
        add_orders(session, {"mono a3": 5, "моно а3": 2, "mono a3.5": 1})
        invalidate_cache()  # кеш міг наповнитись порожнім до вставки
        items = suggest_materials(session, "mo")
        texts = [it.text for it in items]
        assert texts, "мають бути підказки"
        # `mono a3` і `моно а3` — один кластер (7 робіт), представник — частіше
        # написання; окремий кластер `mono a3.5`.
        assert items[0].text == "mono a3"
        assert items[0].count == 7
        assert items[0].badge == "Zr"


def test_unrecognized_spelling_has_no_badge():
    invalidate_cache()
    with make_session() as session:
        ensure_seeded(session)
        add_orders(session, {"zzz незрозуміле": 3})
        invalidate_cache()
        items = suggest_materials(session, "zzz")
        assert items
        assert items[0].badge is None
        assert items[0].material_id is None


def test_usage_for_expansion_counts_the_word_family():
    invalidate_cache()
    with make_session() as session:
        ensure_seeded(session)
        add_orders(session, {"mono a3": 4, "mono a3.5": 2, "титан корея": 3})
        invalidate_cache()
        assert usage_for_expansion(session, "mono") == 6
        assert usage_for_expansion(session, "") == 0


def test_empty_query_returns_nothing():
    invalidate_cache()
    with make_session() as session:
        ensure_seeded(session)
        assert suggest_materials(session, "") == []
        assert suggest_materials(session, "   ") == []


# ── справжній рендер фрагментів ──────────────────────────────────────────────


def _render(name: str, ctx: dict) -> str:
    from app.routers.deps import templates
    return templates.env.get_template(name).render(**ctx)


def test_suggest_list_fragment_renders_aria_options():
    from app.services.material_suggest import Suggestion

    items = [
        Suggestion(kind="shortcut", text="mono a3", badge="Zr", material_id=1,
                   shortcut="мл", is_expand=True),
        Suggestion(kind="frecency", text="mono a3.5", badge="Zr", material_id=1, count=83),
        Suggestion(kind="frecency", text="загадка", badge=None, material_id=None, count=4),
    ]
    html = _render("_suggest_list.html", {"items": items, "field": "material"})
    assert 'role="option"' in html
    assert 'data-value="mono a3"' in html
    assert 'data-expand="1"' in html          # унікальне скорочення → Tab
    assert "<kbd>Tab</kbd>" in html
    assert "83 робіт" in html
    assert 'title="Матеріал не розпізнано"' in html  # бейдж «?» на нерозпізнаному


def test_shortcuts_table_fragment_renders():
    ctx = {
        "shortcuts": [
            {"id": 1, "shortcut": "мл", "expansion": "mono", "used": 445,
             "badge": "Zr", "recognized": True},
            {"id": 2, "shortcut": "зг", "expansion": "загадка", "used": 0,
             "badge": None, "recognized": False},
        ]
    }
    html = _render("_matlib_shortcuts.html", ctx)
    assert "445" in html
    assert 'action="/settings/materials/shortcut/1/edit"' in html   # рядок = форма редагування
    assert "/settings/materials/shortcut/1/delete" in html          # хрестик через formaction
    assert 'action="/settings/materials/shortcut/autofill"' in html # кнопка «Заповнити з бази»
    assert 'action="/settings/materials/shortcut/add"' in html
    assert 'value="mono"' in html and 'value="мл"' in html          # поля наповнені
    assert "is-unknown" in html  # нерозпізнане написання підсвічене


def test_shortcut_hidden_once_material_word_typed_in_full():
    """«emo a2» — оператор уже дописав слово; скорочення `емо→emo` там нічого
    не змінить (перше слово вже «emo»). Тоді перший рядок — frecency «emo a2»,
    а не голе «emo» (власник 16.09.26)."""
    invalidate_cache()
    with make_session() as session:
        ensure_seeded(session)
        add_shortcut(session, "емо", "emo")
        add_orders(session, {"emo a2": 5})
        invalidate_cache()
        items = suggest_materials(session, "emo a2")
        assert all(it.kind != "shortcut" for it in items), "no-op скорочення сховане"
        assert items and items[0].text == "emo a2"


def test_cyrillic_shortcut_still_shown_with_colour():
    """`емо a2` кирилицею — розгортання в латинське «emo» ЩЕ змінює поле
    (алфавіт), тож скорочення лишається з Tab."""
    invalidate_cache()
    with make_session() as session:
        ensure_seeded(session)
        add_shortcut(session, "емо", "emo")
        items = suggest_materials(session, "емо a2")
        assert any(it.kind == "shortcut" and it.text == "emo" for it in items)


# ── autofill ─────────────────────────────────────────────────────────────────


def test_autofill_creates_shortcuts_for_all_recognized_variants():
    """Кнопка «Заповнити з бази»: скорочення на всі розпізнані написання, що
    трапляються ≥3 разів. Нерозпізнане й рідкісне — оминаємо."""
    from app.services.material_suggest import autofill_shortcuts
    from app.material_catalog import list_shortcuts

    invalidate_cache()
    with make_session() as session:
        ensure_seeded(session)
        add_orders(session, {"mono a3": 6, "mono a2": 5, "pmma a2": 4,
                             "щось дике": 4, "mono a1": 1})
        invalidate_cache()
        added, skipped = autofill_shortcuts(session)
        session.commit()
        exps = {r.expansion for r in list_shortcuts(session)}
        assert "mono a3" in exps and "mono a2" in exps and "pmma a2" in exps
        assert "mono a1" not in exps      # рідкісне (1 раз) — пропущено
        assert "щось дике" not in exps    # нерозпізнане — без бейджа, пропущено
        assert added >= 3


def test_autofill_is_idempotent_and_avoids_collisions():
    """Повторний запуск нічого не дублює; різні написання з однаковим базовим
    кодом отримують розширений код або чесно пропускаються."""
    from app.services.material_suggest import autofill_shortcuts
    from app.material_catalog import list_shortcuts, MaterialShortcut
    from sqlalchemy import func, select as sa_select

    invalidate_cache()
    with make_session() as session:
        ensure_seeded(session)
        add_orders(session, {"mono a3": 6, "mono a2": 5})
        invalidate_cache()
        autofill_shortcuts(session)
        session.commit()
        n1 = session.scalar(sa_select(func.count(MaterialShortcut.id)))
        added2, _ = autofill_shortcuts(session)
        session.commit()
        n2 = session.scalar(sa_select(func.count(MaterialShortcut.id)))
        assert added2 == 0 and n1 == n2
        keys = [r.key for r in list_shortcuts(session)]
        assert len(keys) == len(set(keys))  # без колізій ключів


def test_update_shortcut_edits_and_guards_uniqueness():
    from app.material_catalog import add_shortcut, update_shortcut, list_shortcuts, MaterialCatalogError

    with make_session() as session:
        ensure_seeded(session)
        a = add_shortcut(session, "мл", "mono")
        add_shortcut(session, "пм", "pmma")
        # правка написання й скорочення того самого рядка
        update_shortcut(session, a.id, "мон", "mono a3")
        row = next(r for r in list_shortcuts(session) if r.id == a.id)
        assert row.shortcut == "мон" and row.expansion == "mono a3"
        # не можна зайняти ключ іншого рядка
        with pytest.raises(MaterialCatalogError):
            update_shortcut(session, a.id, "пм", "mono a3")


# ── забута розкладка ─────────────────────────────────────────────────────────


def test_match_keys_maps_wrong_keyboard_layout():
    """`ьщтщ ф3` на ЙЦУКЕН — це `mono a3` на QWERTY."""
    from app.material_classifier import match_keys

    assert "mono a3" in match_keys("ьщтщ ф3")
    assert "mono a3" in match_keys("моно а3")   # гомогліфний шлях теж лишається
    assert "mono a3" in match_keys("mono a3")   # латиниця — без змін


def test_suggest_finds_material_typed_in_wrong_layout():
    """Оператор забув переключити розкладку: `ьщтщ ф3` має знайти `mono a3`."""
    invalidate_cache()
    with make_session() as session:
        ensure_seeded(session)
        add_orders(session, {"mono a3": 6, "pmma a2": 3})
        invalidate_cache()
        items = suggest_materials(session, "ьщтщ ф3")
        assert items and items[0].text == "mono a3"
        assert items[0].kind == "frecency"   # повна заміна, не word-only


def test_match_keys_maps_reverse_layout_latin_to_cyrillic():
    """`nbnfy` на QWERTY — це `титан` на ЙЦУКЕН (згорнуто до `titan`)."""
    from app.material_classifier import match_keys

    assert "titan" in match_keys("nbnfy")


def test_suggest_finds_cyrillic_material_typed_in_latin_layout():
    """Забув переключити НА кирилицю: `nbnfy` має знайти написання «титан»."""
    invalidate_cache()
    with make_session() as session:
        ensure_seeded(session)
        add_orders(session, {"титан": 5, "mono a3": 3})
        invalidate_cache()
        items = suggest_materials(session, "nbnfy")
        assert items and any("титан" in it.text or it.text == "титан" for it in items)
        assert items[0].kind == "frecency"


# ── канонічні чіпи для листа (власник 25.09.26: «прибрати кирилицю — mono a2») ─


def _canon_session():
    session = make_session()
    add_orders(session, {
        "mono a3": 20, "mono a2": 12, "mono a3,5": 9, "monolith a3": 1,
        "моноліт а 3": 8, "моноліт а 2": 6,
        "emo a2": 7, "emo a3.5": 5, "pmma a3": 5, "pmma a2": 5, "kappa": 6,
        "tit": 5, "z nat a3": 2, "pmmma a3": 2,
    })
    invalidate_cache()
    return session


def test_canonical_chips_are_latin_only_and_follow_the_letter_shades():
    from app.services.material_suggest import canonical_suggestions

    with _canon_session() as session:
        # «Monolith» з листа → `mono` (частота б'є рідкісне `monolith`), відтінки
        # листа — у каноні цеху (`a3,5` з комою, як пишуть найчастіше).
        chips = canonical_suggestions(session, "Monolith", ["a3.5", "a3"])
        assert [(c.kind, c.text) for c in chips[:2]] == [("best", "mono a3,5"), ("best", "mono a3")]
        # Далі — варіант тієї ж категорії з відтінком листа.
        assert [(c.kind, c.text) for c in chips[2:]] == [("alt", "emo a3.5")]
        # Без відтінків — найчастіші написання матеріалу, жодної кирилиці.
        assert [s.text for s in canonical_suggestions(session, "моноліт")] == [
            "mono a3", "mono a2", "mono a3,5"
        ]
        # Відтінок із самого здогаду, кирилична «А» = латинська.
        # Першим — найімовірніше, далі варіанти тієї ж категорії (mono a2…).
        first = canonical_suggestions(session, "Емо А2")[0]
        assert (first.kind, first.text) == ("best", "emo a2")
        first = canonical_suggestions(session, "Emotions A 3,5")[0]
        assert (first.kind, first.text) == ("best", "emo a3.5")


def test_canonical_chips_never_invent_colour_or_material():
    from app.services.material_suggest import canonical_suggestions

    with _canon_session() as session:
        # «корея» — не відтінок: чіп не «tit корея», а сам канон матеріалу.
        texts = [s.text for s in canonical_suggestions(session, "титан корея")]
        assert texts[0] == "tit" and not any("kopeя" in t or "корея" in t for t in texts)
        # Однолітерне `z` (з `z nat a3`) не ловить будь-яке слово на з-.
        assert canonical_suggestions(session, "зуб") == []
        assert canonical_suggestions(session, "") == []


def test_doceram_a2_is_the_800_disc_and_monochrome_is_not_monolith():
    """07.10.26, Михно: «Циркон Doceram монохромний A2». Картка дала `mono a2`:
    «монохромний» за початком «моно…» ставало Monolith, а Doceram система не
    знала. Цех пише Doceram голим кодом виробника — `800` = A2 опак, `500` =
    A1 опак (CLAUDE.md §3). Інших кодів власник не давав — не вгадуємо."""
    from app.services.material_suggest import best_material, canonical_suggestions, row_label

    with _canon_session() as session:
        add_orders(session, {"800": 6, "500": 5})
        invalidate_cache()
        text = "Фрезерування вкладка однокоренева 14\nЦиркон Doceram монохромний A2"
        assert best_material(session, "Цирконій", text) == "800"
        assert [(c.kind, c.text) for c in canonical_suggestions(session, "Цирконій", context=text)] == [
            ("best", "800")
        ], "жодних mono/emo поруч: це інший диск"
        assert row_label(session, "Цирконій", text)["text"] == "800"
        # Кирилицею, A1 → 500.
        assert best_material(session, "Цирконій", "Доцерам А1") == "500"
        # Doceram з невідомим кодом — нічого, а не чужа лінія. (A3 до 18.10.26
        # теж був невідомим — тепер `1000`, див. тест нижче.)
        assert best_material(session, "Цирконій", "Doceram B1") is None
        assert canonical_suggestions(session, "Цирконій", context="Doceram B1") == []
        # «Монохромний» сам по собі — не Monolith (поле не заповнюється).
        assert best_material(session, "Цирконій", "монохромний A2") is None
        # А Monolith, назване поруч, лишається Monolith.
        assert best_material(session, "Monolith", "моноліт монохромний a2") == "mono a2"


def test_doceram_a3_is_the_1000_disc_even_misspelled():
    """18.10.26, Ковтун: «вкладки з діоксиду цирконію Docrem A3» — картка дала
    «цирконій». Власник: це `1000`, A3 опак. Одруківка без «а» теж Doceram."""
    from app.services.material_suggest import best_material

    with _canon_session() as session:
        add_orders(session, {"1000": 4, "800": 6, "mono a3": 9})
        invalidate_cache()
        text = "Доброго дня Фрезеровані вкладки з діоксиду цирконію Docrem A3"
        assert best_material(session, "цирконій", text) == "1000"
        assert best_material(session, "Цирконій", "Доцрем А3") == "1000"
        assert best_material(session, "Цирконій", "Doceram A3") == "1000"


def test_canonical_material_builds_missing_spelling_in_latin():
    from app.services.material_suggest import canonical_material

    with _canon_session() as session:
        assert canonical_material(session, "моноліт", "а 2") == "mono a2"
        # Такого відтінку в даних ще не було — складаємо, але латиною.
        assert canonical_material(session, "Monolith", "д3") == "mono d3"
        assert canonical_material(session, "невідомо", "a3") is None


def test_material_word_found_in_customer_text_when_guess_names_only_colour():
    """Бойовий лист 25.09.26: здогад — лише «B1», а в тексті «Колір B1, циркон,
    Monolight…». Першим — `mono b1` (і він же в поле), далі варіанти."""
    from app.services.material_suggest import best_material, canonical_suggestions

    text = "Колір B1, циркон, Monolight Покритий опаком Якібчук Олександр"
    with _canon_session() as session:
        add_orders(session, {"mono b1": 6, "emo b1": 5})
        invalidate_cache()
        chips = canonical_suggestions(session, "B1", context=text)
        assert chips[0].text == "mono b1" and chips[0].kind == "best"
        assert all(c.kind == "alt" for c in chips[1:])
        assert best_material(session, "B1", text) == "mono b1"
        # Криве «капа» в тексті — `kappa` (нечіткий збіг слова).
        assert best_material(session, "", "капа а2") == "kappa a2"


def test_kapa_letter_without_colour_fills_the_field():
    """Бойовий лист 29.09.26 (Клименко): «Фрезеровані капи … хочу замовити
    фрезерування капи, без обробки». Капа кольору не має, а слово стоїть у
    відмінку — поле лишалось порожнім, чіп «без матеріалу». Тепер — `kappa`."""
    from app.services.material_suggest import best_material, row_label

    text = "Фрезеровані капи\nВітаю, хочу замовити фрезерування капи, без обробки."
    with _canon_session() as session:
        assert best_material(session, None, text) == "kappa"
        assert row_label(session, None, text)["text"] == "kappa"
        # «Сплінт» кирилицею (Шилюк 18.10.26, тема «Сплінт Фр.») — теж капа.
        for word in ("капу", "капи", "каппа", "splint", "сплінт", "Сплинт"):
            assert best_material(session, None, f"фрезерування {word}") == "kappa", word
        # Колір названо — він лишається (як і було).
        assert best_material(session, "", "капа а2") == "kappa a2"
        # Матеріал із кольором без кольору в листі — як і було, не вгадуємо.
        assert best_material(session, "Monolith", "Monolith, дякую") is None


def test_russian_spelling_reaches_the_latin_line():
    """Бойовий лист 25.09.26 «Эмоушен а3» (Proton Mail): «э» не складалась у `e`,
    і чіп рядка лишався порожнім. Тепер — `emo a3`, як «емоушен а3»."""
    from app.services.material_suggest import best_material, row_label

    with _canon_session() as session:
        assert best_material(session, "Эмоушен а3") == "emo a3"
        assert row_label(session, "", "Эмоушен а3")["text"] == "emo a3"


def test_customer_text_does_not_invent_material_from_ordinary_words():
    from app.services.material_suggest import best_material, canonical_suggestions

    with _canon_session() as session:
        # «тітка» починається на `tit`, але це не титан — бібліотека не впізнає.
        assert canonical_suggestions(session, "", context="тітка передасть, зуби 11 21") == []
        # Службовий лист без жодного матеріалу — жодного чіпа.
        assert canonical_suggestions(session, "", context="Вам видано доступ до IMAP") == []
        # Відтінку немає — поле не заповнюємо (вгадувати колір не можна).
        assert best_material(session, "Monolith", "Monolith, дякую") is None


def test_alternatives_skip_one_off_typos_in_the_sheet():
    """Описка з таблиці (`pmmma a3`, 2 роботи) — не лінія, у варіанти не лізе."""
    from app.services.material_suggest import canonical_suggestions

    with _canon_session() as session:
        texts = [c.text for c in canonical_suggestions(session, "пмма а3")]
        assert texts[0] == "pmma a3" and "pmmma a3" not in texts


def test_slash_half_shade_is_a35():
    """19.10.26, Веклин: «РММА А-3/5» — картка показувала `pmma a3`. Скісна
    риска між 3 і 5 тут — десятковий роздільник; дати й дроби не чіпаємо."""
    from app.material_match import _tokens
    from app.services.material_suggest import best_material

    assert _tokens("PMMA A-3/5") == ["pmma", "a3.5"]
    assert _tokens("A 3/5") == ["a3.5"]
    assert _tokens("нова пошта 15/5") == ["нова", "пошта", "15", "5"]
    assert _tokens("15/05 a3") == ["15", "05", "a3"]
    with _canon_session() as session:
        assert best_material(session, "", "Без теми\nPMMA A-3/5 Басараб") == "pmma a3.5"
        assert best_material(session, "PMMA A3/5") == "pmma a3.5"


def test_doceram_without_final_m_is_still_doceram():
    """19.10.26, Хома: «циркон docera--3.5». Doceram без «м» — теж Doceram, тож
    чужа лінія (mono/emo) не підставляється; коду для A3.5 власник не давав."""
    from app.services.material_suggest import best_material, doceram_code

    assert doceram_code("", "циркон docera--3.5")[0] is True
    with _canon_session() as session:
        # «--3.5» без літери — відтінком не читається, поле порожнє (як і було).
        assert best_material(session, "", "циркон docera--3.5") is None
        # Власник 20.11.26: A3.5 Doceram — `1333` (до того коду не було).
        assert best_material(session, "", "циркон docera A3.5") == "1333"
        # Відтінок без коду — як і було, нічого.
        assert best_material(session, "", "циркон docera B2") is None


def test_titanium_and_wax_without_colour_fill_the_field():
    """Власник 20.11.26: за 14 днів 4 листи зі словом «титан» без кольору —
    оператор щоразу вписував `tit`, а поле лишалось порожнім. Титан і віск, як
    капа, кольору не мають."""
    from app.services.material_suggest import best_material, splint_material

    with _canon_session() as session:
        add_orders(session, {"wax": 6, "tit": 10})
        invalidate_cache()
        assert best_material(session, "Титановий", "Титановий абатмент, titan") == "tit"
        assert best_material(session, None, "Прошу відфрезерувати з титану") == "tit"
        assert best_material(session, None, "Фрезерування воск, 3 одиниці") == "wax"
        # Листи 3333 і 3864: здогад «воску» / «Воск» — теж віск.
        assert best_material(session, "воску", "") == "wax"
        assert best_material(session, "Воск", "") == "wax"
        # Титанова основа під коронку — не титан листа.
        assert best_material(session, None, "Коронки на титановій основі, гвинтові") is None
        assert best_material(session, None, "Crowns on Ti-base, screw retained") is None
        # Колір названо — він лишається, як і було.
        assert best_material(session, "", "титан а2") == "tit a2"
        # «waxup» у назві архіву exocad і прізвище — не віск.
        assert best_material(session, None, "Коронки\n2026-11-18 waxup_slm_cad") is None
        assert best_material(session, None, "Від Воскобойник О., дякую") is None
        # Капа листа лишається капою, хоч титану в цеху більше.
        assert splint_material(session) == "kappa"
        # Матеріал з кольором без кольору в листі — не вгадуємо, як і було.
        assert best_material(session, "Monolith", "Monolith, дякую") is None


def _client_orders(session: Session, client: str, materials: list[str], *, days_ago: int = 5) -> None:
    created = utc_now() - timedelta(days=days_ago)
    for text in materials:
        session.add(Order(
            source="email", status="нове", client_name=client, material_color=text, created_at=created,
        ))
    session.commit()


def test_doceram_client_gets_code_by_letter_colour():
    """Власник 20.11.26: Doceram-клієнти пишуть лише «A2», оператор ставить
    `800`. За 14 днів 15 листів, код щоразу відповідав кольору. Клієнт, що
    бере Doceram у ≥60 % із ≥3 робіт за 90 днів, отримує код за кольором."""
    from app.services.material_suggest import best_material, doceram_habit_code

    with _canon_session() as session:
        _client_orders(session, "Яна Тестова", ["800", "1000", "800", "mono a2"])
        _client_orders(session, "Інший Клієнт", ["800", "mono a3", "emo a2", "mono a2"])
        _client_orders(session, "Новий Клієнт", ["800", "1000"])
        text = "Добрий день, коронки, колір A2"
        assert best_material(session, "", text, client_name="Яна Тестова") == "800"
        assert best_material(session, "", "колір А1", client_name="Яна Тестова") == "500"
        assert best_material(session, "", "колір A3,5", client_name="Яна Тестова") == "1333"
        # Колір без коду, кілька кольорів, без клієнта — нічого.
        assert best_material(session, "", "колір B1", client_name="Яна Тестова") is None
        assert best_material(session, "", "A2 і A3", client_name="Яна Тестова") is None
        assert best_material(session, "", text) is None
        # Матеріал названо — слово листа важить більше за звичку.
        assert best_material(session, "", "Monolith A2", client_name="Яна Тестова") == "mono a2"
        # Doceram лише 25 % робіт / лише 2 роботи — звички немає.
        assert best_material(session, "", text, client_name="Інший Клієнт") is None
        assert best_material(session, "", text, client_name="Новий Клієнт") is None
        # Звичка рахується ДО листа: роботи, старші за вікно, не входять.
        early = utc_now() - timedelta(days=200)
        assert doceram_habit_code(session, "Яна Тестова", "a2", before=early) is None


def _katana_session(*, stml: bool = True):
    session = make_session()
    words = {"mono a3": 20, "katana a1": 6, "utml a2": 4}
    if stml:
        words["stml a1"] = 6
    add_orders(session, words)
    invalidate_cache()
    return session


@pytest.mark.parametrize("guess, context, expected", [
    # Журнал підбору 29.11.26: картка писала «katana a1», оператор міняв на «stml a1».
    ("Katana A1", None, "stml a1"),
    ("Цирконій", "Katana A1, коронки", "stml a1"),
    ("Katana STML A1", None, "stml a1"),
    # UTML — інша серія Katana: не чіпаємо.
    ("Katana UTML A2", None, "katana a2"),
    ("Цирконій", "Katana UTML A2", "katana a2"),
])
def test_plain_katana_in_a_letter_is_the_stml_disc(guess, context, expected):
    from app.services.material_suggest import best_material

    with _katana_session() as session:
        assert best_material(session, guess, context) == expected


def test_katana_stays_when_the_shop_never_writes_stml():
    from app.services.material_suggest import best_material

    with _katana_session(stml=False) as session:
        assert best_material(session, "Katana A1", None) == "katana a1"


def test_guess_without_half_shade_takes_it_from_the_letter():
    """06.12.26: здогад «А3» (старий розбір «колір: А3,5» різав кому), а в листі
    «А3,5» — картка ставила A3. Лист правий, коли в ньому лише половинка; коли
    там обидва відтінки — здогад не чіпаємо."""
    from app.services.material_suggest import best_material, guess_shades

    assert guess_shades("А3", "Добрий день\nколір: А3,5 моноліт") == ["a3.5"]
    assert guess_shades("моноліт А3", "Monolith A3/5") == ["a3.5"]
    assert guess_shades("A3", "11 — A3, 21 — A3,5") == ["a3"]
    assert guess_shades("A3", "колір A3") == ["a3"]
    assert guess_shades("A3", None) == ["a3"]
    assert guess_shades("A2", "колір: A3,5") == ["a2"], "інший відтінок здогаду не підміняємо"
    assert guess_shades("A3.5", "колір A3") == ["a3.5"]
    with _canon_session() as session:
        assert best_material(session, "моноліт А3", "Monolith\nколір: А3,5") == "mono a3,5"
        assert best_material(session, "А3", "Emotions колір: А3,5") == "emo a3.5"
        assert best_material(session, "моноліт А3", "Monolith A3") == "mono a3"


def test_half_shade_upgrade_is_only_a3():
    from app.services.material_suggest import guess_shades

    assert guess_shades("A2", "колір B2.5") == ["a2"]
    assert guess_shades("B3", "B3,5") == ["b3"]
    assert guess_shades("A3 A2", "A3,5 A2") == ["a3.5", "a2"]
