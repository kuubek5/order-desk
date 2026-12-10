from datetime import date, datetime
from typing import Optional

from sqlalchemy import (
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(100), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    # Лічильник «покоління» сесій. Зміна пароля збільшує його, і кожна
    # раніше видана сесія перестає діяти: інакше вкрадена або просто забута
    # на чужому екрані сесія переживала зміну пароля, тобто саму дію, якою
    # її й намагались обірвати (ревʼю 07.09.26, K.8).
    session_epoch: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    full_name: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    role: Mapped[str] = mapped_column(String(50), default="оператор")
    # The 1-2 letter initial the operator writes in the sheet's "Прорахував"
    # column (М/Х) to mark who calculated a work in Sum3D (Р=Рома, К=Костя,
    # СТ=Стас…). Filled by the portal automatically when this operator enters a
    # Sum3D ID, so the sheet keeps its existing human convention. Unique across
    # operators (enforced in the settings route); NULL until an admin assigns it.
    sheet_initial: Mapped[Optional[str]] = mapped_column(String(2), nullable=True)
    # Візуальні налаштування оператора (кабінет /account): тема інтерфейсу
    # ("forge" = Amber Forge, ДЕФОЛТ; "teal" = бірюзовий канон; "aurora" =
    # опційна «Аврора», вмикається лише вручну) і стиль іконок
    # ("" = канон, "thin"/"duo"/"bold"/"neon"). Рендеряться сервер-сайд
    # атрибутами на <html> у base.html — тому підуть за оператором на будь-який
    # браузер цього ПК, а не житимуть у localStorage конкретного профілю.
    # Порожній рядок (стара БД, до зміни дефолту) резолвиться як "forge" у
    # ui_prefs — тому бурштинова стає стандартом і для наявних акаунтів.
    ui_theme: Mapped[str] = mapped_column(String(20), default="forge", server_default="forge")
    ui_icon_style: Mapped[str] = mapped_column(String(20), default="", server_default="")
    # Решта візуального набору з галереї «графічний фонд»: трактування кнопок,
    # індикатор очікування і форма чіпів. Порожній рядок скрізь = канон, тобто
    # рівно те, що бачить оператор, який нічого не міняв.
    ui_button_style: Mapped[str] = mapped_column(String(20), default="", server_default="")
    ui_loader_style: Mapped[str] = mapped_column(String(20), default="", server_default="")
    ui_chip_style: Mapped[str] = mapped_column(String(20), default="", server_default="")
    # Віджет верстатів (03.09.26): фоновий арт бічної секції і вигляд стрічки
    # «назва + %» над чергою. Порожній рядок = дефолт, обраний власником
    # («Пил на сталі» / «Сегменти»); решта варіантів з галереї — вибір
    # оператора в кабінеті; "none" / "off" — без арту / без стрічки.
    ui_machine_art: Mapped[str] = mapped_column(String(20), default="", server_default="")
    ui_machine_strip: Mapped[str] = mapped_column(String(20), default="", server_default="")
    # Картки на екрані «Верстати» (04.09.26): "" = «Портрет верстата»
    # (дефолт власника), "frame" = живий кадр RemiCORE у плитці, як було.
    ui_machine_card: Mapped[str] = mapped_column(String(20), default="", server_default="")
    # Вигляд списку листів на екрані тріажу (шестерня над списком). Усе в
    # пікселях, 0 = «як було»: вертикальний відступ рядка, ширина панелі
    # списку і крок, яким оператор ці два значення підкручує. Тримається тут,
    # а не в localStorage, з тієї ж причини, що й решта візуального набору:
    # налаштування їде за оператором на будь-який браузер цього ПК і
    # повертається при наступному вході. Застосовується сервер-сайд на
    # <main class="mailv2">, тому список не мигає канонним виглядом.
    mail_row_pad: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    mail_list_width: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    mail_ui_step: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # Вигляд екрана пошти (28.09.26, MAIL_V1_BRIEF.md етап 2): "" — класика
    # (доведений V1), "conversation" — «Лист як розмова» (A), "focus" —
    # «Лист ↔ заявка» (C). Обидва нові вигляди міняють РОЗТАШУВАННЯ, не
    # можливості — увесь чекліст §3 брифу лишається доступним у кожному.
    mail_view: Mapped[str] = mapped_column(String(20), default="", server_default="")
    # Док черги внизу екрана пошти (07.10.26, MAIL_LAB_DOCK_BRIEF.md, варіант
    # A): що показує дзеркало «Прийняте з пошти». "" — лише прийняте з пошти
    # (як було), "lab" — плюс лабораторія, "all" — уся вкладка дня. Фільтр
    # готовності для лаби/табличних рядків (READY_FILTERS; "" = can_take) і
    # висота доку в px (0 = як було). Усе на акаунті, як решта шестерні.
    mail_dock_scope: Mapped[str] = mapped_column(String(20), default="", server_default="")
    mail_dock_ready: Mapped[str] = mapped_column(String(20), default="", server_default="")
    mail_dock_height: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # Те саме для черги. Щільність і вигляд колонки «Матеріал / Колір» жили в
    # localStorage — тобто гинули при зміні браузера й не їхали за оператором.
    # Переїхали сюди ЄДИНИМ джерелом: два місця для одного значення рано чи
    # пізно розійшлись би. Ширини стовпців свідомо лишились локальними — вони
    # прив'язані до конкретного монітора, а не до людини.
    queue_density: Mapped[str] = mapped_column(String(20), default="", server_default="")
    queue_row_pad: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    queue_mat_style: Mapped[str] = mapped_column(String(20), default="", server_default="")
    queue_ui_step: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # Розкладка екрана видачі: "" — список як був, "nav" — список плюс вузький
    # покажчик дня збоку. Теж на акаунті, а не в localStorage: вибір їде за
    # оператором і повертається при наступному вході.
    handout_layout: Mapped[str] = mapped_column(String(20), default="", server_default="")
    # Як читати список видачі: "" — картками по клієнтах (типово),
    # "sheet" — суцільним списком у порядку рядків таблиці. Другий режим
    # потрібен, коли оператор іде таблицею згори вниз і мусить бачити той
    # самий порядок, що й вона (прохання власника 07.09.26).
    handout_flow: Mapped[str] = mapped_column(String(20), default="", server_default="")
    # Порядок віджетів черги (режим редагування в шестерні вигляду,
    # 04.09.26): секції правої панелі за ключами data-sec і смуга
    # верстатів за id рядків. Порожньо = порядок за замовчуванням.
    # Тут, а не в localStorage, бо порядок мусить пережити полл: сервер
    # малює `style="order:N"`, клієнт лише зберігає новий порядок.
    queue_side_order: Mapped[str] = mapped_column(String(200), default="", server_default="")
    queue_strip_order: Mapped[str] = mapped_column(String(300), default="", server_default="")
    # Які показники стрічки навантаження показувати (шестерня вигляду,
    # 05.09.26): CSV із crm/pc/ram. Порожньо = стрічку вимкнено цілком.
    # server_default — усі три, щоб наявні акаунти нічого не втратили.
    queue_load_metrics: Mapped[str] = mapped_column(
        String(20), default="crm,pc,ram", server_default="crm,pc,ram"
    )
    # Які віджети черги СХОВАНО (шестерня вигляду, 10.09.26): CSV із
    # machines/sisma (шапка) і side-<секція> (бокова панель). Зберігаємо саме
    # сховані, а не показані: порожньо = усе видно, тож наявні акаунти й новий
    # віджет, доданий пізніше, нічого не втрачають.
    queue_hidden_widgets: Mapped[str] = mapped_column(String(120), default="", server_default="")
    # Фон порожньої черги (шестерня вигляду, 28.10.26): "" = «за темою»,
    # ключ кадру або "none". Набір і правила — app/services/queue_empty_bg.py.
    queue_empty_bg: Mapped[str] = mapped_column(String(20), default="", server_default="")
    # Чіп «на погодженні» (28.10.26, HOLD_FILTER_BRIEF.md): сховати роботи, на
    # які технік чекає погодження лікаря. Два НЕЗАЛЕЖНІ перемикачі — черга і
    # док пошти; за замовчуванням вимкнено (видно все).
    queue_hide_hold: Mapped[bool] = mapped_column(default=False, server_default="0")
    mail_dock_hide_hold: Mapped[bool] = mapped_column(default=False, server_default="0")
    # Памʼять акаунта (власник 14.11.26: «фільтр збивається … щоб при повторній
    # авторизації все зберігалось»). `mail_fam` — останній вибір родин матеріалу
    # у «Вхідних» (`fam` у /mail; порожньо = «Усі»). `ui_store` — JSON дрібних
    # налаштувань вигляду, які раніше жили лише в браузері (KMStore): рейка,
    # бокові панелі, ширини стовпців, STL-перегляд… Перелік дозволених ключів —
    # `app/services/account_store.py`.
    mail_fam: Mapped[str] = mapped_column(String(120), default="", server_default="")
    ui_store: Mapped[str] = mapped_column(Text, default="", server_default="")
    # Сторож матеріалу (власник 18.11.26, MATERIAL_GUARD_BRIEF.md, міграція 0103):
    # червона картка «замовлено ≠ фрезерується» і окремо «лист ≠ вписане
    # оператором». Кожному оператору окремо, за замовчуванням вимкнено. Вигляд:
    # "" — банер над чергою (A), "card" — картка-порівняння (B).
    material_guard: Mapped[bool] = mapped_column(default=False, server_default="0")
    material_guard_letter: Mapped[bool] = mapped_column(default=False, server_default="0")
    material_guard_view: Mapped[str] = mapped_column(String(20), default="", server_default="")
    # Доступ до сторожа, яким керує адмін (власник 20.11.26, міграція 0104):
    # "" — на вибір оператора (як було), "deny" — заборонено (ні перемикачів,
    # ні карток), "force" — завжди увімкнено (основна перевірка, оператор не
    # вимкне). Тлумачення — лише `material_guard.disc_layer_on/letter_layer_on`.
    material_guard_access: Mapped[str] = mapped_column(String(10), default="", server_default="")
    # «Піч без зв'язку під час спікання» (власник 20.11.26, міграція 0105):
    # власний перемикач і доступ від адміна — те саме правило
    # (`app/services/feature_access.py`).
    furnace_power_alert: Mapped[bool] = mapped_column(default=False, server_default="0")
    furnace_power_access: Mapped[str] = mapped_column(String(10), default="", server_default="")
    # Кнопка «Написати нам» (власник 20.11.26, міграція 0106): власний
    # перемикач — за замовчуванням УВІМКНЕНО (кнопка була в усіх), доступ від
    # адміна — те саме правило `feature_access`.
    feedback_beacon: Mapped[bool] = mapped_column(default=True, server_default="1")
    feedback_access: Mapped[str] = mapped_column(String(10), default="", server_default="")
    # НЕ ВИКОРИСТОВУЮТЬСЯ (власник 12.10.26 прибрав вікна «Що нового» і ранкового
    # привітання): колонки лишено, щоб не робити міграцію (0087/0088).
    seen_whats_new: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    seen_hello_day: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    is_active: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False), server_default=func.now()
    )


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[int] = mapped_column(primary_key=True)
    source: Mapped[str] = mapped_column(String(50))
    # index: «Статистика» фільтрує період списком вкладок (`sheet_tab IN (...)`,
    # app/services/stats_data.py) — без індексу кожен графік = повний перебір.
    sheet_tab: Mapped[Optional[str]] = mapped_column(String(50), nullable=True, index=True)
    row_number: Mapped[Optional[int]] = mapped_column(nullable=True)
    work_order_no: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    job_code: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    quantity: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    material_color: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    kind: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    due_time: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    technician_name: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    cam_comment: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Скільки опаків у цій роботі. Опак тарифікується окремо, але власної
    # колонки в таблиці не має — його пишуть у коментар для CAM («2 opaq»).
    # Тут той самий факт лежить ЧИСЛОМ, щоб його можна було підсумувати, не
    # розбираючи текст щоразу заново (app/services/opak.py). NULL = у рядку
    # про опак не сказано нічого; 0 = сказано, що опаку немає.
    opak_units: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    sum3d_id: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    # Sum3D ID, який оператор ввів у черзі, а запис у таблицю НЕ підтвердився
    # (рядок не звірено, мережа, квота). Поки значення тут дорівнює sum3d_id:
    # синк не стирає sum3d_id порожньою колонкою L, фоновий повтор дописує його
    # в таблицю, рядок черги показує «не в таблиці». Без цього порожня L —
    # тобто наш недійшлий запис — стирала ID при наступному синку мовчки
    # (10.09.26: одна з трьох робіт «не записалась»). NULL — розбіжності нема.
    sum3d_pending: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    calculated_raw: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    milled_raw: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    last_milled_date: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    mill_count: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    client_name: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    # Resolved material category (app/material_classifier.py maps the free-text
    # material_color onto the Material catalog). NULL = unresolved, surfaced for
    # an operator to classify; never guessed.
    material_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("materials.id"), nullable=True, index=True
    )
    # index: за статусом фільтрують два найгарячіші екрани — Черга (незавершені)
    # і Видача (невидані). Без індексу кожен такий запит = повний перебір
    # `orders`, а таблиця росте на ~92 рядки за КОЖЕН робочий день і не
    # чиститься (архів зберігає все, див. §14 «Retention»).
    status: Mapped[str] = mapped_column(String(100), default="нове", index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False), server_default=func.now(), onupdate=func.now()
    )
    # A technician corrected this row in the sheet after we imported it. The
    # corrected row looks identical on screen, so without this the operator can
    # mill the version they read minutes ago — scrap that costs money. NULL =
    # nothing to flag; a timestamp plus a short human list of what changed
    # ("колір, шлях") drives the queue's change badge. Cleared only when the
    # operator dismisses it, never on a timer. `updated_at` cannot stand in:
    # it also moves on our own Sum3D/status write-backs.
    sheet_changed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=False), nullable=True
    )
    sheet_changed_fields: Mapped[Optional[str]] = mapped_column(
        String(400), nullable=True
    )
    # Archive marker. NULL = active (lives in the working queue while its
    # sheet-tab date is within the retention window). Set to a timestamp when
    # the order should leave the working space but be KEPT for the archive: it
    # vanished from Google (a whole tab or a single row removed — the lab
    # deletes old tabs to free space, which must never lose our copy) OR it was
    # explicitly archived. The order is never hard-deleted; archived rows stay
    # searchable on the Archive screen. Ageing out of the window is derived from
    # the tab date, so it needs no write here — only early removal sets this.
    archived_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=False), nullable=True, index=True
    )
    # The triage letter this order was accepted from (source == "email" only).
    # One letter can spawn SEVERAL orders — a client sends multiple colours in
    # one email and the operator accepts them in batches (partial accept), each
    # batch its own order. NULL for sheet-sourced orders.
    source_email_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("email_messages.id"), nullable=True, index=True
    )
    # Auto-accepted (no operator review) — future auto-list feature stamps this
    # so the history/badge can say so. NULL/False = accepted through the wizard.
    auto_accepted: Mapped[bool] = mapped_column(default=False)
    # ЗВІДКИ взялось «видано». Досі два різні за надійністю факти виглядали
    # однаково, і саме через це збій 01.09.26 лишався невидимим:
    #   "portal" — оператор натиснув «Видати», є запис в історії з іменем;
    #   "sheet"  — виведено зі ЗНИКЛОЇ заливки в таблиці. Здогад: заливка
    #              читається за номером рядка, а видалення рядка вище зсуває
    #              все нижче, і чужий колір опиняється навпроти чужої роботи.
    # Екран видачі показує ці два стани по-різному, тож хибне «видано» тепер
    # видно одразу, а не через дзвінок клієнта.
    issued_source: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    # Оператор ухвалив рішення про видачу вручну — синк більше не чіпає її
    # статус. Без цього зняття галочки не пережило б наступний синк: у таблиці
    # заливки як не було, так і немає, і «видано» повернулось би само.
    issue_locked: Mapped[bool] = mapped_column(default=False)
    # Скільки одиниць роботи вже знайдено в лотку, коли знайдені НЕ ВСІ.
    # Рядок таблиці несе кілька коронок («3 од.»), а пічки їх розкладають по
    # різних закладках — тож нормальна ранкова ситуація «двох знайшов, третьої
    # ще немає» досі не мала де записатись: галочка була все-або-нічого, і
    # оператор або тримав залишок у голові, або відмічав роботу закритою
    # наперед (прохання власника 15.09.26).
    #
    # None = ніхто нічого не рахував (звичайний стан), число = частково.
    # Повнота лишається за СТАТУСОМ, а не за цим полем: воно тільки для
    # проміжку. Синя заливка в таблиці при частковості НЕ знімається — вона
    # сигнал видачі для всієї лабораторії (§2), і зняти її з ненайденою
    # коронкою означає сказати логістам «робота закрита».
    found_units: Mapped[Optional[int]] = mapped_column(nullable=True)
    # Заливку рядка, яку портал ЗБИРАВСЯ поставити, а запис у таблицю не
    # пройшов (мережа, квота, рядок не звірено): "blue" = вернути синє,
    # "clear" = зняти. Поки значення тут стоїть, фоновий повтор домальовує його
    # в таблицю, а рядок видачі показує «заливка ще не в таблиці». NULL —
    # таблиця й портал згодні.
    #
    # Навіщо окреме поле, а не висновок зі статусу: статус — рішення оператора,
    # заливка — його ДЗЕРКАЛО в таблиці, і саме дзеркало може відстати. Доти
    # збій був НІМИЙ (лише рядок у лог-файлі): оператор ставив галочку
    # «знайдено», у CRM робота ставала виданою, а в таблиці лишалось синє — і
    # вся лабораторія, яка читає видачу саме по синьому, бачила «не видано».
    fill_pending: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    # Поштова робота чекає СВІЙ рядок-нотатку в таблиці (місцевий час, коли
    # почала чекати). Ставиться при прийнятті листа, знімається, щойно робота
    # отримала `row_number`: записом нотатки, повтором
    # (`app/services/mail_row_retry.py`) або синком, що впізнав рядок, чия
    # відповідь на запис загубилась (`sync._relink_moved_rows`). Без позначки
    # збій нотатки лишав роботу без рядка назавжди, а загублена відповідь —
    # давала дубль (MULTICALC_SAFETY_BRIEF.md п.1, 05.10.26).
    sheet_row_pending: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=False), nullable=True
    )
    # «Рядка в таблиці немає» (місцевий час, коли синк це встановив). Ставить
    # синк (`sync._note_rowless_works`), коли ключ клієнтської/поштової роботи
    # не трапляється в ЦІЛКОМ прочитаній вкладці (або її рядок зведено з іншою
    # роботою) `ROWLESS_PASSES` проходів поспіль; знімає — щойно рядок знову
    # знайдено. Поки стоїть, фоновий повтор заливки/Sum3D цю роботу не
    # молотить, а банер «не дійшло» пропонує людині вирішити
    # (`sheet_row_actions`). Синк такої роботи сам НЕ архівує (22.10.26, #6472).
    sheet_row_lost_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=False), nullable=True
    )
    # ТОЧНА тека видачі для ПОШТОВОЇ роботи (source == "email"). Прийняття листа
    # САМЕ переносить файли в export/<клієнт>/<партія>/<матеріал> і знає цю теку
    # точно — тож видача бере STL прямо звідси, БЕЗ нечіткого збігу за іменем
    # (`entries_for_material`). Розвʼязує «клієнт має кілька робіт того самого
    # кольору → під рядком чужа тека або жодної»: у кожної поштової роботи свій
    # прямий шлях. REL-шлях від кореня export (`<клієнт>/<партія>/<матеріал>`),
    # НЕ повний UNC — переживе зміну кореня; резолвиться проти поточного кореня
    # при рендері. Оператор перейменував теку → шлях не існує → видача тихо падає
    # на нечіткий збіг (бита тека не показується). NULL — робота без прямого
    # шляху (лаба, вписаний клієнт, листи до появи поля). Реверсу поля не треба:
    # un-accept видаляє саму роботу (app/routers/mail.py::_unaccept_email).
    export_folder_path: Mapped[Optional[str]] = mapped_column(
        String(500), nullable=True
    )
    # Висота конструкції з STL теки роботи, мм ДО усадки (ідея №29, власник
    # 03.11.26; app/services/stl_height.py): найвищий повернутий STL exocad.
    # Чіп черги множить її на усадку родини матеріалу. NULL — не міряли,
    # немає повернутих STL або тека спільна з роботою іншої родини.
    # `stl_height_sig` — відбиток файлів, з яких міряли («» — міряли, нічого):
    # той самий відбиток → повторно не міряємо.
    stl_height_mm: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    stl_height_sig: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    # Два моменти для «Статистики» (STATS_BRIEF.md §3, етап 0) — київський
    # місцевий час без пояса, ставиться ЯВНО (без server_default: на SQLite він
    # пише UTC). NULL = «момент невідомий», і це чесніше за хибний час.
    #
    # row_seen_at — коли рядок зʼявився в таблиці. Ставить ЛИШЕ звичайний тік
    # синку, що створив роботу з рядка ПОТОЧНОЇ вкладки (`sync_tab(...,
    # stamp_row_seen=True)`), і ручне додавання (рядок пишемо ми самі, зараз).
    # Імпорт історії, перший імпорт на новій базі, воскресіння з архіву,
    # перевикористаний рядок (`sync._reset_order_for_new_work`) — NULL:
    # `created_at` там бреше (усі рядки вкладки 30.06 мають 17.08 10:01).
    # Пошта — NULL: момент надходження там `EmailMessage.received_at`.
    row_seen_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=False), nullable=True
    )
    # job_code_at — коли «Номер роботи» (шлях техніка = «технік здав») ВПЕРШЕ
    # став непорожнім у роботи, що вже була в базі без нього. Народилась зі
    # шляхом — NULL («наряд і шлях разом»); шлях стерли й вписали знову — час
    # лишається першим; рядок віддали іншій роботі — NULL.
    job_code_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=False), nullable=True
    )

    # Складений індекс під головний запит Видачі: «невидані роботи цього
    # клієнта». Порядок колонок НЕ довільний — спершу `client_name` (рівність,
    # відсікає майже все), потім `status`. Зворотний порядок sqlite не
    # використав би для вибірки по клієнту, а окремий індекс на `status`
    # (вище) тут не рятує: значень статусу одиниці, тож сам по собі він
    # відсіює мало.
    __table_args__ = (
        Index("ix_orders_client_name_status", "client_name", "status"),
    )

    status_events: Mapped[list["StatusEvent"]] = relationship(
        "StatusEvent", back_populates="order", cascade="all, delete-orphan"
    )
    comments: Mapped[list["Comment"]] = relationship(
        "Comment", back_populates="order", cascade="all, delete-orphan"
    )
    rework_records: Mapped[list["ReworkRecord"]] = relationship(
        "ReworkRecord", back_populates="order", cascade="all, delete-orphan"
    )
    material: Mapped[Optional["Material"]] = relationship("Material")
    # Листи, зведені в цю роботу одним рядком (Конвеєр, `mail_merge`). Порожньо
    # для всіх робіт, крім зведених. Каскад — бо робота без них не має сенсу, а
    # FK на orders не дав би видалити роботу при відкаті останнього листа.
    email_links: Mapped[list["OrderEmail"]] = relationship(
        "OrderEmail", back_populates="order", cascade="all, delete-orphan"
    )

    @property
    def active_rework(self) -> Optional["ReworkRecord"]:
        """The order's current rework, or None. Reworks are sheet-sourced and
        upserted one-per-order (see app/sync.py::_sync_rework), so the latest by
        created_at is the live one. Drives the queue rework badge and routes the
        Sum3D-ID write to the redo column instead of the main one."""
        if not self.rework_records:
            return None
        return max(self.rework_records, key=lambda r: r.created_at or datetime.min)


