"""Admin-configurable settings, stored encrypted in the DB instead of .env.

Only the DB encryption key itself stays in .env (CLAUDE.md section 7) — every
other secret (IMAP password, service-account JSON, ...) lives here so it can
be changed from the Налаштування screen without editing files on disk.
"""

import json
import logging
import re
from dataclasses import dataclass
from typing import Optional

from cryptography.fernet import InvalidToken
from sqlalchemy.orm import Session

from app.config import (
    EXPORT_FOLDER_PATH,
    GOOGLE_SHEET_ID,
    MACHINE_CALIBRATION_PATH,
    MAIL_ATTACHMENTS_PATH,
)
from app.crypto import decrypt_value, encrypt_value
from app.models import AppSetting

logger = logging.getLogger(__name__)


@dataclass
class SettingField:
    key: str
    label: str
    secret: bool = False
    multiline: bool = False
    help_text: str = ""
    # Everything defaults admin-only (Google Sheets/IMAP credentials, sync).
    # Only the two filesystem paths are operator-editable — they're a
    # per-machine detail ("which drive is the export folder mounted on
    # today"), not a credential, and whoever is actually at the workstation
    # needs to fix a moved/renamed folder without waiting on an admin.
    operator_editable: bool = False
    # Розділ налаштувань, у якому це поле стоїть — ключ із реєстру меню
    # (`app/services/settings_nav.py`). Саме він вирішує, чи пускати POST:
    # права на розділ описані в одному місці, а не роздані по полях.
    section: str = ""


SETTING_FIELDS = [
    SettingField(
        key="google_sheet_id",
        section="sheets",
        label="Google Sheet ID",
        help_text="ID таблиці з адресного рядка Google Sheets",
    ),
    SettingField(
        key="google_service_account_json",
        section="sheets",
        label="Google Service Account JSON",
        secret=True,
        multiline=True,
        help_text="Вміст JSON-ключа сервісного акаунта Google",
    ),
    SettingField(key="imap_login",
        section="imap", label="Логін пошти (IMAP)"),
    SettingField(
        key="imap_password",
        section="imap",
        label="Пароль пошти (пароль для програм)",
        secret=True,
    ),
    SettingField(
        key="export_folder_path",
        section="paths",
        label="Шлях до папки export",
        help_text="Готові роботи для клієнтів з пошти",
        operator_editable=True,
    ),
    SettingField(
        key="technician_files_path",
        section="paths",
        label="Шлях до папки робіт техніків",
        help_text="Куди лабораторія скидає файли на сервер",
        operator_editable=True,
    ),
    SettingField(
        key="license_key",
        section="license",
        label="Ліцензійний ключ",
        secret=True,
        help_text="Видає власник продукту для цього комп'ютера",
    ),
    # Appended after the original six so existing settings.html template
    # indices (fields[0]..fields[5]) stay stable — these new fields are
    # looked up by key, not position.
    SettingField(
        key="google_auth_mode",
        section="sheets",
        label="Спосіб авторизації Google",
        help_text="service_account або oauth",
    ),
    SettingField(
        key="google_oauth_client_json",
        section="sheets",
        label="Google OAuth Client JSON",
        secret=True,
        multiline=True,
        help_text="Вміст JSON «Desktop app» OAuth-клієнта з Google Cloud Console",
    ),
    SettingField(
        key="google_oauth_refresh_token",
        section="sheets",
        label="Google OAuth Refresh Token",
        secret=True,
        help_text="Заповнюється автоматично після входу через Google — не редагувати вручну",
    ),
    # Спільний пароль VNC пічок — заводський пароль моделі, не особистий.
    # Пічка може мати власний (колонка в таблиці furnaces); цей діє для всіх
    # решти. Секрет, бо ним відкривається екран обладнання в цеху; у код і в
    # git він не потрапляє (CLAUDE.md §7).
    SettingField(
        key="furnace_vnc_password",
        section="furnaces",
        label="Спільний пароль VNC пічок",
        secret=True,
        help_text="Пароль екрана пічки Austromat (той самий, що в RealVNC)",
    ),
    # Спільний view-only пароль VNC верстатів — UltraVNC на ПК верстатів.
    # Окремий від пічного: різні сервери, різні паролі.
    SettingField(
        key="machine_vnc_password",
        section="machines",
        label="Спільний пароль VNC верстатів",
        secret=True,
        help_text="View-only пароль UltraVNC на ПК верстатів (не повний!)",
    ),
    # Коли починається робочий день цеху («HH:MM», типово 07:30). Межа НЕ
    # опівночі: нічна зміна після 00:00 ще опрацьовує вчорашній день, і
    # календарна північ перекидала чергу на новий день посеред зміни
    # (див. app/business_day.py).
    SettingField(
        key="day_rollover_time",
        section="workday",
        label="Коли починається робочий день",
        help_text="Нічна зміна після півночі ще на вчорашньому дні (типово 07:30)",
        operator_editable=True,
    ),
    # Тека проєктів Sum3D (у цеху зветься «Cam-work»). Звідти CRM ловить нові
    # проєкти й показує їх Sum3D ID у шапці черги (хід 1 ROADMAP_IDEAS.md).
    # Назва проєкту = ДАТА_ЧАС (YYYY-MM-DD_HH-MM-SS); беремо хвіст HH-MM-SS —
    # той самий ідентифікатор, який оператори вписують вручну. Читання-лише:
    # CRM у цю теку нічого не пише. operator_editable — це шлях, не секрет.
    SettingField(
        key="sum3d_projects_path",
        section="paths",
        label="Шлях до папки проєктів Sum3D (Cam-work)",
        help_text="Звідки CRM ловить нові проєкти й підказує Sum3D ID",
        operator_editable=True,
    ),
    # Друга копія бази на ІНШОМУ носії (app/backup_mirror.py). Свідомо БЕЗ
    # section і БЕЗ operator_editable: усі три механізми копій пишуть поруч із
    # базою, тож смерть диска забирає базу і всі копії разом, а вибір другого
    # носія — рішення власника, не оператора. Порожньо = дзеркало вимкнене
    # (ключ є в CLEARABLE_SETTING_KEYS, тож його можна прибрати з екрана).
    SettingField(
        key="backup_mirror_dir",
        label="Папка для другої копії бази",
        help_text="Інший диск або мережева шара — не той носій, де лежить база",
    ),
    # Тека заготовок CAM: `<корінь>/<матеріал>/<висота>/*.blk`. Звідти CRM
    # бачить, які диски взяли з архіву, і складає замовлення на склад — ту
    # саму роботу, яку робили обходом шухляд. Читання-лише.
    # operator_editable: це шлях на конкретній машині, а не секрет — той
    # самий довід, що для export і Cam-work. Розділу налаштувань немає:
    # поле живе в нижній смузі екрана «Нові диски» (/discs/path).
    SettingField(
        key="cam_blanks_path",
        label="Шлях до теки заготовок (диски CAM)",
        help_text="Усередині — тека матеріалу, в ній тека висоти, у ній файли .blk",
        operator_editable=True,
    ),
    # Тека спулу пошти (власник 25.09.26): куди скачуються вкладення листів до
    # прийняття. Порожньо = стандартна тека програми (config.MAIL_ATTACHMENTS_PATH).
    # Розділ «Скачування вкладень» — адмінський: це сховище, куди ПИШЕ сервер.
    # У КІНЦІ списку свідомо: `_settings_paths.html` бере поля за індексом.
    SettingField(
        key="mail_attachments_path",
        section="mail-download",
        label="Тека для файлів з листів",
        help_text="Куди скачуються вкладення листів до прийняття. Порожньо — стандартна тека програми",
    ),
]

