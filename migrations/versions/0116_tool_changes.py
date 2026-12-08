"""Екран «Фрези»: довідник типів фрез і журнал замін (TOOL_CHANGE_PLAN.md).

Revision ID: 0116_tool_changes
Revises: 0115_machine_tool_watch

Власник 08.12.26: CRM замість Google-таблиці «Фрезы», історію перенести.
`tool_kinds` — типи фрез, `tool_changes` — заміни (вручну, з таблиці, з
верстата). `machine_tool_slots.run_hours` — лічильник `ActRunTime` старих
RemiCORE. Відкат прибирає лише додане.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0116_tool_changes"
down_revision: str | None = "0115_machine_tool_watch"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    slot_cols = {c["name"] for c in inspector.get_columns("machine_tool_slots")}
    if "run_hours" not in slot_cols:
        with op.batch_alter_table("machine_tool_slots") as batch:
            batch.add_column(sa.Column("run_hours", sa.Float(), nullable=True))
    if "tool_kinds" not in tables:
        op.create_table(
            "tool_kinds",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("name", sa.String(80), nullable=False, unique=True),
            sa.Column("material", sa.String(40), nullable=False, server_default=""),
            sa.Column("sc_names", sa.String(120), nullable=False, server_default=""),
            sa.Column("ini_match", sa.String(200), nullable=False, server_default=""),
            sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("active", sa.Boolean(), nullable=False, server_default="1"),
        )
    if "tool_changes" not in tables:
        op.create_table(
            "tool_changes",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("kind_id", sa.Integer(), sa.ForeignKey("tool_kinds.id"), nullable=True),
            sa.Column("kind_label", sa.String(120), nullable=False, server_default=""),
            sa.Column("machine_id", sa.Integer(), sa.ForeignKey("machines.id"), nullable=True),
            sa.Column("machine_label", sa.String(80), nullable=False, server_default=""),
            sa.Column("changed_at", sa.DateTime(), nullable=False),
            sa.Column("hours", sa.Float(), nullable=True),
            sa.Column("operator", sa.String(40), nullable=False, server_default=""),
            sa.Column("note", sa.String(300), nullable=False, server_default=""),
            sa.Column("source", sa.String(12), nullable=False, server_default="manual"),
            sa.Column("pending", sa.Boolean(), nullable=False, server_default="0"),
            sa.Column("event_id", sa.Integer(), sa.ForeignKey("machine_tool_events.id"), nullable=True),
            sa.Column("import_key", sa.String(60), nullable=True, unique=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("created_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("deleted_at", sa.DateTime(), nullable=True),
            sa.Column("deleted_reason", sa.String(200), nullable=False, server_default=""),
            sa.Column("deleted_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        )
        op.create_index("ix_tool_changes_kind_id", "tool_changes", ["kind_id"])
        op.create_index("ix_tool_changes_changed_at", "tool_changes", ["changed_at"])


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    if "tool_changes" in tables:
        op.drop_index("ix_tool_changes_changed_at", table_name="tool_changes")
        op.drop_index("ix_tool_changes_kind_id", table_name="tool_changes")
        op.drop_table("tool_changes")
    if "tool_kinds" in tables:
        op.drop_table("tool_kinds")
    slot_cols = {c["name"] for c in inspector.get_columns("machine_tool_slots")}
    if "run_hours" in slot_cols:
        with op.batch_alter_table("machine_tool_slots") as batch:
            batch.drop_column("run_hours")
