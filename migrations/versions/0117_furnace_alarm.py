"""Піч: аварія на табло й обрив циклу — у тих самих повідомленнях CRM.

Revision ID: 0117_furnace_alarm
Revises: 0116_tool_changes

09.12.26 «Бочка» показала червоне вікно «СЛИШКОМ БОЛЬШАЯ ТЕМПЕРАТУРА», потім
«ДАТЧИК ПОВРЕЖДЕН», цикл зупинився на 289-й хвилині з 561 — і KuubMill
мовчав. Записи `furnace_outages` отримують причину: `silent` (піч мовчала,
як і раніше; порожньо в старих рядках), `alarm` (червоне вікно), `aborted`
(RUN → WAIT, коли до кінця програми лишалось чимало).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0117_furnace_alarm"
down_revision: str | None = "0116_tool_changes"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _columns(bind) -> set[str]:
    return {col["name"] for col in sa.inspect(bind).get_columns("furnace_outages")}


def upgrade() -> None:
    bind = op.get_bind()
    have = _columns(bind)
    if "reason" not in have:
        op.add_column("furnace_outages", sa.Column("reason", sa.String(20), nullable=False, server_default=""))
    if "detail" not in have:
        op.add_column("furnace_outages", sa.Column("detail", sa.String(120), nullable=False, server_default=""))


def downgrade() -> None:
    bind = op.get_bind()
    have = _columns(bind)
    with op.batch_alter_table("furnace_outages") as batch:
        for name in ("detail", "reason"):
            if name in have:
                batch.drop_column(name)