class StatusEvent(Base):
    __tablename__ = "status_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    operator_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    status: Mapped[str] = mapped_column(String(100))
    actor: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False), server_default=func.now()
    )

    order: Mapped["Order"] = relationship("Order", back_populates="status_events")
    operator: Mapped[Optional["User"]] = relationship("User")


class ActionLog(Base):
    """One row per state-CHANGING operator action — the shared backbone for both
    "Скасувати" (undo the last action) and the laconic action journal.

    ``field``/``old_value``/``new_value`` let undo restore the previous state
    (write the old value back to DB + sheet); ``note`` is the pre-rendered
    one-line human summary the journal shows ("Sum3D → 12-01-45"). ``undone_at``
    is stamped when the action is reverted, so it shows as undone and can't be
    undone twice. Read-only actions (open folder, copy path) are NOT logged —
    only things that changed data. order_id is nullable so an action on an
    already-deleted order still keeps its journal line."""
    __tablename__ = "action_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("orders.id"), index=True, nullable=True
    )
    operator_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id"), nullable=True, index=True
    )
    action_type: Mapped[str] = mapped_column(String(50), index=True)
    field: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    old_value: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    new_value: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Локальний час, БЕЗ server_default=func.now(): на SQLite func.now() пише
    # UTC, і /journal показував кожну дію на 3 години в минулому. Це екран, за
    # яким розбирають брак і чия це провина, тож час тут і є змістом — та сама
    # причина, з якої від server_default відмовились у ShiftNote.
    # Наявні рядки лишаються в UTC: разова міграція нижче їх не чіпає свідомо,
    # бо зсув невідомий для машин в інших зонах.
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False), default=datetime.now, index=True
    )
    undone_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=False), nullable=True
    )

    order: Mapped[Optional["Order"]] = relationship("Order")
    operator: Mapped[Optional["User"]] = relationship("User")


class Comment(Base):
    __tablename__ = "comments"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    source: Mapped[str] = mapped_column(String(50))
    author: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    text: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False), server_default=func.now()
    )
    synced_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=False), nullable=True
    )

    order: Mapped["Order"] = relationship("Order", back_populates="comments")


class ReworkRecord(Base):
    __tablename__ = "rework_records"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    occurrence: Mapped[Optional[int]] = mapped_column(nullable=True)
    blame: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    blame_quantity: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    redo_quantity: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    cam_comment: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    sum3d_id: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    calculated_raw: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    milled_raw: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False), server_default=func.now()
    )

    order: Mapped["Order"] = relationship("Order", back_populates="rework_records")


class ClientNameAlias(Base):
    __tablename__ = "client_name_aliases"

    id: Mapped[int] = mapped_column(primary_key=True)
    sheet_name: Mapped[str] = mapped_column(String(200), index=True)
    export_folder_name: Mapped[str] = mapped_column(String(200))
    confirmed: Mapped[bool] = mapped_column(default=False)
    confirmed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=False), nullable=True
    )


class Material(Base):
    """A material category in the catalog (Цирконій / ПММА / СЛМ / Титан, plus
    a non-production "Не матеріал" bucket). Categories are stable; the raw
    spellings that resolve to them live in MaterialAlias. is_production=False
    keeps stage/part rows out of material production statistics."""

    __tablename__ = "materials"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    is_production: Mapped[bool] = mapped_column(default=True)
    sort_order: Mapped[int] = mapped_column(default=100)

    aliases: Mapped[list["MaterialAlias"]] = relationship(
        "MaterialAlias", back_populates="material", cascade="all, delete-orphan"
    )


class MaterialAlias(Base):
    """One raw-text rule mapping the free-text colour column onto a Material.

    match_type: "token" (exact whitespace token — for numeric colour codes and
    `ti`, which must not match as a substring) or "contains" (substring). New
    rows accumulate as operators classify previously-unresolved colours, so the
    classifier asks less over time — same idea as ClientNameAlias for handout."""

    __tablename__ = "material_aliases"

    id: Mapped[int] = mapped_column(primary_key=True)
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id"), index=True)
    pattern: Mapped[str] = mapped_column(String(200), index=True)
    match_type: Mapped[str] = mapped_column(String(20), default="contains")
    confirmed: Mapped[bool] = mapped_column(default=True)

    material: Mapped["Material"] = relationship("Material", back_populates="aliases")


class MaterialShortcut(Base):
    """A typing shortcut expanding to a canonical material spelling, e.g.
    `мл` → `mono`. DATA, not code: the admin adds/edits these on the material
    library screen (owner decision 15.09.26). Only the material WORD is
    shortened — the colour is typed as-is, so 15 rows cover 150 material+colour
    combinations. `key` is the fold-for-match form of `shortcut` (see
    material_classifier.match_key) and carries the uniqueness constraint: a
    shortcut must be unambiguous or Tab can't safely expand it."""

    __tablename__ = "material_shortcuts"

    id: Mapped[int] = mapped_column(primary_key=True)
    shortcut: Mapped[str] = mapped_column(String(50))
    key: Mapped[str] = mapped_column(String(50), unique=True, index=True)
    expansion: Mapped[str] = mapped_column(String(100))


class Client(Base):
    """A client profile the operator maintains directly (contact info, notes).

    Deliberately NOT linked to Order via a foreign key. Order.client_name
    stays free text, populated by three independent write paths (sheet
    import, mail-order accept, sheet-side manual entry) that already work in
    production. A Client's orders are found at read time by fuzzy-matching
    canonical_name against Order.client_name (see app/client_profile.py),
    not by a stored client_id — see that module's docstring for the reasoning.
    """

    __tablename__ = "clients"

    id: Mapped[int] = mapped_column(primary_key=True)
    canonical_name: Mapped[str] = mapped_column(String(200))
    phone: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    email: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False), server_default=func.now()
    )


class ClientFactDecision(Base):
    """Рішення людини про факт із листів клієнта: закріпити або прибрати значення.

    Самі факти не зберігаються, бо щоразу витягуються з листів (`client_insights`). Прибране
    пам'ятається за значенням, інакше наступний лист повернув би той самий чужий номер.
    """

    __tablename__ = "client_fact_decisions"
    __table_args__ = (UniqueConstraint("client_id", "kind", "value_key", name="uq_client_fact_decision"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id"), index=True)
    kind: Mapped[str] = mapped_column(String(20))
    value_key: Mapped[str] = mapped_column(String(300))
    state: Mapped[str] = mapped_column(String(10))
    decided_by: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    decided_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=False), nullable=True)


class ClientMerge(Base):
    """Рішення власника по парі схожих імен клієнтів: злити (`merge`) чи «не
    дублі» (`skip`). НЕ те саме, що ClientNameAlias (та мапить ім'я → теку в
    export). Тут — зведення різних написань ОДНОГО клієнта до канону: у
    підказках і на екрані клієнтів варіант показується як канон. Видачу свідомо
    НЕ чіпає (там ім'я = фізичне групування коронок, рішення власника 16.09.26).

    Пара ідентифікується парою нормалізованих ключів (`a_key` < `b_key`), тож
    одне рішення на пару й «не дублі» не вертається. Для `merge` `variant_*` —
    написання, що програло, `canonical_name` — обране власником головне."""

    __tablename__ = "client_merges"

    id: Mapped[int] = mapped_column(primary_key=True)
    a_key: Mapped[str] = mapped_column(String(200), index=True)
    b_key: Mapped[str] = mapped_column(String(200), index=True)
    kind: Mapped[str] = mapped_column(String(10))  # "merge" | "skip"
    variant_key: Mapped[str] = mapped_column(String(200), default="")
    variant_name: Mapped[str] = mapped_column(String(200), default="")
    canonical_name: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False), server_default=func.now()
    )

    __table_args__ = (UniqueConstraint("a_key", "b_key", name="uq_client_merge_pair"),)


