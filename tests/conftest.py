"""Спільні фікстури тестів — одна база в памʼяті замість 48 копій.

**Навіщо.** Половина тестових файлів дослівно повторює той самий блок:

    engine = create_engine("sqlite://", poolclass=StaticPool)
    Base.metadata.create_all(engine)

Копія сама по собі не болить, поки не треба змінити ОДНУ спільну деталь
(прапорець зʼєднання, PRAGMA, спосіб реєстрації моделей) — тоді правку доводиться
рознести по 48 файлах, і один-два неминуче лишаться зі старою поведінкою. Саме так
розходяться «однакові» тести: тут працює, там ні.

**Міграція свідомо поступова.** Переписати всі 48 файлів одним махом — велика
непроглядна правка на код, який і є нашою страховкою; помилка в такій правці
робить тест зеленим і порожнім. Тому тут лише фікстури, а на них переведено
кілька найпростіших файлів як зразок. Решта живе зі своїм локальним `_db()` і
працює далі — фікстури нічого не нав'язують.

**Як перевести наступний файл** (по одному, з прогоном після кожного):

1. Прибрати локальний `_db()` / `_database()` і імпорти `create_engine`,
   `StaticPool`, `Base` (а `Session` — лише якщо більше ніде не потрібен).
2. Додати `db_session` (готова сесія) або `db_engine` (коли тест сам відкриває
   кілька сесій на ту саму базу) в аргументи тест-функції.
3. Прогнати саме цей файл. Якщо тест ловив `expire_on_commit` за замовчуванням
   (тобто СПОДІВАВСЯ, що обʼєкт після `commit()` протухне) — не переводити:
   фікстура дає `expire_on_commit=False`, як переважна більшість наявних копій.

Файл із кількома НЕЗАЛЕЖНИМИ базами в одному тесті переводити не варто — фікстура
дає рівно одну; для таких випадків є `make_memory_engine()`.
"""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.db import Base
import app.models  # noqa: F401 — імпорт реєструє ВСІ таблиці в Base.metadata


def make_memory_engine(check_same_thread: bool = False):
    """Порожня база в памʼяті зі створеною схемою.

    `StaticPool` обовʼязковий: без нього кожне нове зʼєднання до `sqlite://`
    отримує ВЛАСНУ порожню базу, і друга сесія не бачить записаного першою.

    `check_same_thread=False` типово ввімкнено, бо частина тестів ганяє синк і
    фонові воркери в окремих потоках (`test_handout_routes`,
    `test_sheet_write_safety`), а sqlite інакше кидає «SQLite objects created in
    a thread…». Для однопотокового тесту прапорець нешкідливий — він лише знімає
    перевірку драйвера, а не додає паралелізму.
    """
    engine = create_engine(
        "sqlite://",
        poolclass=StaticPool,
        connect_args={"check_same_thread": check_same_thread},
    )
    Base.metadata.create_all(engine)
    return engine


@pytest.fixture
def db_engine():
    """Движок на порожню базу — коли тест сам вирішує, скільки сесій відкрити."""
    engine = make_memory_engine()
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def db_session(db_engine) -> Session:
    """Готова сесія до порожньої бази — типовий випадок.

    `expire_on_commit=False` повторює те, що вручну прописано в більшості
    наявних копій: інакше після кожного `commit()` звернення до поля робить
    зайвий SELECT, а обʼєкт, узятий до коміту, стає непридатним.
    """
    with Session(db_engine, expire_on_commit=False) as session:
        yield session