OPERATOR_EDITABLE_KEYS = {field.key for field in SETTING_FIELDS if field.operator_editable}

# Ключі, значення яких НЕ мають потрапляти в Jinja-контекст. Екран показує їх
# лише ознакою «збережено» (placeholder), тож маскування нічого не ламає, але
# прибирає цілий клас багів: випадковий {{ values[...] }} або сторінка помилки
# Jinja з дампом контексту віддала б пароль пошти прямо в HTML.
SECRET_SETTING_KEYS = {
    "imap_password",
    "google_service_account_json",
    "google_oauth_client_json",
    "google_oauth_refresh_token",
    # Токен Telegram-бота: ним хто завгодно шле від імені бота. У контекст
    # Jinja не потрапляє — екран показує лише ознаку «збережено».
    "telegram_bot_token",
}

# Ключі, які МОЖНА очистити порожнім значенням. Для секретів порожнє поле
# означає «не міняти» (їх поле рендериться порожнім навмисно), а для шляхів
# і Sheet ID — «прибрати»: без цього помилковий мережевий шлях, що вішає
# видачу, неможливо було зняти з екрана, а тост при цьому казав «Збережено».
CLEARABLE_SETTING_KEYS = {
    "google_sheet_id",
    "export_folder_path",
    "technician_files_path",
    "sum3d_projects_path",
    "day_rollover_time",
    "machine_calibration_path",
    "backup_mirror_dir",
    "cam_blanks_path",
    "mail_attachments_path",
}