class WhatsWrongMute(Base):
    """Глушник на ВІДОМУ причину в розділі «Що не так».

    Навіщо. Значок тривоги, що горить постійно з причини, яку вже знають
    (у 350i Loader несправна мережева карта — власник, 17.09.26), за тиждень
    перестають читати, і справжня аварія тоне серед щоденного шуму. Той самий
    аргумент, що в докстрінгу `_sync_silence`: хибна тривога на екрані тривог
    гірша за відсутню.

    Глушиться саме ПАРА «пристрій + причина» (`Problem.key`), а не пристрій:
    інша причина на тому ж верстаті пройде й засвітиться. Строк обовʼязковий:
    вічний глушник — це той самий сліпий екран, тільки тихий.
    """

    __tablename__ = "whats_wrong_mutes"

    id: Mapped[int] = mapped_column(primary_key=True)
    # `Problem.key` — «machine_192.168.1.85_silent», «sync_…».
    key: Mapped[str] = mapped_column(String(200), unique=True, index=True)
    # Заголовок на момент глушіння — щоб у переліку було видно, що саме стихло,
    # навіть коли подія давно випала з вікна й тексту вже нема звідки взяти.
    title: Mapped[str] = mapped_column(String(300), default="")
    # Чому заглушено, словами людини: «міняємо мережеву карту».
    note: Mapped[str] = mapped_column(String(300), default="")
    # Локальний час, не UTC (CLAUDE.md §14: SQLite із server_default пише UTC).
    until: Mapped[datetime] = mapped_column(DateTime(timezone=False))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=False))
    created_by: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )


class FolderMerge(Base):
    """Рішення власника по парі схожих ТЕК в export: одна це папка одного клієнта
    («Ніколаєв» і «Іван Ніколаєв») чи «не дублі». На відміну від ClientMerge (то
    імена в черзі), тут — фізичні теки на диску. Видача читає теки однієї групи
    РАЗОМ, тож розсипана по двох теках робота знову збирається в одного клієнта.
    Канону не треба — це просто «ці теки = один клієнт»; групи складаються
    транзитивно (A-B, B-C → {A,B,C}). Файли на диску не рухаємо."""

    __tablename__ = "folder_merges"

    id: Mapped[int] = mapped_column(primary_key=True)
    a_key: Mapped[str] = mapped_column(String(200), index=True)
    b_key: Mapped[str] = mapped_column(String(200), index=True)
    kind: Mapped[str] = mapped_column(String(10))  # "merge" | "skip"
    a_name: Mapped[str] = mapped_column(String(200), default="")
    b_name: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False), server_default=func.now()
    )

    __table_args__ = (UniqueConstraint("a_key", "b_key", name="uq_folder_merge_pair"),)


class SyncLog(Base):
    __tablename__ = "sync_logs"

    id: Mapped[int] = mapped_column(primary_key=True)
    direction: Mapped[str] = mapped_column(String(50))
    sheet_tab: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    status: Mapped[str] = mapped_column(String(50))
    message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False), server_default=func.now()
    )
    # Слід стертого рядка таблиці — даними, а не всередині тексту `message`:
    # з нього росте кнопка «Відновити рядок» у «Журналі синку». `erased_values`
    # — JSON-масив значень A:K на мить до стирання.
    erased_row: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    erased_values: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    erased_restored_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=False), nullable=True
    )


class AppSetting(Base):
    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value_encrypted: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False), server_default=func.now(), onupdate=func.now()
    )


class EmailMessage(Base):
    __tablename__ = "email_messages"

    # Унікальність — ПАРА (uid, uid_validity), а не сам uid: IMAP UID
    # унікальний лише в межах поточного UIDVALIDITY теки. Якщо провайдер
    # перестворить скриньку, нумерація почнеться спочатку, і старий рядок з
    # тим самим uid видав би НОВИЙ лист за «вже імпортований» — лист зник би
    # мовчки (CLAUDE.md, екран 2: лист зникати не може).
    __table_args__ = (
        Index("ix_email_messages_uid_validity", "uid", "uid_validity", unique=True),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    uid: Mapped[str] = mapped_column(String(100), index=True)
    # UIDVALIDITY теки на момент імпорту рядка. Порожній рядок = namespace
    # невідомий (рядки, створені до появи колонки); перший синк після оновлення
    # проставляє їм поточне значення, див. app/mail_reader.fetch_new_emails.
    uid_validity: Mapped[str] = mapped_column(
        String(50), default="", server_default="", nullable=False
    )
    from_address: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    # Показне ім'я відправника з заголовка From ("Юрій Струбицький"), окремо від
    # самої адреси. imap-tools дає його як from_values.name; ми його раніше
    # викидали, лишаючи оператору лише адресу, коли класифікатор не вгадав
    # клієнта. Список тріажу показує його головним написом — як ukr.net, за яким
    # оператор звик обробляти пошту. NULL для листів, імпортованих до появи поля,
    # і для листів без показного імені в заголовку (тоді падаємо на здогад/адресу).
    from_name: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    # Папка скриньки, куди оператор ПЕРЕМІСТИВ лист вручну після того, як робота
    # пішла в цех («Скачано-просчитано» тощо — назва в налаштуваннях). NULL =
    # лист лишається в Inbox. Ми моніторимо лише Inbox, тож переміщений лист
    # синк більше не перечитує, але рядок у базі лишається — це поле показує
    # операторові, що лист уже прибрано зі скриньки, й ховає кнопку переміщення.
    mailbox_folder: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    # КОЛИ лист потрапив у папку «оброблено» (accept / кнопка / синк). Вкладка
    # «Оброблено» показує лише ПОТОЧНИЙ робочий день (власник 24.09.26: «ті, що
    # сьогодні обробляв, — тільки вони»), інакше вона нескінченно росла б. Час
    # локальний (як seen_at), НЕ UTC; знімається разом із mailbox_folder, коли
    # лист повертають у Вхідні. NULL для листів, перенесених до появи поля — вони
    # просто не показуються в «Оброблено» за сьогодні (не сьогоднішні), але лишень
    # фізично в папці й у базі.
    mailbox_moved_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=False), nullable=True
    )
    # Заголовок Message-ID листа — унікальний і НЕ міняється при переміщенні між
    # папками (на відміну від UID). Потрібен, щоб повернути перенесений лист у
    # Inbox: UID у папці інший, а після повернення в Inbox — ще інший, тож
    # знаходимо лист саме за Message-ID. NULL для листів, імпортованих до появи
    # поля (їх повернути не можна — кнопка «у вхідні» тоді ховається).
    message_id: Mapped[Optional[str]] = mapped_column(String(400), nullable=True, index=True)
    # Лист ПОКИНУВ Вхідні пошти (переклали в будь-яку папку АБО видалили — усі:
    # адміни, логісти, оператори чистять скриньку напряму). CRM «Нові з пошти»
    # мусить дзеркалити Вхідні, тож такий лист виходить із черги тріажу й живе у
    # вкладці «Покинули Вхідні». Ставиться синком, коли рядок «нове» більше не
    # видно у ПОВНІЙ вибірці Вхідних (не за Message-ID — щоб ловити й старі листи
    # без нього); знімається, якщо лист знову зʼявився у Вхідних (самовиправно).
    # Ширше за mailbox_folder: те — конкретна папка через кнопку/скан, це — факт
    # «зник зі скриньки», хоч куди й хоч ким (рішення власника 24.09.26).
    inbox_gone_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=False), nullable=True, index=True
    )
    # Оператор СВІДОМО повернув лист із «Покинули Вхідні» у Вхідні (25.09.26).
    # Синк мітить «покинув» кожен лист «нове», старший за вікно синку (30 днів),
    # не питаючи скриньку, — без цієї позначки повернутий старий лист злітав би
    # назад за 2 хвилини. Гілку «за віком» `_reconcile_inbox_gone` такий лист
    # оминає; гілка «зник із повної вибірки» (доведена відсутність) — ні.
    inbox_returned_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=False), nullable=True
    )
    # Прийнятий лист повернули у Вхідні ПРЯМО В ПОШТІ (власник 30.09.26:
    # помилково перенесли, переробка, дописати файли). Показується у «Вхідних»
    # з позначкою «повернуто · прийнято»; робота, файли й рядок таблиці не
    # чіпаються — вирішує оператор. Ставить синк на поверненні (відхилений
    # натомість стає «нове»), знімає повторне прийняття. Предикат «лист у
    # Вхідних» — app/mail_inbox.py, не копіювати.
    reopened_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=False), nullable=True
    )
    # «На уточненні» (власник 25.09.26): лист на паузі — клієнт надіслав дубль,
    # не надіслав файлів чи не вказав матеріал; адміністратори дзвонять
    # замовнику, відповідь приходить окремим листом, іноді через пів дня. Лише
    # стан CRM — скринька ukr.net НЕ змінюється. Такий лист виходить з
    # «Вхідних» (і з усіх лічильників нових) у свою вкладку; «↩ У Вхідні»
    # знімає позначку. Час — київський наївний, як mailbox_moved_at.
    hold_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=False), nullable=True, index=True
    )
    # Ключ причини (mail_hold.HOLD_REASONS) і вільний текст для «інше…».
    hold_reason: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    hold_note: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    # Хто поставив на паузу — імʼя оператора, як StatusEvent.actor.
    hold_by: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    subject: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    body_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    received_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=False), nullable=True)
    client_name_guess: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    material_color_guess: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    kind_guess: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    quantity_guess: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    # Best-effort hint from app.mail_parser.guess_service_type: "3d_print" if
    # the message looks like it's about 3D printing (a service this lab does
    # NOT offer) rather than milling, else None. Purely advisory for the
    # triage screen — never used to hide a message (CLAUDE.md screen 2).
    service_type_guess: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    status: Mapped[str] = mapped_column(String(50), default="нове")
    # Two-phase IMAP fetch (app.mail_reader.fetch_new_emails): "pending" means
    # the row exists (headers only, phase 1) but body/attachments have not
    # been downloaded yet; "ready" means phase 2 finished (successfully, even
    # if the message genuinely has zero attachments). Never a third "failed"
    # state — a failed phase-2 attempt is simply left/reset to "pending" so
    # the next sync run (2 min later, or manual) retries automatically.
    attachments_status: Mapped[str] = mapped_column(String(20), default="pending")
    order_id: Mapped[Optional[int]] = mapped_column(ForeignKey("orders.id"), nullable=True)
    # NULL = no operator has opened this letter's triage card yet → the row is
    # highlighted as "unread by me" in the "Нові з пошти" list. Stamped the
    # first time any operator opens the detail panel (GET /mail/{id}). Shared,
    # not per-user (max two operators — a single seen flag is enough).
    seen_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=False), nullable=True)
    # JSON list of download-link refs (file_id/url) already pulled from the body
    # (or found already on disk). Lets «Файли + STL» count only links STILL to
    # download, so the "ще N за посиланням" warning clears once all are fetched.
    handled_link_refs: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Mail filtering (screen 2's «Відфільтровані» tab): a matched MailFilterRule
    # stamps its category + id here. The letter is NEVER deleted or hidden for
    # good — status stays "нове", it just moves to the filtered tab and one
    # click (unfilter) brings it back. NULL = not filtered, shown in the queue.
    filter_category: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    filter_rule_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("mail_filter_rules.id"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), server_default=func.now())

    attachments: Mapped[list["Attachment"]] = relationship(
        "Attachment", back_populates="email_message", cascade="all, delete-orphan"
    )


class MailFilterRule(Base):
    """One triage-filter rule: keyword-in-text or sender-substring → category.

    Matching letters are routed to the «Відфільтровані» tab instead of the main
    triage list — categorised, never deleted (CLAUDE.md screen 2: a silently
    missing letter is unacceptable). `enabled=False` rules don't match; a
    disabled SENDER rule doubles as "operator declined the suggestion for this
    sender" so the suggest-banner doesn't nag again (see web.py reject flow).
    """

    __tablename__ = "mail_filter_rules"

    id: Mapped[int] = mapped_column(primary_key=True)
    # "keyword" (substring of subject+body, case-insensitive) or
    # "sender" (substring of from_address, case-insensitive — an address or a
    # whole domain like "@buh.example.com").
    kind: Mapped[str] = mapped_column(String(20))
    pattern: Mapped[str] = mapped_column(String(300))
    # Free-text category shown as the badge/reason: "3D-друк", "бухгалтерія",
    # "спам", … — no fixed enum, the admin names their own buckets.
    category: Mapped[str] = mapped_column(String(100))
    enabled: Mapped[bool] = mapped_column(default=True)
    # How many letters this rule has filtered — visibility into what a rule
    # actually does, and the evidence for keeping/removing it.
    hits: Mapped[int] = mapped_column(default=0)
    created_by: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False), server_default=func.now()
    )


class MailFilterCategory(Base):
    """Editable list of filter categories (the buckets on «Відфільтровані»).

    Seeded with the four defaults (3D-друк, бухгалтерія, спам, інше) by
    migration 0010; admins add/rename/delete their own on the settings screen.
    Renaming cascades into existing rules and stamped letters (web.py); deleting
    is refused while any rule still uses the name — stamped letters keep the old
    string as history, they never block.
    """

    __tablename__ = "mail_filter_categories"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False), server_default=func.now()
    )


class ClientSenderMemory(Base):
    """«Памʼять відправника»: what the operator did the LAST time a letter came
    from this sender — which client name they typed and which export folder the
    files landed in. Deterministic recurring-client identification for the
    accept wizard (the sender address is the one signal a client repeats
    reliably; names/subjects drift). See app/sender_memory.py.

    sender_key = lower-cased from_address, plus "|<original sender>" when the
    letter was forwarded (one forwarder relays many clients — the quoted From:
    in the body disambiguates). Upserted on every accept, so the memory keeps
    following the operator's latest correction.
    """

    __tablename__ = "client_sender_memory"

    id: Mapped[int] = mapped_column(primary_key=True)
    sender_key: Mapped[str] = mapped_column(String(400), unique=True, index=True)
    client_name: Mapped[str] = mapped_column(String(200))
    export_folder: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    orders_count: Mapped[int] = mapped_column(default=1)
    # Trusted sender: their letters are auto-accepted on arrival (files moved to
    # export, order created, no operator step) — but ONLY when the guardrails
    # pass (single confident material, no files-behind-link). Operator toggles
    # this per sender on the «Авто-прийняття» screen. Default False.
    auto_accept: Mapped[bool] = mapped_column(default=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=False))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False), server_default=func.now()
    )


class MaterialGuardAck(Base):
    """«Погоджено» на червоній картці сторожа матеріалу (міграція 0103).

    `order_id` — погоджено одну роботу (клієнт передумав по телефону);
    `disc_key` без `order_id` — погоджено ВЕСЬ диск (невірно названий диск,
    власник 18.11.26: Monolith «A4» x05 насправді A3.5). `layer`: "disc" —
    замовлено ↔ фрезерується, "letter" — лист ↔ вписане оператором."""

    __tablename__ = "material_guard_acks"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[Optional[int]] = mapped_column(ForeignKey("orders.id"), nullable=True, index=True)
    disc_key: Mapped[Optional[str]] = mapped_column(String(160), nullable=True, index=True)
    layer: Mapped[str] = mapped_column(String(10), default="disc", server_default="disc")
    operator_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    # Локальний час, як у ActionLog (без server_default — на SQLite там UTC).
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), default=datetime.now)


