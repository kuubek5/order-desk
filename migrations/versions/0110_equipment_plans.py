"""Обладнання Ф2: регламент ТО і денні лічильники з телеметрії.

Revision ID: 0110_equipment_plans
Revises: 0109_equipment

Нові таблиці `maintenance_plans` (пункти регламенту, спершу чернетки) і
`equipment_runtime_days` (години / цикли / шари за день, згорнуті з показів,
які самі живуть лише 30 днів) плюс `maintenance_entries.plan_id` — який пункт
закрив запис журналу. Наявних даних не чіпає.

`plan_id` додається без зовнішнього ключа: SQLite не вміє ALTER з обмеженням,
а нова база отримує його з моделі (`create_all`).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0110_equipment_plans"
down_revision: str | None = "0109_equipment"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    if "maintenance_plans" not in tables:
        op.create_table(
            "maintenance_plans",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("equipment_id", sa.Integer(), sa.ForeignKey("equipment.id"), nullable=False),
            sa.Column("title", sa.String(200), nullable=False),
            sa.Column("measure", sa.String(12), nullable=False, server_default="days"),
            sa.Column("interval", sa.Float(), nullable=False),
            sa.Column("warn_before", sa.Float(), nullable=False, server_default="0"),
            sa.Column("instruction", sa.Text(), nullable=False, server_default=""),
            sa.Column("state", sa.String(10), nullable=False, server_default="draft"),
            sa.Column("active", sa.Boolean(), nullable=False, server_default="1"),
            sa.Column("start_on", sa.Date(), nullable=True),
            sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("confirmed_at", sa.DateTime(), nullable=True),
            sa.Column("confirmed_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("created_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=True),
            sa.Column("updated_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        )
        op.create_index("ix_maintenance_plans_equipment_id", "maintenance_plans", ["equipment_id"])
    if "equipment_runtime_days" not in tables:
        op.create_table(
            "equipment_runtime_days",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("equipment_id", sa.Integer(), sa.ForeignKey("equipment.id"), nullable=False),
            sa.Column("day", sa.Date(), nullable=False),
            sa.Column("unit", sa.String(12), nullable=False),
            sa.Column("value", sa.Float(), nullable=False, server_default="0"),
            sa.Column("hours_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("known", sa.Boolean(), nullable=False, server_default="1"),
            sa.Column("computed_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("equipment_id", "day", "unit", name="uq_equipment_runtime_day"),
        )
        op.create_index("ix_equipment_runtime_days_equipment_id", "equipment_runtime_days", ["equipment_id"])
    if "maintenance_entries" in tables:
        columns = {c["name"] for c in inspector.get_columns("maintenance_entries")}
        if "plan_id" not in columns:
            op.add_column("maintenance_entries", sa.Column("plan_id", sa.Integer(), nullable=True))
            op.create_index("ix_maintenance_entries_plan_id", "maintenance_entries", ["plan_id"])


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    if "maintenance_entries" in tables:
        columns = {c["name"] for c in inspector.get_columns("maintenance_entries")}
        if "plan_id" in columns:
            op.drop_index("ix_maintenance_entries_plan_id", table_name="maintenance_entries")
            with op.batch_alter_table("maintenance_entries") as batch:
                batch.drop_column("plan_id")
    if "equipment_runtime_days" in tables:
        op.drop_index("ix_equipment_runtime_days_equipment_id", table_name="equipment_runtime_days")
        op.drop_table("equipment_runtime_days")
    if "maintenance_plans" in tables:
        op.drop_index("ix_maintenance_plans_equipment_id", table_name="maintenance_plans")
        op.drop_table("maintenance_plans")
