"""Автокопія агентом: типові теки за системою верстата.

Revision ID: 0113_agent_copy_defaults
Revises: 0112_equipment_agent_copy

Рішення власника 02.12.26: теки для копії KuubMill підставляє сам — за тим,
яка програма стоїть на ПК верстата (новий SmartControl чи старий RemiCORE), і
лише ті, що справді є на диску. Дві колонки в `equipment_agent_copies`:
`system` — чиїм профілем заповнено (порожньо = вписано руками) і `skip_ext` —
які розширення не брати (програми й картинки, не налаштування). Наявні рядки
лишаються як є: порожні значення = попередня поведінка.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0113_agent_copy_defaults"
down_revision: str | None = "0112_equipment_agent_copy"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "equipment_agent_copies"
_COLUMNS = (
    ("system", sa.String(20)),
    ("skip_ext", sa.String(400)),
)


def _columns(bind) -> set[str]:
    return {col["name"] for col in sa.inspect(bind).get_columns(_TABLE)}


def upgrade() -> None:
    bind = op.get_bind()
    have = _columns(bind)
    for name, kind in _COLUMNS:
        if name not in have:
            op.add_column(_TABLE, sa.Column(name, kind, nullable=False, server_default=""))


def downgrade() -> None:
    bind = op.get_bind()
    have = _columns(bind)
    for name, _kind in _COLUMNS:
        if name in have:
            with op.batch_alter_table(_TABLE) as batch:
                batch.drop_column(name)