class SelectionRecord(Base):
    """Журнал підбору (власник 22.11.26, міграція 0107): що картка запропонувала
    при прийнятті листа — матеріал, диск-кандидати з вільним місцем, висота — і
    що вибрав оператор; фактичний диск і висоту з програми верстата дописує
    добовий прохід (`selection_journal.resolve_actual`). Для аналізу алгоритму
    підбору (`kmill_selection_journal`). Назв STL і тексту листа тут немає.

    `order_id`/`email_id` — без зовнішнього ключа свідомо: відкат прийняття
    видаляє роботу, і посилання не має цьому заважати."""

    __tablename__ = "selection_records"

    id: Mapped[int] = mapped_column(primary_key=True)
    # Локальний час, як у ActionLog (без server_default — на SQLite там UTC).
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), default=datetime.now, index=True)
    user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    email_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    order_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    # "card" — прийнято з картки листа; "conveyor" — мультипрорахунок.
    mode: Mapped[str] = mapped_column(String(12), default="card", server_default="card")
    # Листи одного прийняття Конвеєра мають спільний ключ.
    batch_key: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    guess: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    suggested_material: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    chosen_material: Mapped[str] = mapped_column(String(80), default="", server_default="")
    quantity: Mapped[str] = mapped_column(String(16), default="", server_default="")
    client_name: Mapped[Optional[str]] = mapped_column(String(160), nullable=True)
    # Показана підказка диска (JSON) або None — не показувалась / не зафіксовано.
    hint_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    hint_material: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    actual_disc: Mapped[Optional[str]] = mapped_column(String(160), nullable=True)
    actual_height: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    actual_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=False), nullable=True)
    # Чому диска немає: «без Sum3D», «програми не знайдено»… (лише для звіту).
    actual_note: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)


class Attachment(Base):
    __tablename__ = "attachments"

    id: Mapped[int] = mapped_column(primary_key=True)
    email_message_id: Mapped[int] = mapped_column(ForeignKey("email_messages.id"), index=True)
    # Which order (partial-accept batch) moved this file into export. NULL = the
    # file is still unclaimed (in the mail spool), i.e. the letter has more to
    # accept. Set on accept, cleared on restore.
    order_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("orders.id"), nullable=True, index=True
    )
    # Auto-moved into export ahead of acceptance (trusted-sender auto-download).
    # True = the file already lives in export (not the spool), so the manual
    # accept must NOT move it again — only stamp order_id. Cleared on restore.
    filename: Mapped[str] = mapped_column(String(300))
    saved_path: Mapped[str] = mapped_column(String(500))
    size_bytes: Mapped[Optional[int]] = mapped_column(nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), server_default=func.now())
    # Назва архіву, з якого файл розпаковано (міграція 0102, 18.11.26): клієнт
    # буває пише матеріал і колір лише в ній, а рядок архіву після розпакування
    # видаляється. Читає `mail_letter_signals.archive_names`.
    archive_name: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)

    email_message: Mapped["EmailMessage"] = relationship("EmailMessage", back_populates="attachments")


class OrderEmail(Base):
    """Внесок одного листа у ЗВЕДЕНУ роботу (Конвеєр, власник 05.10.26).

    Кілька листів одного клієнта з одним кольором, що лягли в одну теку з тим
    самим Sum3D, стають ОДНІЄЮ роботою й одним рядком у таблиці з сумою
    кількості (`app/services/mail_merge.py`). Рядок тут — на КОЖЕН лист групи,
    головний теж: відкат одного листа віднімає саме його внесок і не чіпає
    роботу інших листів. Без цього запасний `EmailMessage.order_id` у відкаті
    вів би другий лист на спільну роботу й видалив би її разом з усіма.

    Для незведених робіт рядків тут немає — їх код іде старою дорогою.
    """

    __tablename__ = "order_emails"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    email_message_id: Mapped[int] = mapped_column(ForeignKey("email_messages.id"), index=True)
    quantity: Mapped[int] = mapped_column(Integer, default=0)
    opak_units: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # Локальний час: серверний дефолт func.now() на SQLite пише UTC (§14).
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), default=datetime.now)

    order: Mapped["Order"] = relationship("Order", back_populates="email_links")


class ShiftNote(Base):
    """Одна записка передачі зміни (екран «Зміна»).

    Нічний оператор іде о ~05:00, наступний приходить о ~08:00 — три години,
    коли в цеху нікого. Печі, стан верстатів і «цю не запускай» зараз
    передаються СМС-ками; ця таблиця — їхня заміна.

    Час тут — зміст, а не метадані («піч №2 відкрити о 9:00»), тому жодне поле
    НЕ має server_default=func.now(): на SQLite func.now() пише UTC, і живий
    наслідок цього вже видно на ActionLog.created_at (/journal показує зсув
    3 години). Усі мітки ставить сервісний шар через datetime.now(). Прецедент
    обов'язкової недефолтної дати — ClientSenderMemory.last_seen_at.
    """

    __tablename__ = "shift_notes"

    id: Mapped[int] = mapped_column(primary_key=True)
    # "info" — до відома (зникає з дошки після прийняття);
    # "action" — потребує дії (лишається, доки хтось не закриє).
    kind: Mapped[str] = mapped_column(String(20), index=True)
    text: Mapped[str] = mapped_column(Text)
    author_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id"), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), index=True)
    # Автор змінив текст. Редагування СКИДАЄ прийняття (див. сервіс): інакше
    # хтось «прийняв» один текст, а на дошці висить інший.
    edited_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=False), nullable=True
    )
    # Прочитано. Одне на записку, не персональний стан: перший, хто натиснув,
    # закриває для всіх.
    acknowledged_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=False), nullable=True
    )
    acknowledged_by_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id"), nullable=True, index=True
    )
    # Виконано — лише для kind="action".
    resolved_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=False), nullable=True
    )
    resolved_by_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id"), nullable=True, index=True
    )

    # Три FK на users в одній таблиці — foreign_keys обов'язковий на КОЖНОМУ.
    # Без нього SQLAlchemy не виведе умову з'єднання й упаде
    # AmbiguousForeignKeysError на конфігурації маперів, тобто на імпорті
    # app.models — уся збірка червона ще до першого тесту. Зразок ActionLog
    # (relationship("User") без уточнень) тут скопіювати НЕ можна.
    author: Mapped[Optional["User"]] = relationship("User", foreign_keys=[author_id])
    acknowledged_by: Mapped[Optional["User"]] = relationship(
        "User", foreign_keys=[acknowledged_by_id]
    )
    resolved_by: Mapped[Optional["User"]] = relationship(
        "User", foreign_keys=[resolved_by_id]
    )
    images: Mapped[list["ShiftNoteImage"]] = relationship(
        "ShiftNoteImage",
        back_populates="note",
        cascade="all, delete-orphan",
        order_by="ShiftNoteImage.id",
    )


class ShiftNoteImage(Base):
    """Скріншот, вставлений у записку зміни (Ctrl+V, файл або drag'n'drop).

    Байти лежать під SHIFT_IMAGES_PATH за розкладкою <YYYY-MM>/<note_id>/<NN><ext>:
    ім'я на диску наше, з клієнтського імені жоден байт у шлях не потрапляє
    (Windows-скріншот у буфері завжди приходить як image.png — усі вставки мали
    б однакове ім'я). filename — санітизований оригінал ЛИШЕ для показу.
    """

    __tablename__ = "shift_note_images"

    id: Mapped[int] = mapped_column(primary_key=True)
    note_id: Mapped[int] = mapped_column(
        ForeignKey("shift_notes.id", ondelete="CASCADE"), index=True
    )
    filename: Mapped[str] = mapped_column(String(300))
    saved_path: Mapped[str] = mapped_column(String(500))
    size_bytes: Mapped[Optional[int]] = mapped_column(nullable=True)
    width: Mapped[Optional[int]] = mapped_column(nullable=True)
    height: Mapped[Optional[int]] = mapped_column(nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), index=True)
    # Файл прибрано автоприбиранням за 6 місяців — рядок лишається, щоб текст
    # записки й слід «тут був скріншот» жили далі. Бекап не несе байтів файлів,
    # тому шаблон малює відсутній файл ТАК САМО, як прибраний: один
    # деградований стан, не два.
    pruned_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=False), nullable=True
    )

    note: Mapped["ShiftNote"] = relationship("ShiftNote", back_populates="images")


class OrderFocus(Base):
    """Особиста мітка «беру зараз» на роботі — робочий набір оператора.

    Навіщо: взявши кілька нарядів у роботу, оператор має не загубити, КУДИ
    вписувати Sum3D ID. На папері це робиться маркером; тут — мітка плюс
    фільтр «лише мої».

    Чому окрема таблиця, а не колонка в orders: мітка ПЕРСОНАЛЬНА. Одну роботу
    можуть тримати в наборі двоє (у зміні максимум двоє), і чужа мітка не має
    затирати мою — тому оператор входить у ключ.

    Мітка знімається сама, щойно вписано Sum3D: причина її існування зникла.
    """

    __tablename__ = "order_focus"
    __table_args__ = (
        # Подвійний клік (або дві вкладки) інакше дадуть два рядки — і
        # лічильник у бейджі почне брехати.
        UniqueConstraint("order_id", "user_id", name="uq_order_focus_order_user"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(
        ForeignKey("orders.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    # Час локальний, без server_default: на SQLite func.now() пише UTC (див.
    # ShiftNote). Тут це не зміст, але й розходження двох часових баз у сусідніх
    # таблицях нікому не потрібне.
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=False))

    order: Mapped["Order"] = relationship("Order")
    user: Mapped["User"] = relationship("User")


class SavedQueueView(Base):
    """Збережений вигляд черги — набір фільтрів оператора під власною назвою.

    Навіщо: оператор щоранку ставить той самий набір чіпів (день, джерело,
    готовність, сортування) і робить чотири-п'ять кліків до першого погляду на
    роботу. Тут набір лягає одним рядком і повертається одним кліком.

    Вигляд ПРИВАТНИЙ: `user_id` входить і в ключ, і в КОЖНУ вибірку. Чужий
    набір фільтрів у смузі був би шумом, а не підказкою — у зміні максимум
    двоє, і в кожного своя ділянка.

    Чому окрема таблиця, а не колонка в `users`: виглядів кілька, вони мають
    порядок і перейменовуються поштучно — CSV у колонці довелося б розбирати
    руками на кожній правці.

    `query` — рівно той рядок GET-параметрів, який уже розуміє черга
    (`period/ready/source/date/...`), а не власний паралельний формат: інакше
    будь-яка зміна набору фільтрів тихо ламала б збережені вигляди. Невідомий
    чи застарілий параметр відсіюється й на записі, й на читанні
    (`app/services/queue_view.py::normalize_view_query`).
    """

    __tablename__ = "saved_queue_views"
    __table_args__ = (
        # Подвійний клік або друга вкладка інакше дадуть два однойменних
        # вигляди, і оператор не відрізнить їх у смузі.
        UniqueConstraint("user_id", "name", name="uq_saved_queue_view_user_name"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(60))
    query: Mapped[str] = mapped_column(String(500), default="", server_default="")
    # Порядок пігулок у смузі. Окреме поле, а не сортування за id: смуга —
    # м'язова пам'ять, і видалення сусіда не має пересувати решту.
    position: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # Час локальний, БЕЗ server_default: на SQLite func.now() пише UTC —
    # той самий урок, що в ShiftNote і OrderFocus.
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=False))

    user: Mapped["User"] = relationship("User")


class Feedback(Base):
    """Звернення оператора: баг, ідея або питання (форма зворотного зв'язку).

    Джерело правди — тут, у базі: запис лягає ЗАВЖДИ, навіть коли Telegram
    недосяжний (у цеху TLS-проксі рве зовнішні з'єднання, див. app/sheets.py
    new_legacy_session). Пуш у Telegram — окремий, необов'язковий крок:
    telegram_sent_at лишається порожнім, доки бот не дошле, а фоновий ретрай
    добиває чергу. Тобто провал пошти НІКОЛИ не забирає з собою саме звернення.

    Час локальний, без server_default=func.now(): на SQLite func.now() пише
    UTC (той самий урок, що в ShiftNote/OrderFocus). Мітки ставить сервісний
    шар через datetime.now().
    """

    __tablename__ = "feedback"

    id: Mapped[int] = mapped_column(primary_key=True)
    # "bug" / "idea" / "question" — колір і бейдж у стрічці «Вхідні».
    kind: Mapped[str] = mapped_column(String(20), index=True)
    # "minor" / "annoying" / "blocking" — заповнюється лише в розгорнутій панелі;
    # у швидкій нотатці лишається порожнім (не питаємо).
    severity: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    text: Mapped[str] = mapped_column(Text)
    # Автоконтекст: з якого екрана й на якій версії надіслано, і хто.
    screen: Mapped[Optional[str]] = mapped_column(String(60), nullable=True)
    app_version: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    author_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id"), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), index=True)
    # "new" / "seen" / "resolved" — стан у стрічці «Вхідні». Перший, хто
    # прочитав/закрив, міняє для всіх (як ShiftNote): це спільна скринька, а не
    # персональна.
    status: Mapped[str] = mapped_column(String(20), default="new", index=True)
    seen_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=False), nullable=True
    )
    resolved_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=False), nullable=True
    )
    # Коли пуш реально долетів у Telegram. Порожнє = ще в черзі на відправку
    # (мережа лягла) або пуш вимкнено. За telegram_error видно, ЧОМУ не долетів.
    telegram_sent_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=False), nullable=True
    )
    telegram_error: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    telegram_attempts: Mapped[int] = mapped_column(default=0)

    author: Mapped[Optional["User"]] = relationship("User", foreign_keys=[author_id])
    images: Mapped[list["FeedbackImage"]] = relationship(
        "FeedbackImage",
        back_populates="feedback",
        cascade="all, delete-orphan",
        order_by="FeedbackImage.id",
    )


class FeedbackImage(Base):
    """Скріншот до звернення. Дзеркалить ShiftNoteImage: байти під
    FEEDBACK_IMAGES_PATH за розкладкою <YYYY-MM>/<feedback_id>/<NN><ext>, ім'я
    на диску наше, оригінал санітизується лише для показу. Окремий модуль-межа
    (app/feedback_images.py), а не спільний із shift — так само, як shift не
    ділиться зі stl_preview: кожна межа безпеки читається самостійно.
    """

    __tablename__ = "feedback_images"

    id: Mapped[int] = mapped_column(primary_key=True)
    feedback_id: Mapped[int] = mapped_column(
        ForeignKey("feedback.id", ondelete="CASCADE"), index=True
    )
    filename: Mapped[str] = mapped_column(String(300))
    saved_path: Mapped[str] = mapped_column(String(500))
    size_bytes: Mapped[Optional[int]] = mapped_column(nullable=True)
    width: Mapped[Optional[int]] = mapped_column(nullable=True)
    height: Mapped[Optional[int]] = mapped_column(nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), index=True)

    feedback: Mapped["Feedback"] = relationship("Feedback", back_populates="images")