@pytest.fixture(autouse=True)
def _fresh_sheets_quota_counter():
    """Лічильник запитів до Sheets живе на ПРОЦЕС, а тести ганяють синк сотні
    разів. Без скидання один файл «витрачає квоту» наступному, і гальмо
    гарячої смуги (app/sheets.quota_is_tight) спрацьовує в тестах, які про
    нього нічого не знають — падіння виглядає як плаваюче й залежне від
    порядку. Скидаємо перед КОЖНИМ тестом: у бою лічильник так само починає
    з нуля при старті процесу.
    """
    from app.sheets import reset_api_call_counter, reset_google_link

    # Позначка «немає зв'язку з Google» — теж на процес: тест, що імітує
    # обрив, інакше пускав би прийняття листа в наступних тестах шляхом без
    # таблиці.
    reset_api_call_counter()
    reset_google_link()
    yield
    reset_api_call_counter()
    reset_google_link()


@pytest.fixture(autouse=True)
def _mcp_tools_run_inline(monkeypatch):
    """Важкі інструменти MCP у бою йдуть окремим процесом (`app/mcp_isolated`),
    а той відкриває СПРАВЖНЮ базу — тестової в памʼяті він не бачить. Тому в
    тестах виконання лишається в процесі; сам механізм стереже
    `tests/test_mcp_isolated.py` (там `INLINE` вимикається свідомо)."""
    from app import mcp_isolated

    monkeypatch.setattr(mcp_isolated, "INLINE", True)
    yield


@pytest.fixture(autouse=True)
def _fresh_sheet_erase_guard():
    """Стеля стирань рядків теж живе на ПРОЦЕС (app/sheet_erase_guard).
    Без скидання файл, який ганяє стирання, вичерпує вікно наступному, і той
    падає з «спрацював запобіжник» без жодного стосунку до свого предмета.
    """
    from app import sheet_erase_guard

    sheet_erase_guard.reset_for_tests()
    yield
    sheet_erase_guard.reset_for_tests()


@pytest.fixture(autouse=True)
def _fresh_absent_tab_streaks():
    """Лічильник «вкладки немає в листингу N читань поспіль» — теж на ПРОЦЕС
    (app/sheet_sync_service). Без скидання один тест «набиває» три читання
    наступному, і той архівує вкладку з першого тіку.
    """
    from app.sheet_sync_service import _reset_absent_streaks_for_tests

    _reset_absent_streaks_for_tests()
    yield
    _reset_absent_streaks_for_tests()


@pytest.fixture(autouse=True)
def _fresh_sheet_write_failures():
    """Список «не дійшло в таблицю» (app/services/sheet_stuck_writes) теж на
    ПРОЦЕС: будь-який тест збою запису наповнює його, і банер зʼявлявся б у
    рендері сторінок зовсім іншого файлу."""
    from app.services import sheet_stuck_writes

    sheet_stuck_writes.reset()
    yield
    sheet_stuck_writes.reset()


@pytest.fixture(autouse=True)
def _fresh_license_cache():
    """Кеш дійсної ліцензії гейта (app/license) — на ПРОЦЕС: без скидання тест,
    що активував ключ, пропускав би крізь гейт наступний тест без ключа."""
    from app import license as license_module

    license_module.reset_status_cache()
    yield
    license_module.reset_status_cache()


@pytest.fixture(autouse=True)
def _fresh_login_ip_limiter():
    """Лічильник входу за IP — на ПРОЦЕС, а тести логіняться з того самого
    «IP»: без скидання один файл з одруківками блокував би вхід наступному."""
    from app.services.attempt_limit import login_ip_limiter

    login_ip_limiter.clear()
    yield
    login_ip_limiter.clear()


@pytest.fixture(autouse=True)
def _fresh_log_throttle():
    """Глушник повторів у лозі (app/log_throttle) теж на ПРОЦЕС: без скидання
    тест, який перевіряє попередження, не побачить його через те, що інший
    файл уже «витратив» годинне вікно.
    """
    from app import log_throttle

    log_throttle.reset_for_tests()
    yield
    log_throttle.reset_for_tests()