# Non-secret preference keys stored in the same AppSetting table but NOT part of
# the credentials screen (SETTING_FIELDS) — set from their own settings screens.
# mail_default_material: which material the mail triage assumes when a milling
# letter carries no material signal at all (empty string / unset = off). See
# app/mail_reader.py and the material library screen (/settings/materials).
# mail_download_all: "1" → auto-download attachments for EVERY incoming letter
# into the spool, not only whitelisted senders; "" / unset → current behaviour
# (only trusted senders auto-download, the rest wait for a manual pull).
# notify_style / notify_position: look and placement of the transient popup
# notifications (see app/static/js/app.js showToast + .toast-zone in base.css).
# notify_events: comma-separated list of system triggers that are allowed to pop
# a toast — an empty value means "none", an absent value means "the defaults".
# last_full_sync_date: iso-дата останнього успішного повного синку таблиці.
# Не секрет і не поле форми — внутрішній штамп, з якого рахується «скільки
# днів простою надолужити» після ввімкнення (app/sheet_sync_service.py).
PREFERENCE_KEYS = {
    # Навчені правила картки листа й рішення адміна про них (app/services/decision_rules.py).
    "learned_rules",
    "furnace_background",
    # Програма Sum3D (Налаштування → Обладнання, 12.11.26): JSON-список версій
    # `{"name","path"}` і спільна тека стратегій. Лише шляхи — CRM ці теки
    # читає (`app/services/sum3d_install.py`). Власна форма й роут.
    "sum3d_installs",
    "sum3d_strategies_path",
    # Підказка диска в картці листа (Пошта → «Підказка диска», 12.11.26):
    # "1" — увімкнено загалом; _users — JSON-список id, кому показувати.
    "disc_suggest_enabled",
    "disc_suggest_users",
    # Обладнання (01.12.26, `app/services/equipment.py`): поіменні рівні доступу
    # JSON {id: view|write|admin} і тека дубля журналу (порожньо — типова в даних).
    "equipment_access",
    "equipment_journal_dir",
    # Ф3 (`app/services/equipment_files.py`): вхідна тека для великих файлів
    # (порожньо — вимкнено) і скільки версій кожної категорії тримає правило.
    "equipment_inbox_dir",
    "equipment_keep_versions",
    # Вигляд черги (Робочий процес → «Вигляд черги», 12.11.26): "0" — вимкнено,
    # не задано = увімкнено. Смужка прогресу верстата в рядку і плавні переходи.
    "queue_fx_live",
    "queue_fx_motion",
    # Сцена екрана входу (Робочий процес → «Екран входу», 14.11.26): video (типово),
    # freza, tochky, svitlo або pult — `app/services/login_scene.py`.
    "login_scene",
    # Картки бота в стилі CRM (Telegram-бот, 12.11.26): "0" — старий текстовий
    # бот, не задано = нові картки.
    "telegram_bot_pictures",
    # Тека калібрувальних кадрів верстатів (Налаштування → Верстати). Порожнє
    # значення = типова тека застосунку, тому ключ ще й у CLEARABLE.
    "machine_calibration_path",
    # Попередня тека спулу пошти (MAIL_SPOOL_PREV_KEY): пишеться сама при зміні
    # «Тека для файлів з листів», щоб файли, скачані до зміни, лишались довіреними.
    "mail_attachments_path_prev",
    "mail_default_material",
    "mail_download_all",
    # Фонове скачування файлів за посиланням (Google Диск, ukr.net) для
    # довірених відправників (app/services/mail_link_fetch.py, 09.11.26):
    # "1"/"0" — вимикач адміна (не задано = увімкнено); _since — штамп першого
    # запуску, старіші листи фон не чіпає.
    "mail_link_autofetch",
    "mail_link_autofetch_since",
    # Папка скриньки, куди сторінка пошти переносить листи оброблених робіт
    # (Налаштування → Пошта). Порожнє значення = функція вимкнена; має власну
    # форму збереження з опцією «не переносити», тому в CLEARABLE не потрібне.
    "mail_processed_folder",
    # Друга папка «оброблено» — куди лист іде після фрезерування («Відфрезеровано»,
    # власник 25.09.26). Звірка скриньки вважає лист у ній так само обробленим, а
    # не «покинув Вхідні». Порожнє = другого етапу немає.
    "mail_milled_folder",
    "notify_style",
    "notify_position",
    "notify_events",
    "last_full_sync_date",
    # Telegram-пуш форми зворотного зв'язку (розділ /settings/feedback).
    # telegram_bot_token — секрет (маскується вище), telegram_chat_id — куди
    # бот шле (приватний чат Роми, ловиться кнопкою «Прив'язати чат» через
    # getUpdates). feedback_telegram_enabled: "1"/"" — вимикач пуша; запис у
    # БД працює завжди незалежно від нього.
    "telegram_bot_token",
    "telegram_chat_id",
    "feedback_telegram_enabled",
    # Двосторонній бот (app/services/telegram_bot.py): той самий токен і чат.
    # telegram_bot_enabled: "1"/"" — меню й сповіщення про пічки/Sisma.
    # telegram_bot_offset: не поле форми, а штамп long polling — id наступного
    # непрочитаного оновлення. У базі, щоб після рестарту старі натискання
    # кнопок не виконались удруге.
    "telegram_bot_enabled",
    "telegram_bot_offset",
    # "0" — власник вимкнув собі сповіщення кнопкою 🔔 у боті; порожньо — увімкнено.
    "telegram_owner_notify",
    # Табло пічок для логістів (app/services/furnace_board.py): окремий вхід
    # у мережі цеху на порту 8010, лише перегляд. enabled — "1"/""; token —
    # секрет у посиланні (не пароль до чогось, його свідомо роздають логістам;
    # змінюється кнопкою, і старе посилання перестає працювати).
    "furnace_board_enabled",
    "furnace_board_token",
    # Що малює плитка SISMA на табло цеху: "classic" | "melt" | "tower"
    # (`shop_board.SISMA_STYLES`); не задано — "classic", як до вибору.
    "shop_board_sisma_style",
    # Що над «100%» на табло цеху (`shop_board.FINISH_FIGURES`): слова через
    # кому ("cats,disc") або "none"; не задано — коти, як до вибору.
    "shop_board_finish",
    # 3D-роботи на плитках табло цеху (`board_models.THREE_D_FIELDS`): JSON з
    # перемикачами й розмірами; не задано — усе ввімкнено з типовими розмірами.
    "shop_board_3d",
    # Графік відключень світла (`app/services/power_schedule.py`): номер черги
    # ("4.1"; порожньо — віджета немає ніде) і смуга на табло цеху ("1").
    "power_group",
    "power_board_enabled",
    # Доступ до `/mcp` по мережі (app/services/mcp_gateway.py): окремий слухач
    # на порту 8011, лише читання. enabled — "1"/""; token — єдина межа
    # доступу, бо запит приходить з ІНШОЇ машини (тунель), а не з петлі. У
    # Jinja-контекст значення не віддається — екран знає лише «задано».
    "mcp_remote_enabled",
    "mcp_remote_token",
    # Робота з інших ПК (app/services/network_access.py): головний застосунок
    # слухає 0.0.0.0:8000 замість 127.0.0.1. "1"/"". Читається лаунчером РАЗ
    # на старті — зміна набуває чинності після перезапуску застосунку.
    "network_access_enabled",
    # Відкриття тек на ПК операторів (протокол kmill-folder://). "1"/"". Увімкнено
    # → сервер віддає мережевому клієнту протокол-посилання, і кнопка «Відкрити
    # папку» відкриває теку в Провіднику на ПК оператора (потрібен помічник).
    "network_folder_open",
    # ПІН розділу «Виробіток»: один код на розділ, тримається до кінця сесії.
    # Порожньо/не задано = розділ відкритий будь-якому оператору, що ввійшов.
    "vyrobitok_pin",
    # Нові правила підрахунку «Виробітку» (22.11.26, services/vyrobitok_rows.py):
    # "1" — увімкнено; не задано = старі. Вмикає адмін на екрані після звірки.
    "vyrobitok_rules_v2",
    # Сирі знімки вкладок Google-таблиці (app/sheet_backup.py). Страховка для
    # відновлення самої таблиці, коли адмін почистив старі дні з Google.
    # sheet_backup_enabled: "1"/"" — авто-знімок увімкнено (дефолт увімкнено).
    # sheet_backup_interval_hours: як часто фоновий прохід перевіряє й знімає
    # (число годин; дефолт 6).
    "sheet_backup_enabled",
    "sheet_backup_interval_hours",
    # QC-чеклист на видачі (app/services/handout_qc.py): "1" — питати три
    # звірки перед «знайдено», порожньо/не задано — один клік, як було.
    # Дефолт свідомо ВИМКНЕНО: це зміна процесу, рішення власника.
    "handout_qc_checklist",
    # Зведення листів Конвеєра в один рядок (app/services/mail_merge.py): "1" —
    # листи одного клієнта й кольору з однієї теки й тим самим Sum3D стають
    # однією роботою з сумою кількості. Дефолт ВИМКНЕНО — рішення власника.
    "mail_merge_folder_rows",
    # Власне вікно-сповіщення KuubMill (app/services/desktop_popup.py, 05.10.26):
    # увімкнено, події, монітор, кут або своє місце (x,y), скільки висить
    # (0 = до кліку). Налаштування ПК цеху — вікно малюється на ньому.
    "desktop_popup_enabled",
    "desktop_popup_events",
    "desktop_popup_anchor",
    "desktop_popup_monitor",
    "desktop_popup_xy",
    "desktop_popup_seconds",
    # Результат дзеркалення знімків бази (app/backup_mirror.py). Не поле форми,
    # а штамп: коли друга копія востаннє СПРАЦЮВАЛА і чим скінчилась остання
    # спроба. Саме звідси фарбується плита «Резервна копія» — з підтвердженого
    # сигналу, а не з кількості файлів у теці (аудит 08.09.26).
    "backup_mirror_last_ok",
    "backup_mirror_last_error",
    # Звірка «після оновлення нічого не зникло» (app/services/health_snapshot.py):
    # health_snapshot_before — JSON-знімок кількості рядків, знятий ПЕРЕД
    # встановленням оновлення; health_snapshot_report — результат звірки після
    # першого старту нової версії, який показує «Стан системи».
    "health_snapshot_before",
    "health_snapshot_report",
    "stats_work_frame",  # робочі години статистики: перший день-останній-початок-кінець
    # Сторож вимкнення ПК (app/services/power_watch.py): мітка «живий» раз на
    # хвилину, мітка штатного виходу й остання перерва для меню бота.
    "app_alive_at",
    "app_clean_exit_at",
    "power_last_outage",
    # Екран «Фрези» (app/services/tool_watch.py, tool_changes.py, tool_import.py):
    # верстати під наглядом, правила «що вважати заміною», таблиця історії
    # і звіт її останнього перенесення.
    "tool_watch_machines",
    "tool_change_rules",
    "tool_sheet_id",
    "tool_import_report", "tool_sheet_write", "tool_sheet_report", "tool_settings_access",
}