class FurnaceReading(Base):
    """Один знімок табло печі: що показував екран у цю секунду.

    Пишеться НЕ на кожен кадр. Кадр знімається кожні кілька секунд (щоб
    картинка на екрані була живою), а рядок з'являється лише коли щось
    змінилось або минула хвилина — інакше одна піч давала б ~17 тис. рядків на
    добу заради даних, які не змінювались.

    Порожні temp_c / remaining_seconds — нормальний стан, а не збій: у цьому
    проєкті хибне число гірше за жодне (див. app/furnace_ocr.py). Тому поруч
    лежать raw_* — рівно те, що прочиталось із пікселів, разом зі знаками «?»
    на невпізнаних символах. За ними видно, ЧОМУ поле порожнє, і за ними ж
    донавчаються еталони цифр.

    Час локальний і без server_default=func.now(): на SQLite func.now() пише
    UTC, а тут час — це відповідь на питання «коли пекти закінчить», яку
    оператор звіряє з годинником на стіні (та сама причина, що в ShiftNote).
    """

    __tablename__ = "furnace_readings"

    id: Mapped[int] = mapped_column(primary_key=True)
    # Адреса печі, а не її назва: назву в налаштуваннях можуть перейменувати,
    # і історія показань не має від цього розсипатись.
    host: Mapped[str] = mapped_column(String(60), index=True)
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), index=True)
    # RUN / WAIT / "?" — останнє означає, що сигнали розійшлись між собою.
    status: Mapped[str] = mapped_column(String(10))
    temp_c: Mapped[Optional[int]] = mapped_column(nullable=True)
    remaining_seconds: Mapped[Optional[int]] = mapped_column(nullable=True)
    elapsed_seconds: Mapped[Optional[int]] = mapped_column(nullable=True)
    command: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    raw_temp: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    raw_remaining: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    # Кадр узагалі не знявся (піч вимкнена, мережа, пароль). Тоді решта полів
    # порожня, а рядок лишається слідом, що ми пробували і що саме сказала піч.
    error: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)


class FurnaceOutage(Base):
    """Піч перестала відповідати, коли йшло спікання (власник 20.11.26).

    Піч живиться від батареї резервного живлення, і батарея може сісти посеред
    спікання. Тоді табло мовчить так само, як при обриві мережі, тому запис —
    це «не відповідала», а не вирок «вимкнулась». Висить у CRM, доки хтось не
    натисне «Зрозуміло» (`acked_at`): після повернення світла програма печі,
    найімовірніше, обірвана, і саме тоді це треба побачити.

    Час локальний, без server_default (як у FurnaceReading)."""

    __tablename__ = "furnace_outages"
    __table_args__ = (UniqueConstraint("furnace_key", "started_at", name="uq_furnace_outage_start"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    furnace_key: Mapped[str] = mapped_column(String(80), index=True)
    furnace_name: Mapped[str] = mapped_column(String(80), default="")
    # Останній кадр, на якому піч ще відповідала й ішов RUN.
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=False))
    detected_at: Mapped[datetime] = mapped_column(DateTime(timezone=False))
    recovered_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=False), nullable=True)
    last_temp_c: Mapped[Optional[int]] = mapped_column(nullable=True)
    acked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=False), nullable=True, index=True)
    acked_by_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    # Причина (0117, 11.12.26): "" — піч мовчала (старі рядки), "alarm" —
    # червоне вікно на табло, "aborted" — цикл став посеред програми.
    reason: Mapped[str] = mapped_column(String(20), default="", server_default="")
    # Вид вікна («Ошибка») або скільки лишалось до кінця програми.
    detail: Mapped[str] = mapped_column(String(120), default="", server_default="")


class Furnace(Base):
    """Пічка спікання: назва, адреса екрана, чи стежимо за нею.

    Раніше перелік жив одним текстовим полем у налаштуваннях («Назва=адреса»
    по рядку). Це трималось, поки пічка була одна; з трьома потрібні окремі
    поля, вимикач і власний пароль — тобто рядки таблиці, а не рядки тексту.

    `enabled` — не те саме, що видалити. Пічку виводять із мережі на ремонт і
    повертають; вимкнена лишається в переліку зі своїми налаштуваннями, але не
    опитується й не показується у віджеті.

    `password_encrypted` — необов'язковий власний пароль. Порожній означає
    «спільний з налаштувань», і так буде майже завжди: пароль заводський, один
    на модель. Але дві моделі в цеху вже є, тому місце під різні паролі краще
    мати одразу, ніж переробляти таблицю потім.
    """

    __tablename__ = "furnaces"
    __table_args__ = (
        # Дві пічки на одній адресі й порту — це та сама пічка, заведена двічі.
        # Без цього вона опитувалась би двома потоками й писала подвійну історію.
        UniqueConstraint("host", "port", name="uq_furnace_host_port"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    host: Mapped[str] = mapped_column(String(60))
    port: Mapped[int] = mapped_column(default=5900)
    enabled: Mapped[bool] = mapped_column(default=True)
    password_encrypted: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    # Порядок у переліку й у віджеті задає оператор: пічки в цеху стоять у
    # відомому йому порядку, і сортування за id чи назвою його ламає.
    sort_order: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=False))
    # MAC мережевої карти печі (aa-bb-cc-dd-ee-ff): IP роутер може видати іншу,
    # MAC — ні. Записує сам `furnace_rediscover`, поки піч читається.
    mac_address: Mapped[Optional[str]] = mapped_column(String(17), nullable=True)


class Machine(Base):
    """Фрезерний верстат: назва, адреса VNC-екрана його ПК, чи стежимо.

    Той самий підхід, що з пічками (§14): системного доступу до софта
    верстата немає, але на його ПК стоїть view-only VNC — CRM читає ЕКРАН
    RemiCORE. Фаза 1 — живий кадр у CRM; Фаза 2 — OCR чисел (відсоток
    виконання, минулий час, ім'я .iso-програми) тим самим конвеєром
    еталонів, що читає табло печі.

    Колонки навмисно дзеркалять `Furnace`: обидві таблиці описують «залізо
    з екраном за VNC», і однакова форма дає переюзати сервісні патерни —
    власний пароль (порожній = спільний), `enabled` як «на ремонті, а не
    видалено», порядок від оператора.
    """

    __tablename__ = "machines"
    __table_args__ = (
        UniqueConstraint("host", "port", name="uq_machine_host_port"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    host: Mapped[str] = mapped_column(String(60))
    port: Mapped[int] = mapped_column(default=5900)
    enabled: Mapped[bool] = mapped_column(default=True)
    password_encrypted: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    # Токен HTTP-агента (Go kmill-agent). Непорожній → CRM читає кадр по HTTP
    # (GET /capture з токеном), а не через VNC. HTTP-агент бачить смугу % —
    # VNC ні (див. project_machine_agent). Порт для агента типово 8765.
    agent_token_encrypted: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    # Ручний режим збору калібрувальних кадрів. Коли True, опитування відкладає
    # кадр цього верстата за ЧАСОМ (не за відсотком), щоб зібрати матеріал для
    # навчання читача на верстаті, де відсоток ще не читається (нове покоління,
    # інша розкладка RemiCORE). Оператор вмикає на час калібрування, качає
    # кадри й вимикає. Авто-збір по відсотку (RemiCORE) працює й без цього.
    collect_calibration: Mapped[bool] = mapped_column(default=False)
    # Детальний журнал зв'язку для ЦЬОГО верстата (09.09.26, прохання власника).
    # Обрив фіксується в `machine_link_events` завжди й для всіх — це дешево і
    # має бути гарантовано. Галочка вмикає ДОРОЖЧУ частину: стук у порти на
    # кожному обриві (навіть коли ПК уже відповів відмовою і так зрозуміло, що
    # він живий), покроковий результат кожного порту з часом відповіді і
    # перелік того, як мінявся текст помилки протягом обриву. Ставиться на
    # окремий верстат, бо рветься зазвичай один, а платити зайвим стуком за
    # всі десять немає за що.
    diagnose_link: Mapped[bool] = mapped_column(default=False)
    # Портрет для картки на екрані «Верстати» (04.09.26): ключ моделі
    # (350i / 350i-loader / 250i / 250i-dry), "" = вгадати за назвою.
    # Обирається в Налаштуваннях; має старшинство над здогадом.
    portrait_model: Mapped[str] = mapped_column(String(20), default="", server_default="")
    # Чи показувати верстат на табло цеху (телевізор, /t/<token>/shop).
    # НЕ те саме, що `enabled`: той означає «на ремонті» і зупиняє опитування
    # разом з історією та обривами звʼязку. Тут інше — верстат працює, система
    # за ним стежить, але місця на телевізорі йому не треба (власник 15.09.26).
    show_on_board: Mapped[bool] = mapped_column(default=True, server_default="1")
    # ID цього ПК у RustDesk (власник 30.09.26): клік по чіпу верстата над
    # чергою відкриває `rustdesk://connection/new/<id>` на ПК, де браузер.
    # Не секрет, пароль сюди НЕ кладемо — RustDesk бере збережений сам.
    # "" = посилання немає, чіп веде на екран «Верстати», як і раніше.
    rustdesk_id: Mapped[str] = mapped_column(String(40), default="", server_default="")
    # Тека, куди Sum3D кладе `.iso` цього верстата (власник 12.11.26): у старих —
    # розшарена тека на ПК з CRM, звідки верстат забирає програму скриптом, у
    # нових — розшарена тека самого верстата. CRM її ЛИШЕ ЧИТАЄ
    # (`app/services/program_folders.py`). "" = не задано.
    program_folder: Mapped[str] = mapped_column(String(400), default="", server_default="")
    # Версія агента на ПК верстата, як він сам назвав її в `GET /status`, і коли
    # відповів востаннє (17.11.26). Пише лише `app/services/agent_versions.py`;
    # "" = ще не питали або агент не відповів жодного разу.
    agent_version: Mapped[str] = mapped_column(String(60), default="", server_default="")
    agent_version_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    # Порядок у переліку, у віджеті й на табло — задає оператор стрілками в
    # Налаштуваннях: верстати стоять у цеху у відомому йому порядку, а
    # сортування за id чи назвою його ламає.
    sort_order: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=False))


class MachineReading(Base):
    """Один знімок екрана верстата: що показував RemiCORE у цю секунду.

    Дзеркалить `FurnaceReading` навмисно: те саме «залізо з екраном за
    мережею», та сама політика запису (подія — негайно, потік — з підлогою,
    раз на хвилину «я живий»), та сама причина писати рядок навіть тоді, коли
    кадр не знявся — мовчання не відрізнити від справності.

    НАВІЩО взагалі: агент уже читає і відсоток, і назву .iso-програми з
    зашитим у неї часом запуску, але все це жило лише в памʼяті процесу і
    зникало на рестарті. Через це на питання «скільки насправді фрезерувалась
    ця робота» в системі не було відповіді: подій «у фрезеруванні» в базі нуль
    за всю історію, а колонка «Відфрезерував» у таблиці містить ініціали
    людини, а не час. Зміна `iso_name` — це межа програми, тобто справжній
    старт і кінець роботи.

    Порожні `percent` / `layer` — нормальний стан, а не збій: тут, як і на
    печах, хибне число гірше за жодне.

    Час локальний і БЕЗ серверного дефолту: на SQLite він пише за Гринвічем,
    тобто -3 години, а цей час оператор звіряє з годинником на стіні. (Літера
    в літеру назву дефолту тут не пишемо: сторож tests/test_timestamp_hygiene
    рахує згадки текстом, і цитата в докстрінгу виглядала б як нова колонка.)
    """

    __tablename__ = "machine_readings"

    id: Mapped[int] = mapped_column(primary_key=True)
    host: Mapped[str] = mapped_column(String(60), index=True)
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), index=True)
    # Відсоток виконання зі смуги RemiCORE. NULL = не прочитався.
    percent: Mapped[Optional[int]] = mapped_column(nullable=True)
    # Назва .iso-програми із заголовка вікна і витягнутий з неї Sum3D ID
    # (хвіст HH-MM-SS) — ключ до рядка черги.
    iso_name: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    sum3d_id: Mapped[Optional[str]] = mapped_column(String(100), nullable=True, index=True)
    program_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=False), nullable=True
    )
    # SLM-принтер SISMA: у нього немає ні смуги, ні .iso — зате є шар N з M.
    layer: Mapped[Optional[int]] = mapped_column(nullable=True)
    layers_total: Mapped[Optional[int]] = mapped_column(nullable=True)
    # Кадр не знявся (верстат вимкнено, мережа, токен). Решта полів порожня, а
    # рядок лишається слідом, що ми пробували і що саме сказав верстат.
    error: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)


class MachineLinkEvent(Base):
    """Один ОБРИВ зв'язку з верстатом: коли почався, коли скінчився, чому.

    Навіщо окрема таблиця, коли є `machine_readings` з полем `error`. Та
    історія — про показання, і політика запису в неї свідомо ощадна: перша
    невдача негайно, далі однакові раз на 15 хвилин. Для «скільки він
    простояв» цього досить, а для «чому воно рветься щодня о тій самій
    порі» — ні: обрив на дві хвилини не лишає ЖОДНОГО сліду між двома
    п'ятнадцятихвилинними рядками, і саме короткі обриви й невловимі.

    Тут навпаки: рядок пишеться на ПЕРЕХІД, тобто рівно двічі на обрив
    (початок і кінець), скільки б він не тривав. Мертвий за ніч верстат дає
    один рядок, а не тисячі, — і при цьому жоден обрив не губиться.

    ЧОМУ ПОЯСНЕННЯ ТУТ НЕ ЗБЕРІГАЄТЬСЯ. У рядку лежать лише факти: клас
    поломки, сирий текст, відповіді портів із часом. Людський розбір
    (`app/services/machine_link.explain`) будується при показі. Так виправлене
    формулювання лікує і вже записані обриви, а не тільки майбутні; і навпаки
    — записаний колись текст не міг би стати неправдою після зміни коду.

    Час локальний і БЕЗ серверного дефолту: той самий контракт, що в
    показаннях обладнання, — оператор звіряє його з годинником на стіні.
    """

    __tablename__ = "machine_link_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    # `MachineTarget.key` (host або host-port), як у показаннях: два верстати
    # за одним хостом на різних портах інакше злились би в одну історію.
    host: Mapped[str] = mapped_column(String(60), index=True)
    # Назва на момент обриву. Знімком, а не через FK: верстат можуть
    # перейменувати чи видалити, а історія обривів має лишитись читабельною.
    name: Mapped[str] = mapped_column(String(120), default="")
    # Остання УСПІШНА відповідь перед обривом — звідси рахується простій.
    # NULL = верстат не відповідав жодного разу з моменту запуску застосунку.
    started_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=False), nullable=True
    )
    # Коли обрив визнано (третя невдача поспіль, PROBLEM_AFTER_FAILURES).
    detected_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), index=True)
    # Коли верстат відповів знову. NULL = обрив ТРИВАЄ (або застосунок
    # перезапустили посеред нього — такий рядок лишається відкритим назавжди,
    # і це чесно: ми справді не знаємо, коли він скінчився).
    ended_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=False), nullable=True
    )
    # Сирий текст, який показала плитка. Зберігаємо як є — з нього ж потім
    # упізнається клас, якщо колись доведеться перекласифікувати старі рядки.
    error: Mapped[str] = mapped_column(String(300), default="")
    # Клас поломки (machine_link.CAUSE_*): те, за чим групують і рахують.
    cause: Mapped[str] = mapped_column(String(30), default="", index=True)
    # Відповіді портів під час стуку, JSON-список
    # [{"port": 445, "result": "refused", "ms": 14}, ...]. NULL = не стукали.
    probe_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Вирок стуку одним рядком (`reachability_note`). NULL = не стукали або
    # перевірка не сказала нічого певного.
    probe_verdict: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    # Стук завершився вже ПІСЛЯ відновлення зв'язку. Такий вирок не чіпляють
    # на плитку (він уже не правда), але викидати його шкода: у журналі він
    # лишається з міткою, бо для розбору «а що там було» це все одно доказ.
    probe_late: Mapped[bool] = mapped_column(default=False)
    # Скільки опитувань не вдалось за час обриву — груба міра його довжини,
    # незалежна від годинника (тік раз на 5 с).
    failed_polls: Mapped[int] = mapped_column(default=0)
    # Як мінявся текст помилки протягом обриву, JSON-список
    # [{"at": "HH:MM:SS", "error": "..."}]. Заповнюється лише в детальному
    # режимі (`Machine.diagnose_link`) і обрізаний: змін тексту за обрив
    # одиниці, але мертвий ПК не має права рознести таблицю.
    error_trail: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Чи був увімкнений детальний режим на цьому верстаті в момент обриву.
    # Потрібне при читанні: порожній `probe_json` означає різне залежно від
    # цього прапорця — «не стукали, бо режим вимкнено» чи «стукали, мовчить».
    deep: Mapped[bool] = mapped_column(default=False)