@pytest.fixture(autouse=True)
def _mail_auto_backfill_recorded(monkeypatch):
    """Ввімкнене «Авто» докачує листи відправника У ФОНІ, з IMAP-входом на
    кожен (app/services/mail_auto_backfill). У тестах фон НЕ запускається, а
    записується: інакше перемикач у будь-якому тесті пішов би в мережу з
    чужого потоку. Тести самого докачування кличуть `_backfill` напряму або
    читають записане тут (`mail_auto_backfill.recorded`)."""
    from app.services import mail_auto_backfill

    recorded: list = []
    monkeypatch.setattr(mail_auto_backfill, "_submit", lambda fn, *args: recorded.append(args))
    monkeypatch.setattr(mail_auto_backfill, "recorded", recorded, raising=False)
    yield


@pytest.fixture(autouse=True)
def _material_guard_no_sum3d_thread(monkeypatch):
    """Сторож матеріалу читає журнали Sum3D фоновим потоком через справжній
    `SessionLocal` і теки Windows. У тестах — вимкнено; `test_material_guard`
    вмикає його сам, із власним журналом."""
    from app.services import material_guard

    monkeypatch.setattr(material_guard, "SUM3D_SOURCE", False)
    monkeypatch.setattr(material_guard, "REFRESH_IN_BACKGROUND", False)


@pytest.fixture(autouse=True)
def _mail_accept_background_inline(monkeypatch):
    """Прийняття листа переносить його в папку скриньки У ФОНІ і памʼятає
    вкладку дня хвилину (app/services/mail_accept). У тестах фон виконується
    на місці: більшість баз тут `StaticPool` без `check_same_thread=False`, і
    задача з іншого потоку впала б на зʼєднанні, а тест перевіряв би стан до
    переносу. Тести самого фону повертають справжній пул. Кеш вкладки — на
    ПРОЦЕС, тож скидається, як і решта таких лічильників. Так само на місці
    йдуть звернення прийняття до таблиці (`_run_warm`)."""
    from app.services import mail_accept

    monkeypatch.setattr(mail_accept, "_submit_folder_move", lambda fn, *args: fn(*args))
    # Вкладка й рядок-нотатка — на потоці запису; у тестах на місці, з сесією тесту.
    monkeypatch.setattr(mail_accept, "_run_warm", lambda db, fn, *args: fn(db, *args))
    mail_accept._found_tab.worksheet = None
    mail_accept.reset_tab_cache()
    yield
    mail_accept.reset_tab_cache()


@pytest.fixture(autouse=True)
def _no_real_tools_sheet(monkeypatch):
    """Таблиця «Фрез» — СПРАВЖНЯ за замовчуванням (`tool_import.DEFAULT_SHEET_ID`),
    а `sheets.get_client` без ключів у базі бере файл сервісного акаунта з диска.
    Запис типово ввімкнений (0.21.189), тож тест спостерігача 09.12.26 дописав
    рядок у робочу таблицю цеху. Тести, яким потрібна таблиця, передають власну
    підробку (`open_sheet=` / `fetch=`); решта — падає тут, а не пише в цех."""
    from app.services import tool_import, tool_sheet

    def refuse(*args, **kwargs):
        raise RuntimeError("тест не відкриває справжню таблицю «Фрез»")

    monkeypatch.setattr(tool_sheet, "_open", refuse)
    monkeypatch.setattr(tool_import, "_fetch", refuse)
    yield