SETTING_KEYS = {field.key for field in SETTING_FIELDS} | PREFERENCE_KEYS


def get_setting(session: Session, key: str) -> Optional[str]:
    row = session.get(AppSetting, key)
    if row is None or row.value_encrypted is None:
        return None
    try:
        return decrypt_value(row.value_encrypted)
    except InvalidToken:
        # Значення збережене іншим ключем шифрування (master.key змінився —
        # напр. переїзд теки даних або нова інсталяція). Розшифрувати
        # неможливо, тож поводимось як «не задано»: застосунок працює далі,
        # а не падає в 500 на кожному роуті. Секрет доведеться ввести заново.
        # Попередження — ОДИН раз на ключ за процес: get_setting кличуть на
        # кожен запит, і лог Kuubek-PC 07–08.09.26 став тисячами однакових
        # рядків, за якими не видно справжніх подій.
        if key not in _unreadable_warned:
            _unreadable_warned.add(key)
            logger.warning(
                "Не вдалося розшифрувати налаштування «%s» — ключ шифрування "
                "змінився; вважаю значення незаданим (далі не повторюю)",
                key,
            )
        return None


# Ключі, про які вже попереджено в цьому процесі (див. get_setting).
_unreadable_warned: set[str] = set()


def setting_unreadable(session: Session, key: str) -> bool:
    """Значення в базі Є, але поточним ключем не розшифровується.

    Відрізняє «секрет не заданий» від «заданий, але ключ шифрування змінився» —
    щоб екран активації показав правильне повідомлення (ввести ключ заново), а
    не «не активовано».
    """
    row = session.get(AppSetting, key)
    if row is None or row.value_encrypted is None:
        return False
    try:
        decrypt_value(row.value_encrypted)
        return False
    except InvalidToken:
        return True


