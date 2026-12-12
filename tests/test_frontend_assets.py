"""Сторож фронтенду — страхувальна сітка для розбиття app.js (Крок 5).

Бекенд розбивався під 1168 тестами; у фронтенду тестів немає взагалі, а
ламається він тихіше за бекенд: файл із синтаксичною помилкою браузер просто
не виконує — сторінка малюється, кнопки мовчать, у консоль ніхто не дивиться.

Три речі, які ловить цей файл (рівно ті, якими ламається розбиття):

1. **Синтаксис.** Кожен наш `.js` має парситись (`node --check`).
2. **Порядок і склад завантаження.** base.html вантажить скрипти як КЛАСИЧНІ
   (не модулі) з `defer` — вони ділять один глобальний простір і виконуються
   в порядку тегів. Загубився тег або переїхав вище за свою залежність —
   екран мовчить. Тому список звіряється зі знімком.
3. **Подвійні оголошення.** Найпідступніше при розбитті: `const X` у двох
   файлах — це SyntaxError на ДРУГОМУ файлі, і він не виконується цілком.
   Ловиться склеюванням усіх глобальних скриптів в один і `node --check`.

Коли скрипт додають/прибирають СВІДОМО — оновити BASE_HTML_SCRIPTS нижче.
Важке 3D живе окремо (STL_SCRIPTS / STL_PAGES): воно підключається лише на
екранах зі справжнім STL, тому й знімок у нього свій.
"""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

TEMPLATES_DIR = Path(__file__).parent.parent / "app" / "templates"
CSS_DIR = Path(__file__).parent.parent / "app" / "static" / "css"
STATIC_JS = Path(__file__).parent.parent / "app" / "static" / "js"
BASE_HTML = Path(__file__).parent.parent / "app" / "templates" / "base.html"

# Сторонні бібліотеки — не наш код, не наша відповідальність за стиль; але
# синтаксис перевіряємо й у них, бо зіпсований vendored-файл ламає сторінку
# так само.
VENDORED = {"three-0.128.0.min.js", "STLLoader-0.128.0.js", "htmx-1.9.10.min.js"}

# Скрипти, які base.html вантажить на КОЖНУ сторінку, у порядку тегів.
# Порядок значущий: класичні скрипти з defer виконуються саме так, і пізніший
# бачить те, що оголосив попередній.
BASE_HTML_SCRIPTS = [
    # storage.js — найперший і ЄДИНИЙ без defer: анти-мигтіння в <body>
    # виконується раніше за будь-який defer, а йому теж потрібен KMStore
    # (префікс ключів localStorage). Свідома зміна від 06.09.26.
    "/static/js/storage.js",
    # Лічильник затримок стоїть першим серед defer навмисно: він має
    # підписатись на htmx-події раніше за решту скриптів, інакше проґавить
    # ранні свапи.
    "/static/js/perf.js",
    "/static/js/app.js",
    # Палітра команд (Ctrl+K) оголошує ще й спільну вартову KMKeys.isTyping —
    # її питає кожна однолітерна гаряча клавіша (J/K у тріажі, mail.js). Тому
    # стоїть вище за своїх споживачів. Свідома зміна від 06.09.26, крок 3.3.
    "/static/js/palette.js",
    "/static/js/queue.js",
    "/static/js/materialsuggest.js",
    "/static/js/mail.js",
    "/static/js/lookgear.js",
    "/static/js/widgetedit.js",
    "/static/js/handout.js",
    "/static/js/clients.js",
    "/static/js/settings.js",
    "/static/js/shift.js",
    "/static/js/feedback.js",
    "/static/js/htmx-1.9.10.min.js",
]

# Важкі 3D-ассети живуть окремо (_stl_scripts.html) і вантажаться ЛИШЕ на
# екранах зі справжнім STL (аудит 05.09.26, крок 2.10): одна three.js — 589 КБ,
# і на вході чи в налаштуваннях вона не потрібна взагалі. Порядок тут теж
# значущий: three → STLLoader → спільне ядро → його споживачі.
STL_SCRIPTS = [
    "/static/js/three-0.128.0.min.js",
    "/static/js/STLLoader-0.128.0.js",
    "/static/js/stl-render-core.js",
    "/static/js/stl-preview.js",
    "/static/js/stl-gallery.js",
]