class CamBlank(Base):
    """Один диск-заготовка, побачений у теці CAM.

    Коли оператор створює новий диск, CAM кладе файл у
    `<корінь>/<матеріал>/<висота>/<висота>-<виробник>-<колір>-x<номер>`.
    Створення диска майже завжди означає «взяв новий з архіву», тож ці рядки
    і є замовленням для комірниці — без жодного ручного вводу.

    РЯДОК ОПИСУЄ ПРИСУТНІСТЬ, А НЕ НАЗВУ. Порядковий номер свій на кожну
    групу (матеріал + колір + висота) і після підчистки теки починається з
    малого, тобто назви ГАРАНТОВАНО повторюються. Якби ми звіряли самі назви,
    то після першої ж підчистки нові диски виглядали б як давно бачені. Тому
    тут є `first_seen_at` і `gone_at`: назва, що виникла ЗНОВУ після зникнення
    свого файлу, — це новий диск, а не старий.

    Та сама форма дає ще одне: список «взяте з часу останнього замовлення»
    береться з рядків, а не з вмісту теки, тож пізніше видалення файлу нічого
    в історії не стирає.

    Розібрані поля можуть бути порожні. Формат назви — конвенція, не примус
    («оператор — це людина»), і нерозібраний файл усе одно лишається взятим
    диском. Тихо викидати його не можна ніколи.

    Час локальний і БЕЗ серверного дефолту — з тієї ж причини, що в ShiftNote.
    """

    __tablename__ = "cam_blanks"

    id: Mapped[int] = mapped_column(primary_key=True)
    # Шлях відносно кореня теки заготовок — стабільний ключ присутності.
    rel_path: Mapped[str] = mapped_column(String(400), index=True)
    material_dir: Mapped[str] = mapped_column(String(60), default="", server_default="")
    height_dir: Mapped[str] = mapped_column(String(20), default="", server_default="")
    file_name: Mapped[str] = mapped_column(String(200), default="", server_default="")
    height: Mapped[Optional[int]] = mapped_column(nullable=True)
    brand: Mapped[Optional[str]] = mapped_column(String(60), nullable=True)
    shade: Mapped[Optional[str]] = mapped_column(String(60), nullable=True)
    serial: Mapped[Optional[int]] = mapped_column(nullable=True)
    # Висота в назві не збіглася з текою — помилка розкладання. Показуємо.
    height_mismatch: Mapped[bool] = mapped_column(default=False, server_default="0")
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), index=True)
    # Файл зник із теки: диск дороблено або теку підчистили.
    gone_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=False), nullable=True
    )
    # Коли диск потрапив у замовлення на склад. NULL = ще не замовлено.
    # Вікно рахується ВІД цієї позначки, а не від робочої доби: склад
    # закривається о 18:00, а нічна зміна далі бере диски з архіву — межа
    # 07:30 відрізала б саме її.
    #
    # Точка відліку (перше читання теки) теж має `ordered_at`, рівний
    # `first_seen_at`, але БЕЗ `order_id`: це не замовлення, а «уже лежало».
    ordered_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=False), nullable=True, index=True
    )
    # Замовлення, у якому диск пішов на склад. Скасування замовлення обнуляє
    # і це поле, і `ordered_at` — диск знову «чекає».
    order_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("cam_blank_orders.id"), nullable=True, index=True
    )


class CamBlankOrder(Base):
    """Одне замовлення дисків на склад — натискання «Надіслати на склад» або
    «Замовлено без відправки».

    Раніше окремої таблиці не було: історія виводилась із пачок `ordered_at`
    у рядках дисків. З екраном «Нові диски» (10.09.26) цього забракло: у
    замовленні є дописане від руки (фрези, полірувальні диски), є спосіб
    відправки, а скасоване замовлення ЛИШАЄТЬСЯ в історії закресленим, хоча
    його диски вже повернулись у «чекають». Жодне з цього з рядків дисків не
    виводиться.

    `text` — знімок того, що пішло на склад (рядки + дописане), `disc_count`
    і `label` — теж знімки: після скасування диски відчеплені, а запис має
    й далі казати, скільки їх було і з яких змін. У записів, перенесених
    міграцією 0060 зі старих пачок, `text` і `label` порожні — екран
    складає їх із прив'язаних дисків, а скасування фіксує знімок.

    Час локальний і без серверного дефолту — як у ShiftNote.
    """

    __tablename__ = "cam_blank_orders"

    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), index=True)
    created_by_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id"), nullable=True
    )
    # "telegram" — надіслано на склад ботом; "manual" — позначено замовленим
    # без відправки (замовили телефоном) і всі записи зі старих пачок.
    via: Mapped[str] = mapped_column(String(20), default="manual", server_default="manual")
    note: Mapped[str] = mapped_column(Text, default="", server_default="")
    text: Mapped[str] = mapped_column(Text, default="", server_default="")
    disc_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    label: Mapped[str] = mapped_column(String(120), default="", server_default="")
    cancelled_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=False), nullable=True
    )
    cancelled_by_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id"), nullable=True
    )


class ForecastSnapshot(Base):
    """Прогноз, записаний НАПЕРЕД: саме з ним звіряється факт (`stats_forecast`).

    Перерахунок заднім числом знає про минуле більше, ніж знав прогноз того ранку, і
    завжди виглядає краще. Тому записане не переписується. Час локальний і без
    серверного дефолту (§14 «Зміна»).
    """

    __tablename__ = "forecast_snapshots"
    __table_args__ = (UniqueConstraint("made_on", "target_day", "series", name="uq_forecast_snapshot"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    made_on: Mapped[date] = mapped_column(Date, index=True)
    target_day: Mapped[date] = mapped_column(Date, index=True)
    series: Mapped[str] = mapped_column(String(20))
    value: Mapped[float] = mapped_column(Float)
    low: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    high: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    model_version: Mapped[str] = mapped_column(String(40))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), default=datetime.now)


class StatsAnomalyDay(Base):
    """День, який адмін позначив нетиповим: прогноз на ньому не вчиться."""

    __tablename__ = "stats_anomaly_days"

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    marked_by: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), default=datetime.now)


class VyrobitokMonth(Base):
    """Місячні налаштування табеля «Виробіток»: курс валюти й склад зміни.

    В ODS-таблиці, яку цей екран замінює, курс і дільник були ВБИТІ у формулу
    (`×52/4`) і їх перебивали руками щомісяця. Тут це поля рядка на місяць, а
    не константи в коді (CLAUDE.md: гроші рахуються з полів, не з магічних
    чисел). Один рядок на (рік, місяць); відсутній рядок = дефолти.

    `rate_override` — ставка Zn (у.о. за одиницю цирконію), коли коефіцієнт
    місяця виходить ПОЗА довідником коефіцієнтів. CRM тоді не вгадує ставку, а
    показує попередження й бере її звідси (рішення власника 05.09.26).
    Зберігаємо рядком, а не числом, щоб зберегти кому-роздільник, як його ввів
    оператор, і не тягнути float у гроші.
    """

    __tablename__ = "vyrobitok_months"
    __table_args__ = (
        UniqueConstraint("year", "month", name="uq_vyrobitok_month"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    year: Mapped[int] = mapped_column(Integer, index=True)
    month: Mapped[int] = mapped_column(Integer)  # 1..12
    # Курс валюти в гривні. Рядок (див. rate_override) — «52» або «51,5».
    kurs: Mapped[str] = mapped_column(String(20), default="52", server_default="52")
    # Скільки операторів у зміні ділять одиниці. Опаки НЕ діляться — додаються
    # персонально після ділення, тому вони тут ні до чого.
    people_count: Mapped[int] = mapped_column(Integer, default=5, server_default="5")
    rate_override: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False), server_default=func.now(), onupdate=func.now()
    )


class VyrobitokCell(Base):
    """Одна клітинка табеля «Виробіток»: (день, колонка) → число.

    Дві причини, чому власне сховище, а не рахунок наживо з `orders`:

    1. **Правки оператора.** CRM рахує сама, але оператор має право виправити
       будь-що. `override_value` — його число; NULL = показуємо авто. Правлена
       клітинка мусить відрізнятись від порахованої на екрані, інакше наступний
       перерахунок тихо затер би правку (CLAUDE.md, макет).
    2. **Виживання минулих місяців.** Лаба чистить старі вкладки заради місця →
       синк архівує роботи того дня → рахунок із живої таблиці дав би 0 за
       минулий місяць. Тому авто-значення знімається в `auto_value` щоразу, коли
       день ще «живий» (є роботи в базі), і читається звідти, коли роботи вже
       зникли. Гроші за виданий місяць мають лишатись правдою й через рік.

    Ручні колонки (підкови, диски, опаки) ніколи не мають авто — там живе лише
    `override_value`. Число до показу = override, якщо він є, інакше auto.
    """

    __tablename__ = "vyrobitok_cells"
    __table_args__ = (
        UniqueConstraint("day", "col_key", name="uq_vyrobitok_cell"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    # Робоча дата (app.services.order_dates.order_date), не календарна.
    day: Mapped[date] = mapped_column(Date, index=True)
    # Ключ колонки: lab_zr / mail_pmma / pidkovy / disks / opak0 … (див.
    # app/services/vyrobitok.py — там єдиний перелік).
    col_key: Mapped[str] = mapped_column(String(20))
    # Знімок порахованого CRM (лише авто-колонки). NULL — ще не знімали.
    auto_value: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # Правка оператора. NULL — показуємо auto.
    override_value: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False), server_default=func.now(), onupdate=func.now()
    )


class VyrobitokDay(Base):
    """Заморозка дня в табелі «Виробіток»: після неї число вже не перераховується.

    Навіщо. Досі знімок писався write-on-read — лише коли хтось відкривав
    екран. Поки роботи живі в базі, все сходилось; але лаба чистить старі
    вкладки, роботи йдуть в архів, і місяць, у який ніхто не заглядав, ставав
    нулем назавжди. Плюс два тихі просідання: зниклий рядок затирав знімок
    меншим числом, а обнулений матеріал на «живому» дні показував 0 попри
    знімок.

    Тому день закривається за розкладом, і закривається ПО ЧАСТИНАХ — кожна
    колонка тоді, коли її вже ніхто не дописує (рішення власника 06.09.26):

    * `orders_frozen_at` — лабораторія й пошта. Робоча доба кінчається о 07:30
      (`app/business_day.py`), нічна зміна дописує «підранок» у ту саму
      вкладку, тож на межі доби ці колонки вже сталі.
    * `slm_frozen_at` — СЛМ. Його заповнюють руками ще пів дня ПІСЛЯ кінця
      доби (зазвичай до 12:00, у вкладку минулого дня) і там же виправляють
      описки, тому СЛМ синкається далі й морозиться о 18:00 того ж дня.

    Заморозка не стирає нічого: вона лише каже читанню брати знімок, а не
    живі Orders, і забороняє синку перезаписати клітинку. Правка оператора
    сильніша за заморозку завжди. Свідомий «синк цього дня» знімає обидві
    позначки й рахує начисто — на випадок, коли таблиця ціла, а знімок ні.
    """

    __tablename__ = "vyrobitok_days"

    # Робоча дата (app.services.order_dates.order_date), не календарна.
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    orders_frozen_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=False), nullable=True
    )
    slm_frozen_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=False), nullable=True
    )


class TelegramOutbox(Base):
    """Одне сповіщення бота, яке мусить дійти в Telegram.

    База — правда, Telegram — best-effort: подія (пічка закрилась, Sisma
    закінчила друк) спершу стає рядком тут, а фоновий відправник доносить його
    з ретраєм. Збій мережі в момент події не губить повідомлення мовчки — той
    самий принцип, що з Sum3D, який не дійшов у таблицю (10.09.26).

    `dedup_key` унікальний: рестарт застосунку посеред переходу не шле
    «закрилась» удруге, бо другий рядок із тим самим ключем просто не
    вставиться. Звернення зворотного зв'язку сюди НЕ пишуться — у них свій
    рядок `Feedback` зі скріншотами, і він уже є такою чергою; відправник
    лише один.

    Час локальний і без серверного дефолту — як у показаннях обладнання.
    """

    __tablename__ = "telegram_outbox"

    id: Mapped[int] = mapped_column(primary_key=True)
    dedup_key: Mapped[str] = mapped_column(String(200), unique=True)
    kind: Mapped[str] = mapped_column(String(40), default="")
    text: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), index=True)
    # Після цього моменту повідомлення вже не новина («пічка закрилась» через
    # шість годин — шум), і відправник його списує, а не шле.
    expires_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=False), nullable=True
    )
    sent_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=False), nullable=True, index=True
    )
    attempts: Mapped[int] = mapped_column(default=0)
    next_attempt_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=False), nullable=True
    )
    # Причина останньої невдачі — без токена (telegram._net_error). Або
    # «прострочено», коли рядок списано за expires_at.
    last_error: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    gave_up_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=False), nullable=True
    )
    # Кому. Рядок на кожного адресата: один недосяжний учасник не тримає
    # чергу решти. NULL — власник (рядки, створені до появи учасників).
    chat_id: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    # Id повідомлення, яке Telegram повернув на sendMessage. Потрібен, щоб
    # потім РЕДАГУВАТИ те саме повідомлення (скасоване замовлення дисків
    # закреслюється у складу, а не приходить новим).
    message_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # Цей рядок — не нове повідомлення, а редагування рядка `edit_of_id`
    # (editMessageText з його `message_id`). Без FK свідомо: черга чиститься
    # за віком, і посилання на прибраний рядок має означати «редагувати нема
    # чого», а не збій вставки.
    edit_of_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)


class TelegramWatch(Base):
    """Останній ПІДТВЕРДЖЕНИЙ стан пристрою, за яким бот стежить.

    Сповіщення шлються на ПЕРЕХІД, а не на стан, і перехід треба пам'ятати
    між рестартами: інакше кожен запуск застосунку бачив би «пічка працює» як
    новину. Тут лежить, що бот бачив востаннє і коли, — перше спостереження
    після старту звіряється з цим рядком, а не з порожньою пам'яттю.

    `seen_at` — коли стан бачили востаннє. Якщо між ним і новим кадром
    минуло забагато (застосунок стояв, піч мовчала), перехід не сповіщається:
    ми не знаємо, коли він стався, а «закрилась» про цикл, що йде вже
    годину, — хибне повідомлення.
    """

    __tablename__ = "telegram_watch"

    # "furnace:<target.key>" або "sisma:<target.key>".
    key: Mapped[str] = mapped_column(String(120), primary_key=True)
    state: Mapped[str] = mapped_column(String(20), default="")
    since_at: Mapped[datetime] = mapped_column(DateTime(timezone=False))
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=False))