def get_all_settings(session: Session) -> dict[str, Optional[str]]:
    return {field.key: get_setting(session, field.key) for field in SETTING_FIELDS}


# Ключі гейта розділів (app/services/section_gate.py): стан і аудиторія на
# КОЖЕН керований розділ. Перелічувати їх поіменно тут довелось поки розділ був
# один; на дванадцяти це двадцять чотири рядки, які треба тримати синхронними з
# чужим реєстром — і рівно про це забувають. Тому ключ пізнається за
# префіксом, а справжня перевірка «чи існує такий розділ» лишається там, де їй
# і місце: `set_section_state`/`set_section_audience` звіряються з `SECTIONS`.
_SECTION_KEY_PREFIXES = ("section_state:", "section_audience:", "section_users:")


def _is_section_key(key: str) -> bool:
    return key.startswith(_SECTION_KEY_PREFIXES)


# Вибір ОДНОГО оператора, що живе кілька годин і не вартий стовпця в `users`:
# «у вихідні приймаю листи на понеділок» (`services/mail_accept_day.py`).
# Ключ — префікс + id оператора; значення — назва цільової вкладки.
USER_KEY_PREFIX_ACCEPT_DAY = "mail_accept_day:"
_USER_KEY_PREFIXES = (USER_KEY_PREFIX_ACCEPT_DAY,)


def set_setting(session: Session, key: str, value: str) -> None:
    if (
        key not in SETTING_KEYS
        and not _is_section_key(key)
        and not key.startswith(_USER_KEY_PREFIXES)
    ):
        raise ValueError(f"unknown setting key: {key}")
    row = session.get(AppSetting, key)
    encrypted = encrypt_value(value)
    if row is None:
        session.add(AppSetting(key=key, value_encrypted=encrypted))
    else:
        row.value_encrypted = encrypted
    # Значення перезаписано поточним ключем — наступний збій розшифрування
    # буде новою подією, про яку варто попередити знову.
    _unreadable_warned.discard(key)


