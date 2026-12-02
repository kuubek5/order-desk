"""Обладнання Ф4: автокопія тек програми верстата агентом.

Revision ID: 0112_equipment_agent_copy
Revises: 0111_equipment_files

Нова таблиця `equipment_agent_copies`: на обладнання — чи ввімкнено, які теки
(задає адмін), чи брати сертифікати, як часто, і чим закінчилась остання
спроба. Наявних даних не чіпає; за замовчуванням усе вимкнено.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0112_equipment_agent_copy"
down_revision: str | None = "0111_equipment_files"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    if "equipment_agent_copies" in tables:
        return
    op.create_table(
        "equipment_agent_copies",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("equipment_id", sa.Integer(), sa.ForeignKey("equipment.id"), nullable=False, unique=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default="0"),
        sa.Column("folders", sa.Text(), nullable=False, server_default=""),
        sa.Column("with_certs", sa.Boolean(), nullable=False, server_default="1"),
        sa.Column("interval_days", sa.Integer(), nullable=False, server_default="7"),
        sa.Column("last_try_at", sa.DateTime(), nullable=True),
        sa.Column("last_ok_at", sa.DateTime(), nullable=True),
        sa.Column("last_state", sa.String(10), nullable=False, server_default=""),
        sa.Column("last_note", sa.String(400), nullable=False, server_default=""),
        sa.Column("last_digest", sa.String(64), nullable=False, server_default=""),
        sa.Column("last_cert_digest", sa.String(64), nullable=False, server_default=""),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.Column("updated_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
    )


def downgrade() -> None:
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    if "equipment_agent_copies" in tables:
        op.drop_table("equipment_agent_copies")
