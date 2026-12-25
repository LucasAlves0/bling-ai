"""Quantas sessões estão abertas na empresa, para a tela de controles. Só contagens.

Revisão: 0053
Anterior: 0052

A API continua sem ler `sessions`. A função não diz de quem é cada sessão, em que aparelho nem de onde: para encerrar
as de uma pessoa já existe a tela da equipe. As encerradas são só das últimas 24 horas, porque o banco apaga as mais
velhas.
"""

from alembic import op

revision = "0053"
down_revision = "0052"
branch_labels = None
depends_on = None

_NAME = "company_sessions()"
_COUNT = """
CREATE FUNCTION company_sessions(OUT opened integer, OUT people integer, OUT ended jsonb)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    company uuid := public.actor_company();
    moment timestamptz := clock_timestamp();
BEGIN
    IF company IS NULL OR coalesce(public.actor_role() NOT IN ('owner', 'admin'), true) THEN
        RAISE EXCEPTION 'acesso recusado' USING ERRCODE = 'insufficient_privilege';
    END IF;
    SELECT count(*), count(DISTINCT s.user_id) INTO opened, people FROM public.sessions s
        WHERE s.company_id = company AND s.ended_at IS NULL AND s.expires_at > moment
          AND s.last_activity_at > moment - make_interval(mins => s.idle_minutes);
    SELECT coalesce(jsonb_object_agg(e.end_reason, e.times), '{}') INTO ended FROM (
        SELECT s.end_reason, count(*) AS times FROM public.sessions s
        WHERE s.company_id = company AND s.ended_at > moment - interval '24 hours' GROUP BY s.end_reason) e;
END $$
"""


def upgrade() -> None:
    op.execute(_COUNT)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {_NAME} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {_NAME} TO bling_ai_api")


def downgrade() -> None:
    op.execute(f"DROP FUNCTION {_NAME}")