_SHEET_URL_ID_RE = re.compile(r"/spreadsheets/d/([A-Za-z0-9_-]{20,})")


def extract_sheet_id(raw: str) -> str:
    """Accept either a bare Sheet ID or the whole URL from the address bar.

    Operators copy the browser URL, not the id buried inside it — pasting
    "https://docs.google.com/spreadsheets/d/<id>/edit#gid=0" used to be saved
    verbatim and every later call failed with an unhelpful "no access". Pull the
    id out when it's a URL, otherwise return the input untouched (trimmed), so a
    plain id keeps working exactly as before.
    """
    value = (raw or "").strip()
    match = _SHEET_URL_ID_RE.search(value)
    return match.group(1) if match else value


def get_google_sheet_id(session: Session) -> str:
    return get_setting(session, "google_sheet_id") or GOOGLE_SHEET_ID


def get_service_account_email(session: Session) -> Optional[str]:
    """`client_email` out of the saved service-account JSON — the address the
    spreadsheet must be shared with. Shown on the settings screen because
    otherwise there is no way for the operator to know what to paste into
    Google's Share dialog. Returns None if nothing is saved or the JSON is
    unparseable; the caller just hides the hint then."""
    content = get_setting(session, "google_service_account_json")
    if not content:
        return None
    try:
        return json.loads(content).get("client_email") or None
    except (ValueError, AttributeError):
        return None


def get_google_service_account_json(session: Session) -> Optional[str]:
    """Returns JSON content if set via the settings screen, else None.

    Callers should fall back to reading GOOGLE_SERVICE_ACCOUNT_JSON as a file
    path (the .env-based bootstrap mode) when this returns None.
    """
    return get_setting(session, "google_service_account_json")


def get_export_folder_path(session: Session) -> str:
    return get_setting(session, "export_folder_path") or EXPORT_FOLDER_PATH


# Попередня тека спулу — пишеться сама, коли адмін міняє налаштування
# (routers/settings/overview.post_settings). Файли, скачані ДО зміни, лишаються
# там, де були (їхні шляхи збережені у вкладеннях), тож стара тека мусить
# лишатися ДОВІРЕНОЮ для прев'ю STL і «Відкрити папку».
MAIL_SPOOL_PREV_KEY = "mail_attachments_path_prev"


def get_mail_attachments_path(session: Session) -> str:
    """Тека спулу пошти: з налаштувань або стандартна тека програми."""
    return (get_setting(session, "mail_attachments_path") or "").strip() or str(MAIL_ATTACHMENTS_PATH)


def mail_spool_root_map(session: Session) -> dict[str, str]:
    """Корені спулу для перевірок доступу: {ключ: шлях}. `mail` — поточна тека;
    `mail_default` — стандартна, `mail_prev` — попередня налаштована (лише коли
    відрізняються від поточної): у них лежать файли листів, скачаних до зміни."""
    current = get_mail_attachments_path(session)
    roots = {"mail": current}
    default = str(MAIL_ATTACHMENTS_PATH)
    if default and default != current:
        roots["mail_default"] = default
    prev = (get_setting(session, MAIL_SPOOL_PREV_KEY) or "").strip()
    if prev and prev not in (current, default):
        roots["mail_prev"] = prev
    return roots


def get_machine_calibration_path(session: Session) -> str:
    """Тека калібрувальних кадрів верстатів. Порожньо = типова тека застосунку.

    Виведена в інтерфейс (Налаштування → Верстати) з практичної причини:
    кадри збираються сотнями, а на цеховому ПК системний диск буває тісний —
    оператор має мати змогу відвести під них іншу теку, не лізучи в змінні
    середовища.
    """
    return get_setting(session, "machine_calibration_path") or MACHINE_CALIBRATION_PATH


def get_technician_files_path(session: Session) -> Optional[str]:
    return get_setting(session, "technician_files_path")


def get_day_rollover_time(session: Session) -> Optional[str]:
    """Межа робочого дня («HH:MM»). Порожньо = типова 07:30."""
    return get_setting(session, "day_rollover_time")


def get_sum3d_projects_path(session: Session) -> Optional[str]:
    """Тека проєктів Sum3D (Cam-work). None/порожньо = функція вимкнена."""
    return get_setting(session, "sum3d_projects_path")


def get_imap_login(session: Session) -> Optional[str]:
    return get_setting(session, "imap_login")


def get_imap_password(session: Session) -> Optional[str]:
    return get_setting(session, "imap_password")


def get_license_key(session: Session) -> Optional[str]:
    return get_setting(session, "license_key")


def get_google_auth_mode(session: Session) -> str:
    """"service_account" (default, JSON key) or "oauth" (personal Google
    account sign-in) — which credentials app/sheets.py should build."""
    return get_setting(session, "google_auth_mode") or "service_account"


def get_google_oauth_client_json(session: Session) -> Optional[str]:
    return get_setting(session, "google_oauth_client_json")