class TelegramMember(Base):
    """Людина, якій власник дав доступ до бота (крім самого власника).

    Приходить лише за одноразовим запрошенням (`TelegramInvite`): власник
    створює посилання в налаштуваннях, людина відкриває його й тисне Start.
    Сам написати боту й «попроситись» не можна — сторонньому бот мовчить, бо
    відповідь «доступу немає» вже розповідає, що бот живий і чий він.

    Власник сюди НЕ пишеться: він — `telegram_chat_id` у налаштуваннях, і
    лише йому йдуть звернення зворотного зв'язку.
    """

    __tablename__ = "telegram_members"

    id: Mapped[int] = mapped_column(primary_key=True)
    # Id приватного чату = id користувача Telegram, однаковий для будь-якого бота.
    chat_id: Mapped[str] = mapped_column(String(40), unique=True)
    # Ім'я й нік із Telegram — знімком, оновлюється, коли людина пише боту.
    name: Mapped[str] = mapped_column(String(200), default="")
    username: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    # «Для кого» — підпис, який власник дав запрошенню. Telegram-ім'я буває
    # будь-яким («🌸»), а в списку треба впізнати людину.
    label: Mapped[str] = mapped_column(String(120), default="")
    # Сповіщення про пічки/Sisma. Людина вимикає їх сама кнопкою 🔔 у боті.
    notify: Mapped[bool] = mapped_column(default=True)
    # "" — звичайний учасник (меню пічок і Sisma, сповіщення). "warehouse" —
    # склад: отримує ЛИШЕ замовлення дисків, меню й сповіщень не має.
    role: Mapped[str] = mapped_column(String(20), default="", server_default="")
    joined_at: Mapped[datetime] = mapped_column(DateTime(timezone=False))
    invited_by_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id"), nullable=True
    )
    last_seen_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=False), nullable=True
    )


class TelegramInvite(Base):
    """Одноразове запрошення до бота: посилання `t.me/<бот>?start=<code>`.

    Код — 128 біт випадковості, діє до `expires_at` і гаситься першим же
    використанням. Посилання, переслане далі, після цього нікого не впустить.
    """

    __tablename__ = "telegram_invites"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(64), unique=True)
    label: Mapped[str] = mapped_column(String(120), default="")
    # Роль, з якою людина прийде (`TelegramMember.role`). Складу роль треба
    # дати ДО першого входу: інакше привітання принесло б меню пічок.
    role: Mapped[str] = mapped_column(String(20), default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=False))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=False))
    created_by_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id"), nullable=True
    )
    used_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=False), nullable=True
    )
    used_by_chat: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=False), nullable=True
    )


class ScreenPuzzle(Base):
    """Кадр, якого зчитувач не зрозумів, — і чекає одного рядка від людини.

    **Навіщо.** Читач екранів мовчить при найменшому сумніві (цифра або
    збігається з еталоном піксель-у-піксель, або поле порожнє), і це
    правильно. Але мовчання нікуди не веде: щоб порожнє поле колись
    заповнилось, треба знати, ЯКИЙ це був екран, — а кадр на диску лежить
    рівно один на пристрій і перезаписується кожні кілька секунд. До цієї
    таблиці рідкісний екран (аварія о третій ночі, незнайомий діалог) не
    доживав ніколи.

    **Один рядок на ЕКРАН + ПРИЧИНУ, а не на кадр.** Кадр знімається раз на
    6 с — 600 на годину на пристрій, тобто гігабайти за добу. Тотожність
    екранів визначає СЕРЕДНЯ різниця мініатюр із порогом (`signature`,
    `screen_inbox.NOVELTY_THRESHOLD` — свій на вид пристрою), а не хеш: хеш
    ламається від зміни в кілька пікселів, тобто кожен кадр давав би новий
    рядок. Повтор лише збільшує `seen_count` і зсуває `last_seen_at`.

    **Підпис — дані, а не правило.** `label` нічого не вмикає й не вимикає:
    зону, еталон чи правило статусу з нього роблю я, у репозиторії й з тестом
    на тому ж кадрі. Один кривий еталон псує читання назовсім, і видно це не
    одразу — тому шлях «розмітив на екрані, застосунок навчився» свідомо
    закритий.

    `dismissed` — «це неважливо, не питай більше». Рядок лишається з
    лічильником (він відповідає на «як часто таке буває»), але першим іде на
    витіснення, коли скринька пристрою повна.

    Назва пристрою зберігається ЗНІМКОМ: пічку перейменують або приберуть, а
    загадка мусить лишатись зрозумілою.
    """

    __tablename__ = "screen_puzzles"
    __table_args__ = (
        # Той самий екран того самого пристрою З ТІЄЮ САМОЮ ПРИЧИНОЮ — один
        # рядок. Причина в ключі обовʼязкова: на одному кадрі читач може
        # спіткнутись по-різному (обрізана зона сьогодні, невпізнана цифра
        # завтра), і це РІЗНІ питання до людини, хоч картинка й та сама.
        # Унікальність у схемі, а не лише в коді: захоплення йде з фонових
        # потоків опитування, і двоє можуть принести один кадр одночасно.
        UniqueConstraint(
            "device_key", "fingerprint", "reason", name="uq_screen_puzzle_device_fp"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    # "furnace" | "machine" — від виду залежить, чим кадр розбирати.
    kind: Mapped[str] = mapped_column(String(16), index=True)
    device_key: Mapped[str] = mapped_column(String(64), index=True)
    device_name: Mapped[str] = mapped_column(String(120), default="")
    # Коротке імʼя екрана: файл на диску й унікальність рядка. Тотожність
    # екранів воно НЕ вирішує — див. `signature`.
    fingerprint: Mapped[str] = mapped_column(String(32), index=True)
    # Мініатюра кадру (64×48 відтінків сірого) у base64. Саме за нею
    # вирішується «це той самий екран»: порівняння за СЕРЕДНЬОЮ різницею з
    # порогом, а не за рівністю. Хеш тут не годиться — на екрані постійно
    # міняються годинник, відсоток і назва програми, і кожен кадр ставав би
    # новим рядком (виміряно на цехових кадрах 250i: два кадри того самого
    # екрана JOBS розходяться на 73 рівні).
    signature: Mapped[str] = mapped_column(Text, default="", server_default="")
    # Код причини (`screen_inbox.REASONS`), за яким відповідь і групується.
    reason: Mapped[str] = mapped_column(String(32), index=True)
    # Те саме людською: сирий рядок, назва зони, номер символу — усе, що читач
    # знав у момент відмови.
    detail: Mapped[str] = mapped_column(Text, default="")
    # Імена файлів у теці скриньки, не повні шляхи: теку задає налаштування, і
    # повний шлях у базі протух би після переїзду на інший ПК.
    frame_file: Mapped[Optional[str]] = mapped_column(String(160), nullable=True)
    zone_file: Mapped[Optional[str]] = mapped_column(String(160), nullable=True)
    seen_count: Mapped[int] = mapped_column(default=1)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=False))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), index=True)
    label: Mapped[str] = mapped_column(Text, default="")
    labeled_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=False), nullable=True
    )
    labeled_by_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id"), nullable=True
    )
    dismissed: Mapped[bool] = mapped_column(default=False)


class MachineMemory(Base):
    """Те, що застосунок знав про верстат до перезапуску.

    Стан верстата живе в памʼяті процесу (`machines._states`), і це правильно:
    там кадри, лічильники невдач, історія обривів — робочий кеш. Але два
    значення з нього переживати рестарт МУСЯТЬ, бо інакше застосунок після
    кожного оновлення пів хвилини каже неправду:

      * `percent_changed_at` — відколи смуга стоїть на тому самому числі.
        «Завершено» на старших верстатах дає саме витримка 120 с на сотні, і
        обнулений відлік означав, що всі завершені верстати дві хвилини
        показують «фрезерує 100 %» (скарга з цеху 15.09.26, фото о 03:41 —
        через 1 хв 15 с після оновлення 0.20.7);
      * `last_sum3d_id` — остання бачена програма, якою завершений верстат
        називає щойно зняту роботу. Після рестарту картка лишалась безіменною.

    Ключ — `MachineTarget.key` (адреса), а не `machines.id`: стан прив'язаний
    до ФІЗИЧНОГО ПК верстата, і цілі без рядка в базі (тести, разові виклики)
    мають працювати так само.

    `saved_at` — не оздоба, а межа довіри: за довгу перерву верстат міг
    відпрацювати ще одну програму, і тоді ні число, ні назва вже не наші.
    Дивись `machines.MEMORY_MAX_GAP_SECONDS`.
    """

    __tablename__ = "machine_memory"

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    percent: Mapped[Optional[int]] = mapped_column(nullable=True)
    percent_changed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=False), nullable=True
    )
    last_sum3d_id: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    last_program_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=False), nullable=True
    )
    saved_at: Mapped[datetime] = mapped_column(DateTime(timezone=False))


class Equipment(Base):
    """Паспорт обладнання цеху (EQUIPMENT_BRIEF.md, етап Ф1, 01.12.26).

    `Machine` і `Furnace` живуть для телеметрії й тут не чіпаються: паспорт —
    окрема таблиця з посиланням на них. Обладнання без телеметрії (Limu, SLM
    не підключений до KuubMill) має обидва посилання порожніми й власну назву.

    `kind` — лише mill / furnace / slm (рішення власника 01.12.26: допоміжне
    не ведемо). SISMA — це `Machine`, тому `slm` теж буває з `machine_id`.

    Назва пов'язаного обладнання береться ЖИВОЮ з `Machine`/`Furnace`
    (`app/services/equipment.py::display_name`), а `name` тут — назва на момент
    створення паспорта й єдина назва для обладнання без посилання: друге
    джерело правди про назву верстата заводити не можна.
    """

    __tablename__ = "equipment"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(12))
    machine_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("machines.id"), nullable=True, unique=True
    )
    furnace_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("furnaces.id"), nullable=True, unique=True
    )
    name: Mapped[str] = mapped_column(String(80))
    model: Mapped[str] = mapped_column(String(120), default="", server_default="")
    manufacturer: Mapped[str] = mapped_column(String(120), default="", server_default="")
    serial_no: Mapped[str] = mapped_column(String(80), default="", server_default="")
    year: Mapped[Optional[int]] = mapped_column(nullable=True)
    commissioned_on: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    warranty_until: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    location: Mapped[str] = mapped_column(String(120), default="", server_default="")
    # working / repair / retired — слова в `app/services/equipment.py::STATUSES`.
    status: Mapped[str] = mapped_column(String(12), default="working", server_default="working")
    note: Mapped[str] = mapped_column(Text, default="", server_default="")
    # False — «не ведемо облік» (допоміжна піч, верстат не з цього цеху): паспорт
    # не зникає, лише йде в згорнуту групу, і автостворення з `machines`/
    # `furnaces` його не повертає (рядок уже є).
    tracked: Mapped[bool] = mapped_column(default=True, server_default="1")
    # Локальний час, як у ActionLog (без server_default — на SQLite там UTC).
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), default=datetime.now)
    created_by_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=False), nullable=True)
    updated_by_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)


class MaintenanceEntry(Base):
    """Запис журналу робіт обладнання (EQUIPMENT_BRIEF.md §2, §3, Ф1).

    Журнал лише ДОПИСУЄТЬСЯ:

    * правка = НОВИЙ рядок із `supersedes_id` на попередню версію; стара
      лишається як є і на екрані читається «замінено». Поточна версія — та, на
      яку ніхто не посилається `supersedes_id` (`equipment.current_entries`);
    * видалення — позначка `deleted_at` + причина + хто на ПОТОЧНІЙ версії,
      рядок не зникає;
    * `root_id` — номер запису, спільний для всіх його версій (= id першої).

    Грошей тут немає (рішення власника): запчастини — назва й кількість,
    JSON-список `[{"name": ..., "qty": ...}]` у `parts_json`, щоб кожна версія
    несла свій перелік цілком. Виконавець — оператор KuubMill (`performer_id`),
    поля «зовнішній сервіс» немає (ТО роблять лише свої).

    Напрацювання на момент запису (`runtime_value` + одиниця) у Ф1 може бути
    порожнім: лічильники з телеметрії — Ф2. Ручне значення має позначку
    `runtime_manual` (§2 п.7: одне джерело правди для лічильників).
    """

    __tablename__ = "maintenance_entries"

    id: Mapped[int] = mapped_column(primary_key=True)
    equipment_id: Mapped[int] = mapped_column(ForeignKey("equipment.id"), index=True)
    root_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    supersedes_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("maintenance_entries.id"), nullable=True, unique=True
    )
    # planned / repair / software / calibration / inspection / incident —
    # слова в `app/services/equipment.py::ENTRY_KINDS`.
    kind: Mapped[str] = mapped_column(String(16))
    # Пункт регламенту, який цей запис закрив (Ф2, «✓ Виконано»). Відлік до
    # наступного ТО пункту йде від найсвіжішого живого запису з ним.
    plan_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("maintenance_plans.id"), nullable=True, index=True
    )
    title: Mapped[str] = mapped_column(String(200), default="", server_default="")
    description: Mapped[str] = mapped_column(Text, default="", server_default="")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=False))
    ended_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=False), nullable=True)
    downtime_min: Mapped[Optional[int]] = mapped_column(nullable=True)
    runtime_value: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    runtime_unit: Mapped[str] = mapped_column(String(12), default="", server_default="")
    runtime_manual: Mapped[bool] = mapped_column(default=False, server_default="0")
    performer_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    parts_json: Mapped[str] = mapped_column(Text, default="[]", server_default="[]")
    # open / closed — «відкрито» для проблем, що ще не розв'язані.
    state: Mapped[str] = mapped_column(String(8), default="closed", server_default="closed")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), default=datetime.now)
    created_by_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    deleted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=False), nullable=True)
    deleted_by_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    delete_reason: Mapped[str] = mapped_column(String(300), default="", server_default="")


class MaintenancePlan(Base):
    """Пункт регламенту ТО обладнання (EQUIPMENT_BRIEF.md §3, §4.3, Ф2).

    Регламентів виробника в цеху немає (рішення власника 01.12.26): стартові
    пункти дає KuubMill ЯК ЧЕРНЕТКУ (`state="draft"`), адмін розділу править
    інтервали й підтверджує. Чернетка НЕ нагадує — ні бейджем, ні банером.

    Мірило (`measure`): `days` — календар, `h` — години фрезерування (телеметрія
    верстата), `cycles` — цикли печі, `layers` — шари SLM. Строк настає за
    мірилом пункту; відлік — від найсвіжішого живого запису журналу з цим
    пунктом, а без такого — від `start_on` (або від підтвердження).

    Це налаштування, а не журнал: правиться на місці (хто/коли — у `updated_*`).
    Прибирається вимкненням (`active=False`), записи журналу з ним лишаються.
    """

    __tablename__ = "maintenance_plans"

    id: Mapped[int] = mapped_column(primary_key=True)
    equipment_id: Mapped[int] = mapped_column(ForeignKey("equipment.id"), index=True)
    title: Mapped[str] = mapped_column(String(200))
    measure: Mapped[str] = mapped_column(String(12), default="days", server_default="days")
    interval: Mapped[float] = mapped_column(Float)
    warn_before: Mapped[float] = mapped_column(Float, default=0, server_default="0")
    instruction: Mapped[str] = mapped_column(Text, default="", server_default="")
    # draft / confirmed — див. докстрінг.
    state: Mapped[str] = mapped_column(String(10), default="draft", server_default="draft")
    active: Mapped[bool] = mapped_column(default=True, server_default="1")
    start_on: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    sort_order: Mapped[int] = mapped_column(default=0, server_default="0")
    confirmed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=False), nullable=True)
    confirmed_by_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), default=datetime.now)
    created_by_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=False), nullable=True)
    updated_by_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)


