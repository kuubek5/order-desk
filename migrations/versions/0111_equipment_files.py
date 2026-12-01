"""Обладнання Ф3: сховища й архів файлів з копіями.

Revision ID: 0111_equipment_files
Revises: 0110_equipment_plans

Нові таблиці `storage_targets` (основне + дзеркало, шляхи задає адмін),
`equipment_files` (версії файлів), `file_replicas` (копія × сховище, стан
звірки sha256) і `equipment_file_events` (хто додав / скачав / прибрав).
Наявних даних не чіпає.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0111_equipment_files"
down_revision: str | None = "0110_equipment_plans"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    if "storage_targets" not in tables:
        op.create_table(
            "storage_targets",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("name", sa.String(80), nullable=False),
            sa.Column("path", sa.String(400), nullable=False),
            sa.Column("role", sa.String(10), nullable=False, server_default="mirror"),
            sa.Column("enabled", sa.Boolean(), nullable=False, server_default="1"),
            sa.Column("last_probe_at", sa.DateTime(), nullable=True),
            sa.Column("last_probe_ok", sa.Boolean(), nullable=False, server_default="0"),
            sa.Column("last_probe_detail", sa.String(400), nullable=False, server_default=""),
            sa.Column("free_bytes", sa.Integer(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("created_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=True),
            sa.Column("updated_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        )
    if "equipment_files" not in tables:
        op.create_table(
            "equipment_files",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("equipment_id", sa.Integer(), sa.ForeignKey("equipment.id"), nullable=False),
            sa.Column("category", sa.String(20), nullable=False),
            sa.Column("name", sa.String(255), nullable=False),
            sa.Column("note", sa.String(300), nullable=False, server_default=""),
            sa.Column("size", sa.Integer(), nullable=True),
            sa.Column("sha256", sa.String(64), nullable=False, server_default=""),
            sa.Column("rel_path", sa.String(600), nullable=False),
            sa.Column("source", sa.String(10), nullable=False, server_default="upload"),
            sa.Column("before_update", sa.Boolean(), nullable=False, server_default="0"),
            sa.Column("ingest_from", sa.String(600), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("created_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("removed_at", sa.DateTime(), nullable=True),
            sa.Column("removed_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        )
        op.create_index("ix_equipment_files_equipment_id", "equipment_files", ["equipment_id"])
    if "file_replicas" not in tables:
        op.create_table(
            "file_replicas",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("file_id", sa.Integer(), sa.ForeignKey("equipment_files.id"), nullable=False),
            sa.Column("storage_id", sa.Integer(), sa.ForeignKey("storage_targets.id"), nullable=False),
            sa.Column("state", sa.String(12), nullable=False, server_default="copying"),
            sa.Column("checked_at", sa.DateTime(), nullable=True),
            sa.Column("detail", sa.String(400), nullable=False, server_default=""),
            sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
            sa.UniqueConstraint("file_id", "storage_id", name="uq_file_replica"),
        )
        op.create_index("ix_file_replicas_file_id", "file_replicas", ["file_id"])
        op.create_index("ix_file_replicas_storage_id", "file_replicas", ["storage_id"])
    if "equipment_file_events" not in tables:
        op.create_table(
            "equipment_file_events",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("file_id", sa.Integer(), sa.ForeignKey("equipment_files.id"), nullable=False),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("action", sa.String(12), nullable=False),
            sa.Column("at", sa.DateTime(), nullable=False),
            sa.Column("detail", sa.String(300), nullable=False, server_default=""),
        )
        op.create_index("ix_equipment_file_events_file_id", "equipment_file_events", ["file_id"])


def downgrade() -> None:
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    if "equipment_file_events" in tables:
        op.drop_index("ix_equipment_file_events_file_id", table_name="equipment_file_events")
        op.drop_table("equipment_file_events")
    if "file_replicas" in tables:
        op.drop_index("ix_file_replicas_storage_id", table_name="file_replicas")
        op.drop_index("ix_file_replicas_file_id", table_name="file_replicas")
        op.drop_table("file_replicas")
    if "equipment_files" in tables:
        op.drop_index("ix_equipment_files_equipment_id", table_name="equipment_files")
        op.drop_table("equipment_files")
    if "storage_targets" in tables:
        op.drop_table("storage_targets")
