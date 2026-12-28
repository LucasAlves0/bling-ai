"""Revisão só de teste: coluna nova, preenchida a partir dos dados que já existem."""

from pathlib import Path

import sqlalchemy as sa
from alembic import op

REAL = Path(__file__).parents[3] / "app/database/migrations/versions"

revision = "t001"
# Sempre depois da última de verdade: com um número fixo aqui, uma migração nova criaria duas pontas.
down_revision = max(path.name[:4] for path in REAL.glob("0*.py"))
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("companies", sa.Column("short_name", sa.String(20)))
    op.execute("UPDATE companies SET short_name = left(name, 20)")
    op.alter_column("companies", "short_name", nullable=False)


def downgrade() -> None:
    op.drop_column("companies", "short_name")