class EquipmentRuntimeDay(Base):
    """Напрацювання обладнання за день із телеметрії (Ф2, бриф §2 п.7).

    Навіщо окрема таблиця: покази верстатів і печей живуть 30 днів
    (`MACHINE_READINGS_RETENTION_DAYS`, `furnace.READINGS_RETENTION_DAYS`), а
    інтервал ТО — сотні годин і місяці. Тому воркер раз на кілька хвилин
    згортає покази в день (`app/services/equipment_runtime.py`), і саме ці
    рядки — лічильник. День, старший за вчора, вже не перераховується: його
    показів після прибирання може не бути, і перерахунок дав би нуль.

    `hours_json` — 24 числа (внесок кожної години), щоб відлік від запису
    посеред дня не брав увесь день. `known=False` — покази були, але мірила в
    них немає (верстат без відсотка на екрані): «не знаємо», а не «нуль».
    """

    __tablename__ = "equipment_runtime_days"
    __table_args__ = (
        UniqueConstraint("equipment_id", "day", "unit", name="uq_equipment_runtime_day"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    equipment_id: Mapped[int] = mapped_column(ForeignKey("equipment.id"), index=True)
    day: Mapped[date] = mapped_column(Date)
    unit: Mapped[str] = mapped_column(String(12))
    value: Mapped[float] = mapped_column(Float, default=0, server_default="0")
    hours_json: Mapped[str] = mapped_column(Text, default="[]", server_default="[]")
    known: Mapped[bool] = mapped_column(default=True, server_default="1")
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), default=datetime.now)


class StorageTarget(Base):
    """Сховище архіву обладнання (EQUIPMENT_BRIEF.md §3, §5, етап Ф3).

    Два місця: основне (ПК з KuubMill) і дзеркало (шара Synology, яку створює
    власник). Шлях задає лише адмін KuubMill на екрані й лише після проби запису —
    вшитих чи вгаданих шляхів немає. Паролів тут немає: доступ до шари — обліковий
    запис Windows, під яким працює KuubMill.
    """

    __tablename__ = "storage_targets"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    path: Mapped[str] = mapped_column(String(400))
    # primary / mirror — у кожного файлу одна копія в кожному сховищі.
    role: Mapped[str] = mapped_column(String(10), default="mirror", server_default="mirror")
    enabled: Mapped[bool] = mapped_column(default=True, server_default="1")
    last_probe_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=False), nullable=True)
    last_probe_ok: Mapped[bool] = mapped_column(default=False, server_default="0")
    last_probe_detail: Mapped[str] = mapped_column(String(400), default="", server_default="")
    free_bytes: Mapped[Optional[int]] = mapped_column(nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), default=datetime.now)
    created_by_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=False), nullable=True)
    updated_by_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)


class EquipmentFile(Base):
    """Версія файлу в архіві обладнання (§3, §5, Ф3).

    Файл лежить у КОЖНОМУ сховищі за тим самим відносним шляхом `rel_path`
    (`KuubMill-Equipment/<Група>/<назва>__e<id>/Файли/<Категорія>/<дата — примітка>/<файл>`),
    тож людина знайде його й без KuubMill. «Захищено» — лише коли sha256 звірено
    в обох сховищах (`FileReplica`), до того «копіюється».

    `ingest_from` — файл із вхідної теки, який ще треба перенести в основне
    сховище (великі образи ОС не тягнемо через браузер); після звірки джерело
    прибирається. `removed_at` — прибрано правилом зберігання за кнопкою адміна.
    """

    __tablename__ = "equipment_files"

    id: Mapped[int] = mapped_column(primary_key=True)
    # None — спільний файл моделі (посібник виробника, `EquipmentManual`):
    # один файл на всі верстати моделі, байти не дублюються.
    equipment_id: Mapped[Optional[int]] = mapped_column(ForeignKey("equipment.id"), index=True, nullable=True)
    category: Mapped[str] = mapped_column(String(20))
    name: Mapped[str] = mapped_column(String(255))
    note: Mapped[str] = mapped_column(String(300), default="", server_default="")
    size: Mapped[Optional[int]] = mapped_column(nullable=True)
    sha256: Mapped[str] = mapped_column(String(64), default="", server_default="")
    rel_path: Mapped[str] = mapped_column(String(600))
    # upload / inbox / agent
    source: Mapped[str] = mapped_column(String(10), default="upload", server_default="upload")
    before_update: Mapped[bool] = mapped_column(default=False, server_default="0")
    ingest_from: Mapped[str] = mapped_column(String(600), default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), default=datetime.now)
    created_by_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    removed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=False), nullable=True)
    removed_by_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)


class EquipmentManual(Base):
    """Посібник виробника — опис спільного файлу архіву (власник 02.12.26).

    Сам файл — `EquipmentFile` без обладнання (категорія «manuals»), у тих самих
    сховищах із sha256 і дзеркалом. Прив'язка — за МОДЕЛЛЮ верстата (ключі
    портрета `machines.MACHINE_MODELS`: 150i, 250i, 250i-dry, 350i, 350i-loader),
    а не вручну до кожного верстата; `software` звужує до покоління ПЗ
    (`remicore` / `smartcontrol`, порожньо — будь-яке). Сервісні (SH) бачить
    лише рівень «Файли», решту — кожен, хто бачить обладнання."""

    __tablename__ = "equipment_manuals"

    id: Mapped[int] = mapped_column(primary_key=True)
    file_id: Mapped[int] = mapped_column(ForeignKey("equipment_files.id"), unique=True)
    title: Mapped[str] = mapped_column(String(200))
    # Ключі моделей через кому: «350i,350i-loader».
    models: Mapped[str] = mapped_column(String(200), default="", server_default="")
    software: Mapped[str] = mapped_column(String(20), default="", server_default="")
    # operator / service / calibration / network / other — `equipment_manuals.KINDS`.
    kind: Mapped[str] = mapped_column(String(20), default="operator", server_default="operator")
    language: Mapped[str] = mapped_column(String(8), default="en", server_default="en")
    edition: Mapped[str] = mapped_column(String(40), default="", server_default="")
    # Друкований номер сторінки («Page | 140») + зсув = номер сторінки у PDF
    # (обкладинка й зміст спереду). Посилання регламенту — на друкований.
    page_offset: Mapped[int] = mapped_column(default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), default=datetime.now)
    created_by_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=False), nullable=True)


class FileReplica(Base):
    """Копія файлу в одному сховищі (§3, Ф3).

    Стани: `ok` — sha256 звірено; `copying` — ще не скопійовано (чекає воркер);
    `mismatch` — хеш розійшовся; `missing` — файла немає; `unreachable` —
    сховище недоступне (нічого не «втрачено», копія чекає — бриф §2 п.3).
    """

    __tablename__ = "file_replicas"
    __table_args__ = (UniqueConstraint("file_id", "storage_id", name="uq_file_replica"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    file_id: Mapped[int] = mapped_column(ForeignKey("equipment_files.id"), index=True)
    storage_id: Mapped[int] = mapped_column(ForeignKey("storage_targets.id"), index=True)
    state: Mapped[str] = mapped_column(String(12), default="copying", server_default="copying")
    checked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=False), nullable=True)
    detail: Mapped[str] = mapped_column(String(400), default="", server_default="")
    attempts: Mapped[int] = mapped_column(default=0, server_default="0")


class EquipmentFileEvent(Base):
    """Хто що зробив із файлом архіву: додав, скачав, прибрав (§7, Ф3).

    Ліцензії — найчутливіше: кожне скачування мусить лишити слід (бриф §10)."""

    __tablename__ = "equipment_file_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    file_id: Mapped[int] = mapped_column(ForeignKey("equipment_files.id"), index=True)
    user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    # add / download / remove / verify
    action: Mapped[str] = mapped_column(String(12))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=False), default=datetime.now)
    detail: Mapped[str] = mapped_column(String(300), default="", server_default="")


class EquipmentAgentCopy(Base):
    """Автокопія тек програми верстата агентом (Ф4, рішення власника 01.12.26).

    Агент лише читає: KuubMill просить `/backup` з переліком тек, отримує zip і
    кладе його в архів Ф3 (основне сховище → дзеркало). Рядок без людини
    створює сам KuubMill (рішення власника 02.12.26): типові теки за системою
    верстата, лише ті, що є на диску (`equipment_agent_defaults`); адмін може
    їх змінити чи вимкнути — рядок, що вже є, автомат не чіпає."""

    __tablename__ = "equipment_agent_copies"

    id: Mapped[int] = mapped_column(primary_key=True)
    equipment_id: Mapped[int] = mapped_column(ForeignKey("equipment.id"), unique=True)
    enabled: Mapped[bool] = mapped_column(default=False, server_default="0")
    # Абсолютні шляхи на ПК верстата, по одному в рядку.
    folders: Mapped[str] = mapped_column(Text, default="", server_default="")
    # Сертифікати (.pfx/.der) — окремим архівом у «Ліцензії й ключі».
    with_certs: Mapped[bool] = mapped_column(default=True, server_default="1")
    interval_days: Mapped[int] = mapped_column(default=7, server_default="7")
    # Чиїм профілем заповнено теки («smartcontrol» / «remicore»); порожньо — руками.
    system: Mapped[str] = mapped_column(String(20), default="", server_default="")
    # Розширення, яких не брати («.dll,.exe,…»): налаштування без самої програми.
    skip_ext: Mapped[str] = mapped_column(String(400), default="", server_default="")
    last_try_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=False), nullable=True)
    last_ok_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=False), nullable=True)
    # ok / same / wait / error
    last_state: Mapped[str] = mapped_column(String(10), default="", server_default="")
    last_note: Mapped[str] = mapped_column(String(400), default="", server_default="")
    # Відбиток складу копії (sha256 від переліку «шлях+sha256» файлів):
    # незмінна тека не плодить нову версію щотижня.
    last_digest: Mapped[str] = mapped_column(String(64), default="", server_default="")
    last_cert_digest: Mapped[str] = mapped_column(String(64), default="", server_default="")
    updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=False), nullable=True)
    updated_by_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)


class MachineToolSlot(Base):
    """Гніздо фрези на новому CORiTEC — останній знімок із бази SmartControl
    (`tool_watch`, TOOL_CHANGE_PLAN.md, етап 0, 08.12.26).

    Історії замін SmartControl не веде: лише поточний стан гнізд. Тому заміну
    фрези ловимо самі — порівнянням знімків; цей рядок і є «що бачили
    минулого разу». Значення як у SmartControl, без перерахунку: одиниці
    `service_life`/`remaining` ще не звірені з екраном Tools."""

    __tablename__ = "machine_tool_slots"
    __table_args__ = (UniqueConstraint("machine_id", "place", name="uq_machine_tool_slot"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    machine_id: Mapped[int] = mapped_column(ForeignKey("machines.id"), index=True)
    place: Mapped[int] = mapped_column(Integer)
    # Рядок `ToolPlaceTools.Id`; None — гніздо порожнє.
    sc_row_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    tool_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # T-номери з `LogicalTools` для цього типу фрези («T13» чи «T13/T14»).
    tool_names: Mapped[str] = mapped_column(String(80), default="", server_default="")
    condition: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    service_life: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    remaining: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    length_um: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # Старі RemiCORE (`ToolProperties.INI`, 0116): відпрацьовані години
    # фрези (`ActRunTime`). Лічильник росте; падіння = його скинули.
    run_hours: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=False))


class MachineToolEvent(Base):
    """Зміна в гнізді фрези між двома знімками (`tool_watch`, етап 0).

    Пишеться лише те, що може бути заміною, а не кожне падіння залишку
    (знос): залишок угору, інший рядок чи тип фрези в гнізді, гніздо
    спорожніло/заповнилось, довжина змінилась на ≥ 0,1 мм. `kind` —
    `baseline` (перший знімок, точка відліку) або перелік ознак через кому.
    `before_json`/`after_json` — гніздо цілком, щоб правило заміни можна було
    написати ПІСЛЯ першого справжнього скидання лічильника."""

    __tablename__ = "machine_tool_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    machine_id: Mapped[int] = mapped_column(ForeignKey("machines.id"), index=True)
    place: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(80))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=False), index=True)
    # Коли гніздо бачили востаннє ДО цієї зміни: заміна сталась між ними.
    prev_seen_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=False), nullable=True)
    before_json: Mapped[str] = mapped_column(Text, default="", server_default="")
    after_json: Mapped[str] = mapped_column(Text, default="", server_default="")


class ToolKind(Base):
    """Тип фрези в обліку замін («Циркон 6*2,5») — довідник екрана «Фрези»
    (0116, 08.12.26). Назви — як у Google-таблиці «Фрезы», з якої перенесено
    історію. Як верстат називає цей тип: `sc_names` — T-номери SmartControl
    через кому («T13,T14»), `ini_match` — підрядки опису фрези в
    `ToolProperties.INI` старих RemiCORE через «;» («2,5mm Zr-Al» — кома
    тут частина розміру).
    Порожньо — заміну з верстата цього типу не впізнаємо, вона йде в
    «нерозібрані»."""

    __tablename__ = "tool_kinds"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80), unique=True)
    material: Mapped[str] = mapped_column(String(40), default="", server_default="")
    sc_names: Mapped[str] = mapped_column(String(120), default="", server_default="")
    ini_match: Mapped[str] = mapped_column(String(200), default="", server_default="")
    sort_order: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    active: Mapped[bool] = mapped_column(default=True, server_default="1")


class ToolChange(Base):
    """Одна заміна фрези (0116). Джерела (`source`): `manual` — форма екрана,
    `import` — перенесено з Google-таблиці, `machine` — CRM побачила
    скидання лічильника сама. `pending` — ознака з верстата, яку адмін
    налаштував як «лише підказка»: на екрані чекає «Записати» / «Не заміна».

    `hours` — значення лічильника ПЕРЕД скиданням (як оператор записував у
    таблицю). Журнал лише дописується: видалення — `deleted_at` + причина."""

    __tablename__ = "tool_changes"
    __table_args__ = (Index("ix_tool_changes_changed_at", "changed_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    kind_id: Mapped[Optional[int]] = mapped_column(ForeignKey("tool_kinds.id"), nullable=True, index=True)
    # Що стояло в джерелі, коли тип не впізнано (назва з таблиці, T-номер).
    kind_label: Mapped[str] = mapped_column(String(120), default="", server_default="")
    machine_id: Mapped[Optional[int]] = mapped_column(ForeignKey("machines.id"), nullable=True)
    # Як верстат написано в таблиці («250tol(pmma)») — і коли не впізнано.
    machine_label: Mapped[str] = mapped_column(String(80), default="", server_default="")
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=False))
    hours: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    operator: Mapped[str] = mapped_column(String(40), default="", server_default="")
    note: Mapped[str] = mapped_column(String(300), default="", server_default="")
    source: Mapped[str] = mapped_column(String(12), default="manual", server_default="manual")
    pending: Mapped[bool] = mapped_column(default=False, server_default="0")
    event_id: Mapped[Optional[int]] = mapped_column(ForeignKey("machine_tool_events.id"), nullable=True)
    # Ключ рядка таблиці (вкладка:стовпець:рядок): повторний імпорт не дублює.
    import_key: Mapped[Optional[str]] = mapped_column(String(60), nullable=True, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=False))
    created_by_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    deleted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=False), nullable=True)
    deleted_reason: Mapped[str] = mapped_column(String(200), default="", server_default="")
    deleted_by_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)

    kind: Mapped[Optional["ToolKind"]] = relationship(foreign_keys=[kind_id])
    machine: Mapped[Optional["Machine"]] = relationship(foreign_keys=[machine_id])