def get_google_oauth_refresh_token(session: Session) -> Optional[str]:
    return get_setting(session, "google_oauth_refresh_token")


def get_mail_default_material(session: Session) -> Optional[str]:
    """Material name the mail triage assumes for a milling letter with no
    material signal (e.g. «Цирконій»), or None/"" when the rule is off."""
    value = get_setting(session, "mail_default_material")
    return value or None


def set_mail_default_material(session: Session, value: str | None) -> None:
    set_setting(session, "mail_default_material", (value or "").strip())


def get_mail_download_all(session: Session) -> bool:
    """True → auto-download attachments for every incoming letter (not only
    whitelisted senders). Default False keeps the current selective behaviour."""
    return get_setting(session, "mail_download_all") == "1"


def set_mail_download_all(session: Session, value: bool) -> None:
    set_setting(session, "mail_download_all", "1" if value else "")


# ── Сирі знімки вкладок Google-таблиці (app/sheet_backup.py) ────────────────
SHEET_BACKUP_INTERVAL_DEFAULT_HOURS = 6
SHEET_BACKUP_INTERVAL_MIN_HOURS = 1
SHEET_BACKUP_INTERVAL_MAX_HOURS = 168  # тиждень — далі втрачається сенс «свіжий день»


def get_sheet_backup_enabled(session: Session) -> bool:
    """Чи авто-знімки вкладок увімкнено. Дефолт — увімкнено (страховка має
    працювати з коробки; вимикач для того, хто свідомо не хоче)."""
    value = get_setting(session, "sheet_backup_enabled")
    return value != ""  # None (не задано) і "1" → увімкнено; "" → вимкнено


def set_sheet_backup_enabled(session: Session, value: bool) -> None:
    set_setting(session, "sheet_backup_enabled", "1" if value else "")


def get_sheet_backup_interval_hours(session: Session) -> int:
    """Період фонового проходу знімання, години. Некоректне/незадане → дефолт,
    поза межами → підрізається у [MIN, MAX]."""
    raw = get_setting(session, "sheet_backup_interval_hours")
    try:
        hours = int((raw or "").strip())
    except (ValueError, TypeError):
        return SHEET_BACKUP_INTERVAL_DEFAULT_HOURS
    return max(
        SHEET_BACKUP_INTERVAL_MIN_HOURS,
        min(SHEET_BACKUP_INTERVAL_MAX_HOURS, hours),
    )


def set_sheet_backup_interval_hours(session: Session, hours: int) -> None:
    clamped = max(
        SHEET_BACKUP_INTERVAL_MIN_HOURS,
        min(SHEET_BACKUP_INTERVAL_MAX_HOURS, int(hours)),
    )
    set_setting(session, "sheet_backup_interval_hours", str(clamped))


# ── Спливаючі сповіщення ────────────────────────────────────────────────
# Which system triggers may pop a toast. Each entry is (key, label, level,
# default_on) — the settings screen renders straight from this list, so adding a
# trigger here is the only step needed to expose it. `level` drives colour and
# lifetime client-side: "crit" never auto-dismisses.
NOTIFY_EVENTS: tuple[tuple[str, str, str, bool], ...] = (
    ("offline", "Втрачено зв'язок із застосунком", "crit", True),
    ("sheet_error", "Google Таблиця не відповідає", "crit", True),
    ("mail_error", "Пошта (IMAP) не відповідає", "crit", True),
    ("sheet_recovered", "Зв'язок відновлено", "ok", True),
    # «Нові роботи в таблиці» СВІДОМО вимкнено на цьому етапі (рішення власника
    # 05.09.26). Тост рахував приріст РОЗМІРУ ЧЕРГИ (`orders` = status != видано),
    # а не факт створення роботи. Тому будь-яке повернення «видано»→«нове» —
    # логіст повернув синю заливку, оператор зняв галочку — роздувало лічильник
    # і показувало «N нових робіт», яких немає. Прибрано зі списку (а не лишено
    # вимкненою галочкою), щоб фіча, яка дає хибні спрацювання, не була доступна
    # для випадкового ввімкнення, поки лічильник не рахуватиме появу роботи, а
    # не розмір черги. Повернути = додати рядок назад + полагодити підрахунок.
    # ("new_orders", "Нові роботи в таблиці", "info", True),
    # Scrap prevention: a technician correcting a row the operator may already
    # be milling. Defaults ON and is a warning, not info — this is the one the
    # operator must not scroll past.
    ("sheet_changed", "Технік змінив роботу в таблиці", "warn", True),
    ("new_mail", "Нові листи в тріажі", "info", True),
    # Записка передачі зміни. Рівень warn, поруч із «Технік змінив роботу»:
    # це те, що написав колега, який уже пішов, і перепитати нема в кого.
    # Чесна межа: тост ловить лише появу записки при вже відкритому
    # застосунку. Носій фічі — картка на черзі й бейдж у рейці, бо вони
    # правильні й на холодному завантаженні. Див. app.js::initNotifyTriggers.
    ("shift", "Нова записка передачі зміни", "warn", True),
    ("update_available", "Доступне оновлення", "warn", True),
    # ── Додано 08.09.26 разом зі стилем «Аврора» ──────────────────────────
    # «Можна брати» — це НЕ повернення прибраного `new_orders`. Той рахував
    # РОЗМІР черги (status != видано) і роздувався від будь-якого повернення
    # «видано»→«нове». Цей рахує стан готовності: job_code заповнений і Sum3D
    # порожній (§5 CLAUDE.md). Приріст = технік доклав шлях до папки, тобто
    # рівно та подія, якої чекає оператор. Хибно зрости може лише коли хтось
    # СТИРАЄ Sum3D у таблиці, а це і є свідоме повернення роботи в чергу —
    # оператор має про нього знати.
    ("ready_to_take", "Роботу можна брати (технік здав)", "info", True),
    # Рядок зник із таблиці. `archived_at` ставиться ЛИШЕ коли рядок не
    # знайшовся у вкладці (sync.py:955) — retention нічого не штампує, він
    # фільтрує чергу за датою. Тому приріст = хтось прибрав рядок, а не
    # «робота постаріла».
    ("row_deleted", "Рядок видалено з таблиці", "warn", True),
)
NOTIFY_EVENT_KEYS = {key for key, _, _, _ in NOTIFY_EVENTS}
# «aurora» — вигляд 08.09.26: картка-скло для подій ззовні, нижня стрічка для
# підтверджень власних дій, світна кромка для збоїв. «glass» і «card»
# лишаються доступними і працюють точно як раніше (одна колонка тостів).
NOTIFY_STYLES = {"glass", "card", "aurora"}
NOTIFY_POSITIONS = {"tc", "tr", "br", "bl"}
DEFAULT_NOTIFY_STYLE = "glass"
DEFAULT_NOTIFY_POSITION = "tc"


