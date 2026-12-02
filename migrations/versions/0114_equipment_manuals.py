"""Обладнання: посібники виробника, спільні для моделі верстата.

Revision ID: 0114_equipment_manuals
Revises: 0113_agent_copy_defaults

Власник 02.12.26: «мануали розібрати, які до яких станків відносяться, і
прикріпити до верстата; дати можливість додати мануал; зручний перегляд PDF».

* `equipment_files.equipment_id` стає необов'язковим: посібник — ОДИН файл
  архіву на всі верстати моделі (байти не дублюються), у тих самих сховищах
  із sha256 і дзеркалом;
* нова таблиця `equipment_manuals`: назва, моделі, покоління ПЗ, тип
  (оператор / сервіс / калібрування / мережа), мова, редакція.

Наявні файли не змінюються. Відкат прибирає облік посібників (файли в
сховищах лишаються на місці — їх видно й без KuubMill).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0114_equipment_manuals"
down_revision: str | None = "0113_agent_copy_defaults"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _nullable(bind) -> bool:
    cols = {c["name"]: c for c in sa.inspect(bind).get_columns("equipment_files")}
    return bool(cols["equipment_id"]["nullable"])


def upgrade() -> None:
    bind = op.get_bind()
    if not _nullable(bind):
        with op.batch_alter_table("equipment_files") as batch:
            batch.alter_column("equipment_id", existing_type=sa.Integer(), nullable=True)
    if "equipment_manuals" not in set(sa.inspect(bind).get_table_names()):
        op.create_table(
            "equipment_manuals",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("file_id", sa.Integer(), sa.ForeignKey("equipment_files.id"), nullable=False, unique=True),
            sa.Column("title", sa.String(200), nullable=False),
            sa.Column("models", sa.String(200), nullable=False, server_default=""),
            sa.Column("software", sa.String(20), nullable=False, server_default=""),
            sa.Column("kind", sa.String(20), nullable=False, server_default="operator"),
            sa.Column("language", sa.String(8), nullable=False, server_default="en"),
            sa.Column("edition", sa.String(40), nullable=False, server_default=""),
            sa.Column("page_offset", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("created_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=True),
        )


def downgrade() -> None:
    bind = op.get_bind()
    if "equipment_manuals" in set(sa.inspect(bind).get_table_names()):
        op.drop_table("equipment_manuals")
    # Спільні файли без обладнання старій схемі невідомі — облік їх прибирається.
    shared = "(SELECT id FROM equipment_files WHERE equipment_id IS NULL)"
    op.execute(f"DELETE FROM file_replicas WHERE file_id IN {shared}")
    op.execute(f"DELETE FROM equipment_file_events WHERE file_id IN {shared}")
    op.execute("DELETE FROM equipment_files WHERE equipment_id IS NULL")
    if _nullable(bind):
        with op.batch_alter_table("equipment_files") as batch:
            batch.alter_column("equipment_id", existing_type=sa.Integer(), nullable=False)
