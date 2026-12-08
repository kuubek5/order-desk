"""Спостерігач за фрезами нових CORiTEC (TOOL_CHANGE_PLAN.md, етап 0).

Revision ID: 0115_machine_tool_watch
Revises: 0114_equipment_manuals

Власник 08.12.26: «фіксувати заміну фрези, коли на станку обнуляють
лічильник». SmartControl тримає лише поточний стан гнізд, тож KuubMill
запам'ятовує останній знімок (`machine_tool_slots`) і пише зміни, що можуть
бути заміною (`machine_tool_events`). Відкат прибирає обидві таблиці — на
верстаті нічого не змінювалось.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0115_machine_tool_watch"
down_revision: str | None = "0114_equipment_manuals"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    if "machine_tool_slots" not in tables:
        op.create_table(
            "machine_tool_slots",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("machine_id", sa.Integer(), sa.ForeignKey("machines.id"), nullable=False),
            sa.Column("place", sa.Integer(), nullable=False),
            sa.Column("sc_row_id", sa.Integer(), nullable=True),
            sa.Column("tool_id", sa.Integer(), nullable=True),
            sa.Column("tool_names", sa.String(80), nullable=False, server_default=""),
            sa.Column("condition", sa.Integer(), nullable=True),
            sa.Column("service_life", sa.Float(), nullable=True),
            sa.Column("remaining", sa.Float(), nullable=True),
            sa.Column("length_um", sa.Float(), nullable=True),
            sa.Column("seen_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("machine_id", "place", name="uq_machine_tool_slot"),
        )
        op.create_index("ix_machine_tool_slots_machine_id", "machine_tool_slots", ["machine_id"])
    if "machine_tool_events" not in tables:
        op.create_table(
            "machine_tool_events",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("machine_id", sa.Integer(), sa.ForeignKey("machines.id"), nullable=False),
            sa.Column("place", sa.Integer(), nullable=False),
            sa.Column("kind", sa.String(80), nullable=False),
            sa.Column("at", sa.DateTime(), nullable=False),
            sa.Column("prev_seen_at", sa.DateTime(), nullable=True),
            sa.Column("before_json", sa.Text(), nullable=False, server_default=""),
            sa.Column("after_json", sa.Text(), nullable=False, server_default=""),
        )
        op.create_index("ix_machine_tool_events_machine_id", "machine_tool_events", ["machine_id"])
        op.create_index("ix_machine_tool_events_at", "machine_tool_events", ["at"])


def downgrade() -> None:
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    if "machine_tool_events" in tables:
        op.drop_index("ix_machine_tool_events_at", table_name="machine_tool_events")
        op.drop_index("ix_machine_tool_events_machine_id", table_name="machine_tool_events")
        op.drop_table("machine_tool_events")
    if "machine_tool_slots" in tables:
        op.drop_index("ix_machine_tool_slots_machine_id", table_name="machine_tool_slots")
        op.drop_table("machine_tool_slots")