def get_notify_style(session: Session) -> str:
    """Popup look: "glass" (default) or "card"."""
    value = (get_setting(session, "notify_style") or "").strip()
    return value if value in NOTIFY_STYLES else DEFAULT_NOTIFY_STYLE


def get_notify_position(session: Session) -> str:
    """Where popups appear: tc/tr/br/bl (top-centre by default)."""
    value = (get_setting(session, "notify_position") or "").strip()
    return value if value in NOTIFY_POSITIONS else DEFAULT_NOTIFY_POSITION


def get_notify_events(session: Session) -> set[str]:
    """Enabled triggers. Unset → the per-event defaults; an explicitly saved
    empty string → nothing enabled (the operator turned everything off, which
    must not silently fall back to the defaults)."""
    raw = get_setting(session, "notify_events")
    if raw is None:
        return {key for key, _, _, on in NOTIFY_EVENTS if on}
    return {part for part in (p.strip() for p in raw.split(",")) if part in NOTIFY_EVENT_KEYS}


def set_notify_prefs(
    session: Session, *, style: str, position: str, events: set[str] | list[str]
) -> None:
    set_setting(session, "notify_style", style if style in NOTIFY_STYLES else DEFAULT_NOTIFY_STYLE)
    set_setting(
        session,
        "notify_position",
        position if position in NOTIFY_POSITIONS else DEFAULT_NOTIFY_POSITION,
    )
    kept = [key for key, _, _, _ in NOTIFY_EVENTS if key in set(events)]
    set_setting(session, "notify_events", ",".join(kept))


# ── Пічки спікання ──────────────────────────────────────────────────────────
# Самі пічки живуть у таблиці `furnaces` (назва, адреса, порт, вимикач, свій
# пароль). Тут лишається лише СПІЛЬНИЙ пароль: він заводський, один на модель,
# і пічка без власного відкривається саме ним.


def get_furnace_vnc_password(session: Session) -> Optional[str]:
    return get_setting(session, "furnace_vnc_password")


def get_machine_vnc_password(session: Session) -> Optional[str]:
    """Спільний view-only пароль VNC верстатів (окремий від пічного:
    сервери різні — UltraVNC на ПК верстатів проти вбудованого в піч)."""
    return get_setting(session, "machine_vnc_password")


def get_furnace_background(session: Session) -> bool:
    """Чи показувати фотографію пічки фоном екрана «Пічки».

    Увімкнено за замовчуванням: фон приглушений і не заважає. Але вимикач
    існує не для краси — екран стоїть біля верстатів, і якщо комусь картинка
    заважає читати числа, вона має зникати одним кліком, а не обговоренням.
    """
    value = get_setting(session, "furnace_background")
    return True if value is None else value == "1"


def set_furnace_background(session: Session, value: bool) -> None:
    set_setting(session, "furnace_background", "1" if value else "")
