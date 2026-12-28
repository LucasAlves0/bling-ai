"""A partir de quanto do limite o painel diz que o uso de IA está perto do fim.

Revisão: 0051
Anterior: 0050

Só acrescenta. O aviso não bloqueia nada: quem bloqueia são os limites, em `reserve_ai_usage`.
"""

import sqlalchemy as sa
from alembic import op

revision = "0051"
down_revision = "0050"
branch_labels = None
depends_on = None

_NAME = "set_ai_warning(integer)"
_SET = """
CREATE FUNCTION set_ai_warning(p_percent integer) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    company uuid := public.actor_company();
BEGIN
    IF company IS NULL OR public.actor_role() IS DISTINCT FROM 'owner' THEN
        RAISE EXCEPTION 'acesso recusado' USING ERRCODE = 'insufficient_privilege';
    END IF;
    -- Sem configuração, não há limite de que se aproximar: falso, e a tela explica.
    UPDATE public.assistant_settings s SET warn_percent = p_percent WHERE s.company_id = company;
    RETURN FOUND;
END $$
"""


def upgrade() -> None:
    op.add_column(
        "assistant_settings", sa.Column("warn_percent", sa.SmallInteger(), server_default="80", nullable=False)
    )
    op.create_check_constraint(
        op.f("ck_assistant_settings_warn_percent_known"), "assistant_settings", "warn_percent BETWEEN 50 AND 95"
    )
    op.execute(_SET)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {_NAME} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {_NAME} TO bling_ai_api")


def downgrade() -> None:
    op.execute(f"DROP FUNCTION {_NAME}")
    op.drop_constraint(op.f("ck_assistant_settings_warn_percent_known"), "assistant_settings", type_="check")
    op.drop_column("assistant_settings", "warn_percent")
