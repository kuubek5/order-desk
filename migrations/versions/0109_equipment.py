"""Обладнання: паспорт і журнал робіт (EQUIPMENT_BRIEF.md, етап Ф1).

Revision ID: 0109_equipment
Revises: 0108_seed_vivid_zirconia_aliases

Власник 01.12.26: облік ТО й ремонтів верстатів, печей і SLM. Дві нові таблиці,
наявних даних не чіпає. Паспорти створює застосунок сам із `machines` /
`furnaces` при першому відкритті сторінки, не міграція.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0109_equipment"
down_revision: str | None = "0108_seed_vivid_zirconia_aliases"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    if "equipment" not in tables:
        op.create_table(
            "equipment",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("kind", sa.String(12), nullable=False),
            sa.Column("machine_id", sa.Integer(), sa.ForeignKey("machines.id"), nullable=True),
            sa.Column("furnace_id", sa.Integer(), sa.ForeignKey("furnaces.id"), nullable=True),
            sa.Column("name", sa.String(80), nullable=False),
            sa.Column("model", sa.String(120), nullable=False, server_default=""),
            sa.Column("manufacturer", sa.String(120), nullable=False, server_default=""),
            sa.Column("serial_no", sa.String(80), nullable=False, server_default=""),
            sa.Column("year", sa.Integer(), nullable=True),
            sa.Column("commissioned_on", sa.Date(), nullable=True),
            sa.Column("warranty_until", sa.Date(), nullable=True),
            sa.Column("location", sa.String(120), nullable=False, server_default=""),
            sa.Column("status", sa.String(12), nullable=False, server_default="working"),
            sa.Column("note", sa.Text(), nullable=False, server_default=""),
            sa.Column("tracked", sa.Boolean(), nullable=False, server_default="1"),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("created_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=True),
            sa.Column("updated_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.UniqueConstraint("machine_id"),
            sa.UniqueConstraint("furnace_id"),
        )
    if "maintenance_entries" not in tables:
        op.create_table(
            "maintenance_entries",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("equipment_id", sa.Integer(), sa.ForeignKey("equipment.id"), nullable=False),
            sa.Column("root_id", sa.Integer(), nullable=True),
            sa.Column("supersedes_id", sa.Integer(),
                      sa.ForeignKey("maintenance_entries.id"), nullable=True),
            sa.Column("kind", sa.String(16), nullable=False),
            sa.Column("title", sa.String(200), nullable=False, server_default=""),
            sa.Column("description", sa.Text(), nullable=False, server_default=""),
            sa.Column("started_at", sa.DateTime(), nullable=False),
            sa.Column("ended_at", sa.DateTime(), nullable=True),
            sa.Column("downtime_min", sa.Integer(), nullable=True),
            sa.Column("runtime_value", sa.Float(), nullable=True),
            sa.Column("runtime_unit", sa.String(12), nullable=False, server_default=""),
            sa.Column("runtime_manual", sa.Boolean(), nullable=False, server_default="0"),
            sa.Column("performer_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("parts_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("state", sa.String(8), nullable=False, server_default="closed"),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("created_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("deleted_at", sa.DateTime(), nullable=True),
            sa.Column("deleted_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("delete_reason", sa.String(300), nullable=False, server_default=""),
            sa.UniqueConstraint("supersedes_id"),
        )
        op.create_index("ix_maintenance_entries_equipment_id", "maintenance_entries", ["equipment_id"])
        op.create_index("ix_maintenance_entries_root_id", "maintenance_entries", ["root_id"])


def downgrade() -> None:
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    if "maintenance_entries" in tables:
        op.drop_index("ix_maintenance_entries_root_id", table_name="maintenance_entries")
        op.drop_index("ix_maintenance_entries_equipment_id", table_name="maintenance_entries")
        op.drop_table("maintenance_entries")
    if "equipment" in tables:
        op.drop_table("equipment")