# Екрани, які підключають 3D. Знімок: з'явився STL на новому екрані —
# додай його сюди РАЗОМ із блоком stl_scripts у шаблоні.
STL_PAGES = [
    "handout.html",
    "mail_detail.html",
    "mail_triage.html",
    "order_detail.html",
    "queue.html",
    "search.html",
]

# З них — наші, що ділять один глобальний простір. Саме їх склеюємо, щоб
# зловити подвійне оголошення після розбиття. STL-скрипти тут теж: на своїх
# екранах вони ділять той самий простір із рештою.
OUR_GLOBAL_SCRIPTS = [
    s for s in BASE_HTML_SCRIPTS + STL_SCRIPTS if Path(s).name not in VENDORED
]


def _node() -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node не знайдено — перевірку JS пропущено")
    return node


def _check_syntax(node: str, path: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [node, "--check", str(path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def _script_srcs() -> list[str]:
    """Шляхи скриптів з base.html, у порядку тегів, без ?v= кеш-бастера."""
    html = BASE_HTML.read_text(encoding="utf-8")
    head = html.split("</head>", 1)[0]
    srcs = re.findall(r'<script\s+src="([^"?]+)', head)
    return srcs


def test_every_javascript_file_parses():
    """Будь-який .js у static/js має бути синтаксично валідним."""
    node = _node()
    broken = []
    for path in sorted(STATIC_JS.glob("*.js")):
        result = _check_syntax(node, path)
        if result.returncode != 0:
            broken.append(f"{path.name}: {result.stderr.strip().splitlines()[0]}")
    assert not broken, "JS не парситься:\n" + "\n".join(broken)


def test_base_html_loads_the_expected_scripts_in_order():
    """Склад і ПОРЯДОК скриптів на кожній сторінці — зі знімка.

    Загублений тег після розбиття app.js не впаде: сторінка намалюється, а
    частина кнопок просто перестане реагувати."""
    assert _script_srcs() == BASE_HTML_SCRIPTS, (
        "Список скриптів у base.html змінився.\n"
        f"  зараз:  {_script_srcs()}\n"
        f"  знімок: {BASE_HTML_SCRIPTS}\n"
        "Якщо зміна свідома — онови BASE_HTML_SCRIPTS у цьому файлі."
    )


def test_stl_bundle_is_loaded_only_by_screens_that_show_stl():
    """Важке 3D — лише там, де є STL, і СКРІЗЬ, де він є.

    Дві тихі помилки, які це ловить:
    1. блок `stl_scripts` додали туди, де 3D немає — екран знову тягне
       ~647 КБ дарма (саме це й прибирав крок 2.10);
    2. новий екран із STL-токеном блок ЗАБУЛИ — прев'ю мовчить,
       бо THREE немає, а скрипти просто виходять без помилки.
    """
    declares = sorted(
        path.name
        # Лише екрани: партіали не розширюють base.html і блоків не мають
        # (а в самому _stl_scripts.html цей рядок є лише як підказка в коментарі).
        for path in TEMPLATES_DIR.glob("*.html")
        if not path.name.startswith("_")
        if re.search(r"\{%\s*block\s+stl_scripts\s*%\}\s*\{%\s*include", path.read_text(encoding="utf-8"))
    )
    assert declares == sorted(STL_PAGES), (
        "Набір екранів із 3D змінився." + chr(10)
        + f"  зараз:  {declares}" + chr(10)
        + f"  знімок: {sorted(STL_PAGES)}" + chr(10)
        + "Якщо зміна свідома — онови STL_PAGES у цьому файлі."
    )

    # Шаблон із токеном мусить або сам підключати 3D, або бути
    # частиною такого екрана (транзитивно через include).
    includes = {
        path.name: set(re.findall(r'\{%\s*include\s+"([^"]+)"', path.read_text(encoding="utf-8")))
        for path in TEMPLATES_DIR.glob("*.html")
    }
    covered, queue = set(), list(STL_PAGES)
    while queue:
        name = queue.pop()
        if name in covered:
            continue
        covered.add(name)
        queue.extend(includes.get(name, ()))

    orphans = sorted(
        path.name
        for path in TEMPLATES_DIR.glob("*.html")
        if "data-stl-preview-token" in path.read_text(encoding="utf-8")
        or "data-stl-gallery-token" in path.read_text(encoding="utf-8")
        if path.name not in covered
    )
    assert not orphans, (
        "Шаблони з STL-токеном, до яких не доїжджає three.js: " + str(orphans)
    )


def test_stl_partial_loads_its_scripts_in_order():
    """Порядок усередині _stl_scripts.html — також частина поведінки.

    stl-render-core.js чекає THREE під час виконання, а панель і галерея —
    window.StlRenderCore. Переставиш — прев'ю мовчки вимкнеться."""
    html = (TEMPLATES_DIR / "_stl_scripts.html").read_text(encoding="utf-8")
    # Коментар Jinja на початку теж згадує теги — беремо лише справжні.
    found = re.findall(r'<script\s+src="([^"?]+)', html)
    assert found == STL_SCRIPTS, (
        "Склад або порядок 3D-скриптів змінився." + chr(10)
        + f"  зараз:  {found}" + chr(10)
        + f"  знімок: {STL_SCRIPTS}"
    )


def test_global_scripts_have_no_duplicate_top_level_declarations(tmp_path):
    """Наші глобальні скрипти не повинні оголошувати одне ім'я двічі.

    Класичні скрипти ділять глобальний лексичний простір: `const X` у двох
    файлах — SyntaxError на другому, і він не виконується ЦІЛКОМ. Склеювання
    в один файл відтворює саме цю колізію."""
    node = _node()
    parts = []
    for src in OUR_GLOBAL_SCRIPTS:
        path = STATIC_JS / Path(src).name
        assert path.exists(), f"base.html вантажить {src}, а файлу немає"
        parts.append(f"// ── {path.name} ──\n{path.read_text(encoding='utf-8')}")
    merged = tmp_path / "merged.js"
    merged.write_text("\n".join(parts), encoding="utf-8")

    result = _check_syntax(node, merged)
    assert result.returncode == 0, (
        "Склеєні глобальні скрипти не парсяться — найімовірніше одне ім'я "
        "оголошено у двох файлах:\n" + result.stderr.strip()
    )


# Прямий доступ до localStorage повз KMStore. Дозволений рівно в storage.js —
# там він і живе.
_RAW_STORAGE = re.compile(r"localStorage\s*\.\s*(?:get|set|remove)Item")


def test_localstorage_goes_through_the_versioned_helper():
    """Ключі localStorage будує лише KMStore (storage.js), з префіксом v1.

    Літерал ключа, скопійований у сусідній файл, розходиться на першій же
    правці — і настройка оператора тихо «зникає», бо пишеться під одним
    ім'ям, а читається під іншим. Тому єдиний вхід до сховища — KMStore.set /
    .get / .remove; префікс `kuubmill:v1:` додає рівно одне місце."""
    offenders = []
    for path in sorted(STATIC_JS.glob("*.js")):
        if path.name in VENDORED or path.name == "storage.js":
            continue
        if _RAW_STORAGE.search(path.read_text(encoding="utf-8")):
            offenders.append(path.name)
    for path in sorted(TEMPLATES_DIR.rglob("*.html")):
        if _RAW_STORAGE.search(path.read_text(encoding="utf-8")):
            offenders.append(path.name)
    assert not offenders, (
        "Прямий localStorage повз KMStore (ключ лишиться без префікса "
        "kuubmill:v1: і не мігрує): " + ", ".join(offenders)
    )


# Розділи екрана «Налаштування», у порядку показу. Кожен — окремий партіал
# (Крок 5). Порядок тут і є порядком на екрані, тож він частина поведінки.
SETTINGS_SECTIONS = [
    "_settings_hub.html",  # пульт груп (12.12.26) — перший і типовий
    "_settings_state.html",
    "_settings_google.html",
    "_settings_operators.html",
    "_settings_sections.html",
    "_settings_backup.html",
    "_settings_imap.html",
    "_settings_paths.html",
    "_settings_furnace.html",
    "_settings_machines.html",
    "_settings_sum3d.html",
    # «Заготовки» прибрано 10.09.26 — окремий екран «Нові диски» (/discs).
    "_settings_handout.html",
    "_settings_workday.html",
    "_settings_queue_fx.html",
    "_settings_login_scene.html",
    "_settings_about.html",
    "_settings_mcp.html",
]

# Партіали, які більше не включаються з settings.html напряму, бо стали
# ВКЛАДКАМИ (06.09.26): їх включає розділ-господар, і саме там їх треба
# шукати, якщо розділ раптом зник з екрана.
SETTINGS_TAB_PARTIALS = {
    "_settings_sheet_backup.html": "_settings_google.html",
    "_settings_mail_download.html": "_settings_imap.html",
    "_settings_mail_disc.html": "_settings_imap.html",
    "_settings_notifications.html": "account.html",
}


def test_every_template_parses():
    """Кожен шаблон має бути валідним Jinja.

    Include резолвиться в РАНТАЙМІ, тому розбиття екрана на партіали не
    перевіряється відкриттям головного шаблону: помилка в партіалі спливе
    лише тоді, коли оператор відкриє сторінку. Тому парсимо всі окремо."""
    from jinja2 import TemplateSyntaxError

    from app.routers.deps import templates

    broken = []
    for path in sorted(TEMPLATES_DIR.glob('*.html')):
        try:
            templates.env.parse(path.read_text(encoding='utf-8'), filename=path.name)
        except TemplateSyntaxError as exc:
            broken.append(f'{path.name}:{exc.lineno}: {exc.message}')
    assert not broken, 'Шаблони не парсяться:' + chr(10) + chr(10).join(broken)


def test_settings_screen_includes_its_sections_in_order():
    """Склад і порядок розділів налаштувань — зі знімка.

    Загублений include не впаде: сторінка відкриється, просто без цілого
    розділу (напр. без IMAP), і помітять це не одразу."""
    html = (TEMPLATES_DIR / 'settings.html').read_text(encoding='utf-8')
    found = re.findall(r'\{%\s*include\s+"(_settings_[^"]+)"', html)
    assert found == SETTINGS_SECTIONS, (
        'Набір розділів у settings.html змінився.' + chr(10)
        + f'  зараз:  {found}' + chr(10)
        + f'  знімок: {SETTINGS_SECTIONS}' + chr(10)
        + 'Якщо зміна свідома — онови SETTINGS_SECTIONS у цьому файлі.'
    )


# Таблиці стилів, які base.html вантажить на кожну сторінку, У ПОРЯДКУ тегів.
# Порядок тут — це КАСКАД: base.css свідомо розібрано на суцільні шматки, а не
# по екранах, бо у файлі є правила, що перекривають попередні (коментарі
# «this rule sits after the earlier … block»). Переставити = зламати вигляд.
BASE_HTML_STYLESHEETS = [
    "/static/css/fonts.css",
    "/static/css/tokens.css",
    "/static/css/base.css",
    "/static/css/rail.css",
    "/static/css/queue_table.css",
    "/static/css/queue.css",
    "/static/css/order_detail.css",
    "/static/css/screens.css",
    "/static/css/v2a_queue.css",
    "/static/css/v2a_passport.css",
    "/static/css/v2a_mail.css",
    "/static/css/v2a_handout.css",
    "/static/css/v2a_screens.css",
    "/static/css/update_overlay.css",
    # «Спокійне оновлення» (01.10.26): лише власні класи `kload-`, кольори —
    # токени теми, тож місце в каскаді — перед темами, щоб тема могла перебити.
    "/static/css/loader.css",
    "/static/css/treatment-a.css",
    "/static/css/theme-forge.css",
    "/static/css/theme-aurora.css",
    "/static/css/icon-styles.css",
    "/static/css/element-styles.css",
    "/static/css/lookgear.css",
    "/static/css/power.css",
    "/static/css/feedback.css",
    # screen_inbox.css свідомо НЕ тут: файл вантажиться лише екраном
    # «Невідомі екрани» через extra_head у screens.html (як discs.css і
    # furnaces.css), а не на кожній сторінці застосунку.
]


def test_base_html_loads_the_expected_stylesheets_in_order():
    """Склад і ПОРЯДОК таблиць стилів — зі знімка (порядок = каскад)."""
    html = BASE_HTML.read_text(encoding='utf-8')
    head = html.split('</head>', 1)[0]
    found = re.findall(r'<link[^>]+href="([^"?]+\.css)', head)
    assert found == BASE_HTML_STYLESHEETS, (
        'Список таблиць стилів у base.html змінився.' + chr(10)
        + f'  зараз:  {found}' + chr(10)
        + f'  знімок: {BASE_HTML_STYLESHEETS}' + chr(10)
        + 'Порядок = каскад: переставляти можна лише свідомо.'
    )


def test_every_stylesheet_has_balanced_braces():
    """Дужки в кожному .css збалансовані.

    Рівно так ламається розріз великого файлу: шматок обривається всередині
    правила або @media, браузер тихо викидає решту файлу — сторінка
    відкривається, але «поїхала»."""
    broken = []
    for path in sorted(CSS_DIR.glob('*.css')):
        text = path.read_text(encoding='utf-8')
        text = re.sub(r'/\*.*?\*/', '', text, flags=re.S)
        depth = text.count('{') - text.count('}')
        if depth:
            broken.append(f'{path.name}: незакритих дужок {depth}')
    assert not broken, 'CSS з незбалансованими дужками:' + chr(10) + chr(10).join(broken)


def test_every_stylesheet_has_balanced_comments():
    """Коментарі в кожному .css відкриті й закриті парами.

    Сусідній тест на дужки спершу ВИРІЗАЄ коментарі регуляркою, тому зайвий
    `*/` для нього невидимий — а браузер на ньому спотикається і мовчки
    викидає наступне правило. Саме так 08.09.26 загубилось правило, яке
    піднімає кнопку звернень над нижньою стрічкою: файл виглядав цілим,
    дужки сходились, тест був зелений, а стиль не застосовувався.
    """
    broken = []
    for path in sorted(CSS_DIR.glob('*.css')):
        text = path.read_text(encoding='utf-8')
        i = 0
        inside = False
        while i < len(text) - 1:
            pair = text[i:i + 2]
            if inside:
                # Усередині коментаря значення має лише закриття: «/*» там —
                # звичайний текст (у tokens.css так лежить шлях «v2a/*.html»).
                if pair == '*/':
                    inside = False
                    i += 2
                    continue
            elif pair == '/*':
                inside = True
                i += 2
                continue
            elif pair == '*/':
                line = text.count(chr(10), 0, i) + 1
                broken.append(f'{path.name}:{line}: «*/» без відкритого коментаря')
                break
            i += 1
        else:
            if inside:
                broken.append(f'{path.name}: коментар не закрито до кінця файлу')
    assert not broken, 'CSS зі зламаними коментарями:' + chr(10) + chr(10).join(broken)


def test_backdrop_radar_keeps_its_motion():
    """Диск на фоні крутиться, а шкала пульсує.

    Це вже одного разу тихо померло: `@keyframes` лишились на місці, а
    оголошення `animation` прибрали — CSS валідний, тести зелені, фон
    застиглий. Власник помітив і попросив повернути. Перевіряємо саме
    оголошення, бо саме їх легко зняти «заодно»."""
    css = (CSS_DIR / 'base.css').read_text(encoding='utf-8')
    body = re.sub(r'/\*.*?\*/', '', css, flags=re.S)
    for selector, keyframe in (('.radar-spin', 'radar-spin'), ('.radar-ticks', 'radar-ticks-pulse')):
        rule = re.search(re.escape(selector) + r'\s*\{([^}]*)\}', body)
        assert rule, f'правило {selector} зникло з base.css'
        assert f'animation: {keyframe}' in rule.group(1), (
            f'{selector} більше не запускає {keyframe} — фон застиг.'
        )
    assert 'prefers-reduced-motion' in body, (
        'Зник guard prefers-reduced-motion: анімацію мусить бути видно як вимкнути.'
    )


def test_flex_value_slot_keeps_the_space_between_word_and_code():
    """«моно А3» з таблиці показувалось як «моноА3» — і виглядало як зіпсований
    синк (бойовий скрін 30.08.26, власник назвав це неприємним багом).

    Причина не в даних: .mp-v — flex-контейнер, а пробільний текстовий вузол
    між <span>моно</span> і <span>А3</span> у flex КОЛАПСУЄТЬСЯ. Дані були
    цілі, пробіл з'їдав CSS. Сторож: доки слот значення лишається flex, він
    мусить нести власний gap — бо на пробіл у розмітці покладатись не можна.
    """
    import re

    css = (STATIC_JS.parent / "css" / "update_overlay.css").read_text(encoding="utf-8")
    match = re.search(r"\.matpair \.mp-v\{(?:[^}]*)\}", css)
    assert match, "правило .matpair .mp-v зникло — перевірте, куди переїхало"
    rule = match.group(0)
    if "flex" in rule:
        assert "gap" in rule, (
            ".mp-v — flex без gap: пробіл між словом і кодом матеріалу "
            "колапсує, і «моно А3» знову стане «моноА3»"
        )


# ── Кожен шаблон, який згадує код, існує на диску ───────────────────────────
# Привід: `_settings_check_result.html` зник у коміті 33e8f37 (28.08.26), а сім
# викликів лишились. Наслідок був тихий і довгий — КОЖНА кнопка «Перевірити» в
# налаштуваннях (доступ до таблиці, вхід в IMAP, перевірка теки, вага таблиці)
# віддавала 500, HTMX нічого не вставляв, і оператор бачив кнопку, яка просто
# нічого не робить. Жоден тест цього не ловив: роути тестувались моками, а
# розмітка — прямим рендером шаблонів.
_TEMPLATE_CALL = re.compile(r'TemplateResponse\(\s*(?:request\s*,\s*)?["\']([\w./-]+\.html)["\']')
_TEMPLATE_CALL_KW = re.compile(r'TemplateResponse\(\s*\n\s*request,\s*\n\s*["\']([\w./-]+\.html)["\']')


def test_every_template_referenced_in_code_exists():
    missing: list[str] = []
    for path in (Path(__file__).parent.parent / "app").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        names = set(_TEMPLATE_CALL.findall(text)) | set(_TEMPLATE_CALL_KW.findall(text))
        for name in names:
            if not (TEMPLATES_DIR / name).exists():
                missing.append(f"{path.name} -> {name}")
    assert not missing, (
        "Код рендерить шаблони, яких немає на диску (роут упаде 500):" + chr(10)
        + chr(10).join(sorted(missing))
    )


def test_tab_partials_are_included_by_their_host():
    """Вкладка без господаря = розділ, до якого не дійти жодним шляхом.

    Партіал зник із settings.html свідомо (він тепер вкладка), але це означає,
    що єдиний вхід у нього — include у господаря. Якщо той include зникне,
    сторінка відкриється як ні в чому не бувало, просто без цілого розділу."""
    missing = []
    for partial, host in SETTINGS_TAB_PARTIALS.items():
        html = (TEMPLATES_DIR / host).read_text(encoding="utf-8")
        if f'include "{partial}"' not in html:
            missing.append(f"{partial}: немає include у {host}")
    assert not missing, chr(10).join(missing)


# ── Мережева стійкість: дедлайн запиту й сон поллів ─────────────────────────
# Привід — аудит 08.09.26. Обидві діри тихі: нічого не падає, просто застосунок
# «тримається» за мережу там, де не мусить.


def test_htmx_requests_have_a_deadline():
    """У HTMX-запиту мусить бути власний дедлайн, і провал по ньому — чутний.

    За замовчуванням htmx лишає `xhr.timeout` нулем: обірваний Wi-Fi не
    повертає керування хвилинами (чекаємо TCP-таймаут ОС), а кнопка весь цей
    час мовчить — помилки формально ще немає. З другим оператором по мережі це
    щоденна ситуація, тому дедлайн має бути заданий явно.

    Верхня межа тут не прискіпливість: 10 с уже вдесятеро більше за будь-який
    наш звичайний запит, а все, що довше ЗА ПРИРОДОЮ (перевірки звʼязку,
    скачування вкладень, знімок з обладнання), має власний виняток."""
    js = (STATIC_JS / "app.js").read_text(encoding="utf-8")

    assign = re.search(r"htmx\.config\.timeout\s*=\s*(\w+)", js)
    assert assign, (
        "app.js більше не задає htmx.config.timeout — HTMX-запит знову висить "
        "до таймауту ОС, а кнопка про це мовчить."
    )
    name = assign.group(1)
    if name.isdigit():
        value = int(name)
    else:
        const = re.search(r"const\s+" + re.escape(name) + r"\s*=\s*(\d+)", js)
        assert const, f"htmx.config.timeout = {name}, але сталої {name} у файлі немає"
        value = int(const.group(1))
    assert 1000 <= value <= 30000, (
        f"дедлайн HTMX-запиту {value} мс — поза здоровим діапазоном 1–30 с"
    )

    # Виняток для довгих роутів мусить існувати РАЗОМ із дедлайном: без нього
    # перевірка IMAP чи скачування вкладення обірветься на 10-й секунді.
    assert "HTMX_SLOW_PATHS" in js and "htmx:configRequest" in js, (
        "зник перелік довгих роутів (HTMX_SLOW_PATHS) або обробник "
        "htmx:configRequest, який його застосовує — законно довгі дії "
        "рубатиме загальний дедлайн"
    )

    # htmx кидає на дедлайн ОКРЕМУ подію — не responseError і не sendError.
    # Без обробника спрацьований дедлайн виглядає як мовчазна кнопка, тобто
    # рівно та пастка, від якої лікували тости на 5xx.
    assert 'addEventListener("htmx:timeout"' in js, (
        "немає обробника htmx:timeout — дію, зрізану дедлайном, оператор "
        "побачить як кнопку, що нічого не зробила"
    )


# Періодичні полли, яким гейт за видимістю ЗАБОРОНЕНО — з причиною.
POLLS_ALWAYS_AWAKE = {
    "handout.html": (
        "пульс видачі мусить бити саме тоді, коли вкладку сховали: оператор "
        "пішов фарбувати рядки в Google Таблиці, а синк тим часом має далі "
        "перечитувати цей день"
    ),
}


def test_periodic_polls_sleep_while_the_tab_is_hidden():
    """`every Ns` без `[!document.hidden]` — це нічна довбня по серверу.

    Залишений на ніч браузер із відкритою чергою ходить у мережеву шару і
    тримає синк теплим заради нікого — а Google-квота спільна на всіх. Гейт
    нічого не втрачає: таймер лишається живим, і перший же тік після
    повернення до вкладки перемальовує вміст.

    Свідомі винятки — у POLLS_ALWAYS_AWAKE, з причиною."""
    offenders = []
    for path in sorted(TEMPLATES_DIR.glob("*.html")):
        for trigger in re.findall(r'hx-trigger="([^"]*)"', path.read_text(encoding="utf-8")):
            if not re.search(r"\bevery\s", trigger):
                continue
            if "!document.hidden" in trigger:
                continue
            if path.name in POLLS_ALWAYS_AWAKE:
                continue
            offenders.append(f"{path.name}: {trigger}")
    assert not offenders, (
        "Періодичні полли без гейта за видимістю вкладки:" + chr(10)
        + chr(10).join(offenders) + chr(10)
        + "Додай `[!document.hidden]` до `every Ns`, а якщо полл мусить бити "
        "й у схованій вкладці — внеси його в POLLS_ALWAYS_AWAKE з причиною."
    )


def test_deliberately_awake_polls_still_exist():
    """Знімок винятків не повинен протухати мовчки.

    Виняток без полла — це або перейменований файл, або полл, який давно
    прибрали; у першому випадку сторож вище перестане його бачити, у другому
    список бреше про поведінку застосунку."""
    stale = []
    for name in POLLS_ALWAYS_AWAKE:
        path = TEMPLATES_DIR / name
        if not path.exists():
            stale.append(f"{name}: шаблону немає")
            continue
        triggers = re.findall(r'hx-trigger="([^"]*)"', path.read_text(encoding="utf-8"))
        if not any(re.search(r"\bevery\s", t) for t in triggers):
            stale.append(f"{name}: періодичного полла більше немає")
    assert not stale, (
        "POLLS_ALWAYS_AWAKE розійшовся з розміткою:" + chr(10) + chr(10).join(stale)
    )


def test_the_hidden_attribute_actually_hides():
    """`[hidden]` мусить бити `display` класів — інакше сховане ловить кліки.

    UA-стиль `[hidden] { display: none }` програє БУДЬ-ЯКОМУ авторському
    правилу з `display`, а наші панелі майже всі мають `display: flex|grid` на
    своєму класі. Тому `el.hidden = true` лишав елемент у розкладці: невидимий
    (прозорість окремою властивістю) і цілком клікабельний.

    Бойовий випадок 17.09.26, «Ранкова видача»: закрите прев'ю STL висіло над
    списком і з'їдало кліки, курсор показував «руку», рятувало лише
    перезавантаження. Перевірено в браузері на справжніх файлах: без цього
    правила `.stl-panel[hidden]` має `display:flex`, і `elementFromPoint`
    віддає панель замість рядка під нею.

    Сторож тримає дві половини: саме правило (щоб його не прибрали) і те, що
    жодне інше правило не робить `[hidden]` елемент видимим (інакше
    `!important` мовчки переміг би чийсь задум).
    """
    base = (CSS_DIR / "base.css").read_text(encoding="utf-8")
    assert re.search(
        r"\[hidden\]\s*\{[^}]*display\s*:\s*none\s*!important", base
    ), "у base.css немає глобального [hidden] { display: none !important }"

    offenders = []
    for path in sorted(CSS_DIR.glob("*.css")):
        text = re.sub(r"/\*.*?\*/", "", path.read_text(encoding="utf-8"), flags=re.S)
        for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", text, re.S):
            if "[hidden]" not in selector:
                continue
            found = re.search(r"display\s*:\s*([a-z-]+)", body)
            if found and found.group(1) != "none":
                offenders.append(f"{path.name}: {selector.strip()} → display:{found.group(1)}")
    assert not offenders, (
        "правило робить [hidden] елемент видимим — глобальний [hidden] його "
        "переб'є:" + chr(10) + chr(10).join(offenders)
    )


def test_narrow_rail_threshold_matches_in_both_places():
    """Поріг автозгортання рейки живе у ДВОХ файлах — і мусить збігатись.

    `app.js` слухає `resize` і згортає рейку на вузькому вікні, а інлайновий
    анти-мигтючий скрипт у `base.html` робить те саме ДО першого кадру. Різні
    числа означали б, що між завантаженням і першим `resize` рейка стрибає:
    сторінка малюється розгорнутою, а за мить згортається сама — і навпаки.

    Обидва місця тримають одне число (1200 на 17.09.26, підняте з 1100: на
    1150 рейка ще не згорталась, а таблиця черги вже їхала вбік).
    """
    app_js = (STATIC_JS / "app.js").read_text(encoding="utf-8")
    base = (TEMPLATES_DIR / "base.html").read_text(encoding="utf-8")

    in_js = re.search(r"const NARROW = (\d+);", app_js)
    assert in_js, "у app.js немає `const NARROW = <число>` автозгортання рейки"

    in_html = re.search(r"window\.innerWidth<=(\d+)\)\{[^}]*rail-auto", base)
    assert in_html, "анти-мигтючий скрипт у base.html більше не ставить rail-auto"

    assert in_js.group(1) == in_html.group(1), (
        "поріг рейки розійшовся: app.js "
        + in_js.group(1)
        + ", base.html "
        + in_html.group(1)
    )


def test_column_widths_follow_the_window():
    """Ширини стовпців черги мусять перераховуватись на зміну розміру вікна.

    Доти вони перераховувались ЛИШЕ на свапі `#queue-rows` (полл раз на 15 с,
    шпилька, фільтр). Оператор працює на півекрана, там збережені ширини
    стискаються до мінімумів; розгортає вікно на весь екран — і колонки
    лишаються в тих мінімумах, а перший стовпець розтягується на весь
    залишок. Таблиця виглядає «зрізаною», а перше ж клацання шпильки після
    цього читається як стрибок стовпців, хоча то просто доганяє свап
    (скарга з цеху 17.09.26).

    Друга половина тієї самої вади — масштаб, що тільки СТИСКАВ: після
    повернення на широкий екран пропорції вже нікуди було відновлювати.
    """
    js = (STATIC_JS / "queue.js").read_text(encoding="utf-8")

    assert re.search(
        r'window\.addEventListener\(\s*"resize"', js
    ), "queue.js більше не слухає resize — ширини знову застигнуть на старому розмірі вікна"

    # Друга половина: перерахунок мусить брати ЗБЕРЕЖЕНУ мапу, а не поточні
    # пікселі. Інакше одне стиснення до мінімумів на півекрана затирає
    # пропорції назавжди, і жоден resize їх уже не відновить.
    apply_body = js.split("function applySavedWidths()", 1)[1].split(chr(10) + "  }", 1)[0]
    assert "loadWidths()" in apply_body, (
        "applySavedWidths більше не читає збережену мапу — пропорції нікуди "
        "буде відновлювати"
    )
    # І множник лишається СТИСКАЮЧИМ: розтягування скасовувало б власне
    # перетягування оператора (стовпець 300px ставав 430px).
    factor = re.search(r"const factor = ([^;]+);", js)
    assert factor, "у queue.js немає множника масштабу ширин"
    assert "sum > avail" in factor.group(1), (
        "множник знову розтягує: перетягнутий стовпець розповзеться на "
        "широкому екрані"
    )