@pytest.fixture(autouse=True)
def _screen_inbox_in_tmp(tmp_path, monkeypatch):
    """Скринька невідомих екранів пише PNG на ДИСК і памʼятає екрани на ПРОЦЕС.

    Дві біди в одному місці, тому й фікстура одна.

    **Пише в репозиторій.** `app/services/screen_inbox.root()` бере теку з
    модульного імені `DATA_DIR` (`from app.config import DATA_DIR`), тобто в
    тесті без підміни кадр лягає в `D:\\KuubDesk\\screen_puzzles\\…`. Свій root
    підміняли лише `test_screen_inbox.py` і `test_screens_routes.py`, а
    `screen_inbox.note(...)` кличуть `furnace.poll_target` і
    `machines.poll_target` — тобто будь-який сусідній файл про опитування тихо
    засівав робоче дерево справжніми ключами пристроїв із dev-бази
    (`screen_puzzles/furnace/192.168.1.76/*.png` після повного прогону). Тека в
    gitignore, тож `git status` цього НЕ показував.

    **І тече станом між файлами.** `_known` / `_touched` / `_evicted` живуть на
    процес: ключ пристрою, засвічений одним файлом, робить той самий екран
    «уже відомим» для наступного — і тест, який чекає рядка у скриньці, бачить
    порожньо. Падіння тоді залежить від порядку файлів, а не від коду.

    `app.config.DATA_DIR` — НЕ та мішень: модуль тримає власне імʼя, і підміна
    конфіга тут мовчазний no-op. Тому одразу ж перевіряємо, що `root()` справді
    приїхав у tmp_path: перенос коду не має права зробити цю фікстуру порожньою.

    Файли, які ставлять СВІЙ root (`monkeypatch.setattr(screen_inbox, "root",
    …)`), від цього не страждають — їхня підміна лягає пізніше й виграє.
    """
    from app.services import screen_inbox

    monkeypatch.setattr(screen_inbox, "DATA_DIR", tmp_path)
    assert tmp_path in screen_inbox.root().parents, (
        "патч DATA_DIR не влучив у screen_inbox.root() — кадри поїдуть у репозиторій"
    )
    screen_inbox.reset_state_for_tests()
    yield
    screen_inbox.reset_state_for_tests()


@pytest.fixture
def weekday_clock(monkeypatch):
    """Пін годинника на БУДНІЙ день — для тестів, що самі будують назву вкладки.

    Цех працює в суботу й неділю, а вкладок за вихідні в таблиці немає: роботи
    цих днів пишуть у вкладку п'ятниці (CLAUDE.md §4). Тому в застосунку
    розійшлись дві речі: `business_today()` — справжня робоча ДАТА (годинник,
    retention), а `business_tab_today()` — вкладка, у яку цех пише зараз.

    Тест, який будує назву вкладки як `business_today().strftime("%d.%m.%y")`,
    у будень має рацію (дата й вкладка збігаються), а в суботу створює роботу
    у вкладці «12.09.26», якої в житті не існує, — і сам же питає про неї чергу,
    що дивиться на п'ятницю. 12.09.26 так падало 23 тести в шести файлах при
    ПРАВИЛЬНІЙ поведінці застосунку, а ворота CI гоняють `pytest` — тобто дві
    доби на тиждень реліз був заблокований тестами, не кодом.

    Фікстура не чіпає `app/` взагалі: вона лише ставить годинник на будній день,
    у якому припущення тесту знову правдиве. Зсув мінімальний (субота → п'ятниця,
    неділя → п'ятниця), час доби зберігається — межа робочого дня 07:30 лишається
    такою ж, як у справжньому прогоні.
    """
    from app import business_day
    from timepin import weekday_moment

    pinned = weekday_moment()
    monkeypatch.setattr(business_day, "business_now", lambda: pinned)
    return pinned


def run_route(result):
    """Викликати роут, не знаючи, синхронний він чи асинхронний.

    Тести кличуть обробники напряму, а не через HTTP-клієнт (httpx у venv
    немає). Раніше вони робили `asyncio.run(route(...))` — і це прив'язувало
    ТЕСТ до того, чи оголошений роут як `async def`. Коли аудит 08.09.26 зняв
    `async` з чотирьох роутів видачі (вони блокували event loop, бо не мали
    жодного `await`, зате ходили по мережевій шарі), одинадцять тестів
    попадали з «a coroutine was expected» — при повністю правильній правці.

    Обгортка прибирає цю крихкість: `run_route(route(...))` працює однаково для
    обох видів, і майбутня зміна асинхронності роута більше не тягне за собою
    правку тестів.
    """
    import asyncio
    import inspect

    if inspect.iscoroutine(result):
        return asyncio.run(result)
    return result
