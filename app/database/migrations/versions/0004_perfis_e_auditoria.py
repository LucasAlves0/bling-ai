"""Perfil e permissões adicionais em cada vínculo, último proprietário e trilha administrativa.

Revisão: 0004
Anterior: 0003
"""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

_CHECKS = {
    "role_known": "role::text IN ('owner', 'admin', 'manager', 'seller')",
    "costs_allowed": "NOT can_view_costs OR (role::text IN ('admin', 'manager') AND deactivated_at IS NULL)",
    "curation_allowed": "NOT can_curate OR (role <> 'owner' AND deactivated_at IS NULL)",
}

# SECURITY DEFINER: a conferência precisa ver todos os proprietários, e não só o que o filtro por
# empresa mostra a quem está gravando. O search_path vazio impede trocar uma tabela por outra.
_KEEP_AN_OWNER = """
CREATE FUNCTION keep_an_owner() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    affected uuid[];
    company uuid;
BEGIN
    IF TG_TABLE_NAME = 'users' THEN
        affected := ARRAY(SELECT m.company_id FROM public.company_memberships m
                          WHERE m.user_id = OLD.id AND m.role = 'owner' AND m.deactivated_at IS NULL);
    ELSE
        affected := ARRAY[OLD.company_id];
    END IF;
    -- Dois proprietários que se rebaixam ao mesmo tempo passam por aqui um de cada vez, e o segundo
    -- já enxerga a mudança do primeiro. A ordem fixa evita que duas operações se travem.
    FOR company IN
        SELECT c.id FROM public.companies c WHERE c.id = ANY(affected) ORDER BY c.id FOR NO KEY UPDATE
    LOOP
        IF NOT EXISTS (SELECT FROM public.company_memberships m JOIN public.users u ON u.id = m.user_id
                       WHERE m.company_id = company AND m.role = 'owner'
                         AND m.deactivated_at IS NULL AND u.deactivated_at IS NULL) THEN
            RAISE EXCEPTION 'A empresa ficaria sem proprietário ativo.'
                USING ERRCODE = 'check_violation', CONSTRAINT = 'company_keeps_an_owner';
        END IF;
    END LOOP;
    RETURN NULL;
END $$
"""

_REFUSE_CHANGE = """
CREATE FUNCTION refuse_change() RETURNS trigger LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
    RAISE EXCEPTION 'A trilha administrativa só aceita acréscimos.'
        USING ERRCODE = 'insufficient_privilege', CONSTRAINT = 'audit_events_append_only';
END $$
"""

_TRIGGERS = (
    """CREATE TRIGGER keep_an_owner_on_change AFTER UPDATE ON company_memberships FOR EACH ROW
       WHEN (OLD.role = 'owner' AND OLD.deactivated_at IS NULL
             AND (NEW.role <> 'owner' OR NEW.deactivated_at IS NOT NULL OR NEW.company_id <> OLD.company_id
                  OR NEW.user_id <> OLD.user_id))
       EXECUTE FUNCTION keep_an_owner()""",
    """CREATE TRIGGER keep_an_owner_on_delete AFTER DELETE ON company_memberships FOR EACH ROW
       WHEN (OLD.role = 'owner' AND OLD.deactivated_at IS NULL) EXECUTE FUNCTION keep_an_owner()""",
    """CREATE TRIGGER keep_an_owner AFTER UPDATE OF deactivated_at ON users FOR EACH ROW
       WHEN (OLD.deactivated_at IS NULL AND NEW.deactivated_at IS NOT NULL) EXECUTE FUNCTION keep_an_owner()""",
    """CREATE TRIGGER append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON audit_events
       FOR EACH STATEMENT EXECUTE FUNCTION refuse_change()""",
)


def upgrade() -> None:
    # Quem já tinha vínculo recebe o menor perfil. Promover é uma decisão de alguém, não da migração.
    op.add_column("company_memberships", sa.Column("role", sa.String(16)))
    op.execute("UPDATE company_memberships SET role = 'seller'")
    op.alter_column("company_memberships", "role", nullable=False)
    for name in ("can_view_costs", "can_curate"):
        op.add_column(
            "company_memberships", sa.Column(name, sa.Boolean(), server_default=sa.text("false"), nullable=False)
        )
    for name, rule in _CHECKS.items():
        op.create_check_constraint(op.f(f"ck_company_memberships_{name}"), "company_memberships", rule)

    op.create_table(
        "audit_events",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("unit_id", sa.Uuid(), nullable=True),
        sa.Column("actor_id", sa.Uuid(), nullable=True),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("resource_type", sa.String(length=40), nullable=False),
        sa.Column("resource_id", sa.Uuid(), nullable=True),
        sa.Column("outcome", sa.String(length=16), nullable=False),
        sa.Column("correlation_id", sa.Uuid(), nullable=False),
        sa.Column("recorded_by", sa.String(length=63), server_default=sa.text("session_user"), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "outcome::text IN ('succeeded', 'denied', 'failed')", name=op.f("ck_audit_events_outcome_known")
        ),
        sa.CheckConstraint("action ~ '^[a-z_]+([.][a-z_]+)+$'", name=op.f("ck_audit_events_action_format")),
        sa.CheckConstraint("resource_type ~ '^[a-z_]+$'", name=op.f("ck_audit_events_resource_type_format")),
        sa.ForeignKeyConstraint(
            ["company_id"], ["companies.id"], name=op.f("fk_audit_events_companies"), ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["company_id", "unit_id"],
            ["units.company_id", "units.id"],
            name=op.f("fk_audit_events_units"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["company_id", "actor_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            name=op.f("fk_audit_events_company_memberships"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_audit_events")),
    )
    op.create_index(op.f("ix_audit_events_company_id_occurred_at"), "audit_events", ["company_id", "occurred_at"])

    for statement in (_KEEP_AN_OWNER, _REFUSE_CHANGE, *_TRIGGERS):
        op.execute(statement)
    # Por padrão qualquer papel executa uma função nova. Gatilhos não precisam dessa permissão.
    op.execute("REVOKE EXECUTE ON FUNCTION keep_an_owner(), refuse_change() FROM PUBLIC")


def downgrade() -> None:
    op.execute("LOCK TABLE company_memberships, audit_events IN ACCESS EXCLUSIVE MODE")
    used = """SELECT EXISTS (SELECT FROM audit_events)
                  OR EXISTS (SELECT FROM company_memberships WHERE role <> 'seller' OR can_view_costs OR can_curate)"""
    if op.get_bind().scalar(sa.text(used)):
        raise RuntimeError("Há perfis ou registros de auditoria: a reversão os apagaria. Veja docs/DATABASE.md.")
    op.drop_table("audit_events")
    op.execute("DROP TRIGGER keep_an_owner ON users")
    for name in ("keep_an_owner_on_change", "keep_an_owner_on_delete"):
        op.execute(f"DROP TRIGGER {name} ON company_memberships")
    op.execute("DROP FUNCTION keep_an_owner(), refuse_change()")
    for name in reversed(_CHECKS):
        op.drop_constraint(op.f(f"ck_company_memberships_{name}"), "company_memberships", type_="check")
    for name in ("can_curate", "can_view_costs", "role"):
        op.drop_column("company_memberships", name)
