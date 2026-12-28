"""Que modelos a empresa aprovou, e se o assistente está ligado. Desenho em docs/ASSISTANT.md.

Revisão: 0043
Anterior: 0042

- Sem uma linha, o assistente está desligado e nenhum modelo está aprovado.
- `models` guarda nomes do catálogo do código, na ordem em que o modo automático os usa. O banco só confere o formato:
  um nome que o catálogo não tem mais é ignorado por quem lê.
- Só o proprietário grava. Desligar interrompe, na mesma transação, as respostas que estavam sendo escritas.
"""

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects import postgresql

revision = "0043"
down_revision = "0042"
branch_labels = None
depends_on = None

_API = "bling_ai_api"
_AUDITED = "'assistant_settings.changed'"
_NAME = "save_assistant_settings(integer, boolean, boolean, text[])"

# NULL: outra pessoa gravou antes, e nada foi feito.
_SAVE = """
CREATE FUNCTION save_assistant_settings(p_expected integer, p_enabled boolean, p_fallback boolean, p_models text[])
RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    company uuid := public.actor_company();
    saved integer;
BEGIN
    IF public.actor_role() IS DISTINCT FROM 'owner' THEN
        RAISE EXCEPTION 'Só o proprietário configura o assistente.' USING ERRCODE = 'insufficient_privilege';
    END IF;
    INSERT INTO public.assistant_settings AS s (company_id, enabled, fallback, models, version, changed_at)
        SELECT company, p_enabled, p_fallback, p_models, 1, clock_timestamp() WHERE p_expected = 0
        ON CONFLICT (company_id) DO NOTHING RETURNING s.version INTO saved;
    IF saved IS NULL THEN
        UPDATE public.assistant_settings s SET enabled = p_enabled, fallback = p_fallback, models = p_models,
                version = s.version + 1, changed_at = clock_timestamp()
            WHERE s.company_id = company AND s.version = p_expected RETURNING s.version INTO saved;
    END IF;
    IF saved IS NOT NULL AND NOT p_enabled THEN
        UPDATE public.chat_answers a SET state = 'interrupted', ended_at = clock_timestamp()
            WHERE a.company_id = company AND a.state = 'running';
        UPDATE public.chat_temporary_runs r SET stopped = true WHERE r.company_id = company;
    END IF;
    RETURN saved;
END $$
"""


def _previous(number: str):
    return context.script.get_revision(number).module


def _known() -> str:
    before = _previous("0033")
    return f"{before._known()}, {before._AUDITED}"


def upgrade() -> None:
    op.create_table(
        "assistant_settings",
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("fallback", sa.Boolean(), nullable=False),
        sa.Column("models", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "cardinality(models) <= 10 AND array_position(models, NULL) IS NULL"
            " AND array_to_string(models, ' ') ~ '^([a-z0-9.-]{1,60}( [a-z0-9.-]{1,60})*)?$'",
            name=op.f("ck_assistant_settings_models_are_names"),
        ),
        sa.CheckConstraint("version > 0", name=op.f("ck_assistant_settings_version_positive")),
        sa.ForeignKeyConstraint(
            ["company_id"],
            ["companies.id"],
            name=op.f("fk_assistant_settings_company_id_companies"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("company_id", name=op.f("pk_assistant_settings")),
    )
    _previous("0028")._allow(f"{_known()}, {_AUDITED}")
    op.execute(_SAVE)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {_NAME} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {_NAME} TO {_API}")
    op.execute("ALTER TABLE assistant_settings ENABLE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY for_people ON assistant_settings FOR SELECT TO {_API}"
        " USING (company_id = (SELECT actor_company()))"
    )
    op.execute(f"GRANT SELECT ON assistant_settings TO {_API}")


def downgrade() -> None:
    op.execute(f"DROP FUNCTION {_NAME}")
    op.drop_table("assistant_settings")
    _previous("0028")._allow(_known())
