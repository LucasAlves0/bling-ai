"""Empresas, unidades, usuários e vínculos.

Revisão: 0001
Anterior: nenhuma
"""

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "companies",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("deactivated_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("btrim(name) <> ''", name=op.f("ck_companies_name_filled")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_companies")),
    )
    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("email", sa.String(length=254), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("deactivated_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("btrim(name) <> ''", name=op.f("ck_users_name_filled")),
        sa.CheckConstraint(
            "email = lower(btrim(email)) AND position('@' in email) > 1", name=op.f("ck_users_email_normalized")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_users")),
        sa.UniqueConstraint("email", name=op.f("uq_users_email")),
    )
    op.create_table(
        "company_memberships",
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("deactivated_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["company_id"], ["companies.id"], name=op.f("fk_company_memberships_companies"), ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_company_memberships_users"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("company_id", "user_id", name=op.f("pk_company_memberships")),
    )
    op.create_index(op.f("ix_company_memberships_user_id"), "company_memberships", ["user_id"], unique=False)
    op.create_table(
        "units",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("deactivated_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("btrim(name) <> ''", name=op.f("ck_units_name_filled")),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], name=op.f("fk_units_companies"), ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_units")),
        sa.UniqueConstraint("company_id", "id", name=op.f("uq_units_company_id_id")),
    )
    op.create_index(
        "uq_units_company_id_lower_name", "units", ["company_id", sa.literal_column("lower(name)")], unique=True
    )
    op.create_table(
        "unit_memberships",
        sa.Column("unit_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("deactivated_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["company_id", "unit_id"],
            ["units.company_id", "units.id"],
            name=op.f("fk_unit_memberships_units"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["company_id", "user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            name=op.f("fk_unit_memberships_company_memberships"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("unit_id", "user_id", name=op.f("pk_unit_memberships")),
    )
    op.create_index(
        op.f("ix_unit_memberships_company_id_user_id"), "unit_memberships", ["company_id", "user_id"], unique=False
    )


def downgrade() -> None:
    # Desfazer aqui é apagar as tabelas. Com cadastros, o caminho é restaurar um backup em outro banco.
    # O bloqueio vem antes da pergunta: ninguém grava entre a resposta e a exclusão.
    op.execute("LOCK TABLE companies, users IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT FROM companies) OR EXISTS (SELECT FROM users)")):
        raise RuntimeError("Há cadastros no banco: a reversão os apagaria. Veja docs/DATABASE.md.")
    op.drop_index(op.f("ix_unit_memberships_company_id_user_id"), table_name="unit_memberships")
    op.drop_table("unit_memberships")
    op.drop_index("uq_units_company_id_lower_name", table_name="units")
    op.drop_table("units")
    op.drop_index(op.f("ix_company_memberships_user_id"), table_name="company_memberships")
    op.drop_table("company_memberships")
    op.drop_table("users")
    op.drop_table("companies")
