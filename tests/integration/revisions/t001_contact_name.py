"""Revisão só de teste: coluna nova, preenchida a partir dos dados que já existem."""

import sqlalchemy as sa
from alembic import op

revision = "t001"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("companies", sa.Column("short_name", sa.String(20)))
    op.execute("UPDATE companies SET short_name = left(name, 20)")
    op.alter_column("companies", "short_name", nullable=False)


def downgrade() -> None:
    op.drop_column("companies", "short_name")
