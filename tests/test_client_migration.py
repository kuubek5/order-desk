"""Confirms migration 0004_add_client_table applies (and reverses) cleanly,
independent of the live app/models.py — same spirit as
tests/test_migration_guard.py's legacy-schema builder, but walking every
migration up to head instead of stopping at 0001_initial.
"""

from pathlib import Path
import sqlite3

from alembic.config import Config
from alembic import command


_ALEMBIC_INI = Path(__file__).resolve().parent.parent / "alembic.ini"

EXPECTED_CLIENT_COLUMNS = {"id", "canonical_name", "phone", "email", "notes", "created_at"}


def _config() -> Config:
    config = Config(str(_ALEMBIC_INI))
    config.set_main_option("script_location", str(_ALEMBIC_INI.parent / "migrations"))
    return config


def test_upgrade_head_creates_clients_table(tmp_path, monkeypatch):
    db_path = tmp_path / "head.db"
    monkeypatch.setenv("DB_PATH", str(db_path))
    command.upgrade(_config(), "head")

    connection = sqlite3.connect(db_path)
    try:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        assert "clients" in tables

        columns = {row[1] for row in connection.execute('PRAGMA table_info("clients")')}
        assert columns == EXPECTED_CLIENT_COLUMNS
    finally:
        connection.close()


def test_downgrade_from_head_drops_clients_table(tmp_path, monkeypatch):
    db_path = tmp_path / "downgrade.db"
    monkeypatch.setenv("DB_PATH", str(db_path))
    config = _config()
    command.upgrade(config, "head")
    command.downgrade(config, "0003_add_email_attachments_status")

    connection = sqlite3.connect(db_path)
    try:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        assert "clients" not in tables
    finally:
        connection.close()


def test_upgrade_from_0003_to_head_is_purely_additive(tmp_path, monkeypatch):
    """Upgrading an existing pre-clients DB must not touch any other table."""
    db_path = tmp_path / "existing.db"
    monkeypatch.setenv("DB_PATH", str(db_path))
    config = _config()
    command.upgrade(config, "0003_add_email_attachments_status")

    connection = sqlite3.connect(db_path)
    tables_before = {
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    }
    connection.close()

    command.upgrade(config, "head")

    connection = sqlite3.connect(db_path)
    try:
        tables_after = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        # 0004 adds clients; 0005 adds the material catalog; 0009 adds mail
        # filter rules; 0021 adds the operator action log; 0023 adds the shift
        # handover notes and their screenshots; 0024 adds the operator's
        # working set; 0025 adds the sintering furnace readings and 0026 the
        # furnaces themselves; 0032 adds the milling machines; 0034 adds the
        # feedback reports and their screenshots; 0043 adds the «Виробіток»
        # tally (monthly settings + cells), 0047 its per-day freeze; 0053 adds
        # the milling-machine readings (the furnaces got theirs back at 0025 —
        # the machine side was display-only until now); 0055 adds the machine
        # link-outage journal; 0061 adds the unknown-screen inbox; 0065 adds the
        # machine memory that outlives an app restart — how long the progress bar
        # has held its number and the last program seen. Both lived only in
        # process memory, so every update made finished machines claim
        # «фрезерує 100 %» for two minutes; 0066 adds the material typing
        # shortcuts (`мл → mono`); 0067 adds the client duplicate-merge decisions
        # for the manual add-work form; 0068 adds the export-folder merge
        # decisions (two folders = one client); 0069 adds the «Що не так» mutes
        # — a known cause (a dying network card) silenced for a set term so the
        # alarm badge stays readable. All purely additive — nothing that existed
        # at 0003 is dropped.
        assert tables_after - tables_before == {
            "clients", "materials", "material_aliases",
            "mail_filter_rules", "mail_filter_categories", "client_sender_memory",
            "action_log", "shift_notes", "shift_note_images", "order_focus",
            "furnace_readings", "furnaces", "machines",
            "feedback", "feedback_images",
            "vyrobitok_months", "vyrobitok_cells", "vyrobitok_days",
            "saved_queue_views",
            "machine_readings",
            "cam_blanks", "cam_blank_orders",
            "machine_link_events",
            "telegram_outbox", "telegram_watch",
            "telegram_members", "telegram_invites",
            "screen_puzzles",
            "machine_memory",
            "material_shortcuts",
            "whats_wrong_mutes",
            "client_merges",
            "folder_merges",
            # Зведені роботи з пошти (0084, 05.10.26).
            "order_emails",
            # Прогноз статистики й нетипові дні (0097, 06.11.26).
            "forecast_snapshots", "stats_anomaly_days",
            # Рішення про факти з листів клієнта (0098, 07.11.26).
            "client_fact_decisions",
            # «Погоджено» сторожа матеріалу (0103, 18.11.26).
            "material_guard_acks",
            # Піч без зв'язку під час спікання (0105, 20.11.26).
            "furnace_outages",
            # Журнал підбору матеріалу й диска (0107, 22.11.26).
            "selection_records",
            # Обладнання: паспорт і журнал робіт (0109, 01.12.26).
            "equipment", "maintenance_entries",
            # Регламент ТО й денні лічильники (0110, Ф2).
            "maintenance_plans", "equipment_runtime_days",
            # Сховища й архів файлів (0111, Ф3).
            "storage_targets", "equipment_files", "file_replicas", "equipment_file_events",
            # Автокопія тек верстата агентом (0112, Ф4).
            "equipment_agent_copies", "equipment_manuals",
            "machine_tool_slots", "machine_tool_events",
            # Екран «Фрези»: типи фрез і журнал замін (0116, 08.12.26).
            "tool_kinds", "tool_changes",
        }
        assert tables_before - tables_after == set()
    finally:
        connection.close()
