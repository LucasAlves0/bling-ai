"""Revisão só de teste: altera estrutura e dados e falha no fim."""

from alembic import op

revision = "t002"
down_revision = "t001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE TABLE pela_metade (id int)")
    op.execute("UPDATE users SET name = 'Estragado'")
    op.execute("ALTER TABLE users ADD CONSTRAINT impossivel CHECK (name = 'x')")


def downgrade() -> None:
    op.execute("DROP TABLE pela_metade")
