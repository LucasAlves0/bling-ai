"""A saúde do que trabalha sozinho, em contagens e tempos.

Revisão: 0050
Anterior: 0049

`service_health` responde só a quem é proprietário ou administrador, sobre a própria empresa. Do worker, que serve
todas, sai apenas quando ele deu o último sinal. Nenhum pedido, pessoa, texto, identificador ou mensagem de erro.
"""

from alembic import op

revision = "0050"
down_revision = "0049"
branch_labels = None
depends_on = None

_NAME = "service_health(integer)"
# Os percentis são de uma medida que aconteceu, como em app/offers/metrics.py. As avaliações têm a própria consulta.
_HEALTH = """
CREATE FUNCTION service_health(p_hours integer, OUT worker_seen_at timestamptz, OUT events jsonb, OUT calls jsonb,
                               OUT files jsonb)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    company uuid := public.actor_company();
    since timestamptz := clock_timestamp() - make_interval(hours => p_hours);
    -- O aviso terminou, e a venda ficou sem confirmação. São os motivos de Doubt, em app/pos/projection.py.
    doubts text[] := ARRAY['not_read', 'stale_detail', 'missing', 'no_answer'];
BEGIN
    IF p_hours IS NULL OR p_hours NOT BETWEEN 1 AND 168 THEN
        RAISE EXCEPTION 'periodo invalido' USING ERRCODE = 'check_violation';
    END IF;
    IF company IS NULL OR public.actor_role() NOT IN ('owner', 'admin') THEN
        RAISE EXCEPTION 'acesso recusado' USING ERRCODE = 'insufficient_privilege';
    END IF;
    SELECT max(w.last_heartbeat) INTO worker_seen_at FROM fila.procrastinate_workers w;

    SELECT jsonb_build_object(
        'total', count(*), 'failed', count(*) FILTER (WHERE e.outcome = ANY (doubts)),
        'insisting', count(*) FILTER (WHERE e.state = 'pending' AND e.attempts >= 3),
        'measured', count(e.finished_at) FILTER (WHERE e.state = 'done'),
        'p50', percentile_disc(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM e.finished_at - e.received_at))
               FILTER (WHERE e.state = 'done'),
        'p95', percentile_disc(0.95) WITHIN GROUP (ORDER BY extract(epoch FROM e.finished_at - e.received_at))
               FILTER (WHERE e.state = 'done'))
        INTO events FROM public.bling_events e WHERE e.company_id = company AND e.received_at > since;
    -- O que espera conta sempre, mesmo se chegou antes do período: é o mais velho que mostra a fila parada.
    events := events || (SELECT jsonb_build_object('waiting', count(*), 'waiting_since', min(e.received_at))
        FROM public.bling_events e WHERE e.company_id = company AND e.state::text = 'pending');
    events := events || jsonb_build_object('failures', coalesce((
        SELECT jsonb_object_agg(f.outcome, f.times) FROM (
            SELECT e.outcome, count(*) AS times FROM public.bling_events e
            WHERE e.company_id = company AND e.received_at > since AND e.outcome = ANY (doubts)
            GROUP BY e.outcome) f), '{}'));

    SELECT jsonb_build_object(
        'total', count(*), 'failed', count(*) FILTER (WHERE u.state::text IN ('released', 'unknown')),
        'failures', jsonb_strip_nulls(jsonb_build_object(
            'released', nullif(count(*) FILTER (WHERE u.state = 'released'), 0),
            'unknown', nullif(count(*) FILTER (WHERE u.state = 'unknown'), 0))),
        'simulated', coalesce(bool_and(u.simulated), false),
        'measured', count(*) FILTER (WHERE u.state = 'settled'),
        'p50', percentile_disc(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM u.ended_at - u.created_at))
               FILTER (WHERE u.state = 'settled'),
        'p95', percentile_disc(0.95) WITHIN GROUP (ORDER BY extract(epoch FROM u.ended_at - u.created_at))
               FILTER (WHERE u.state = 'settled'))
        INTO calls FROM public.ai_usage u WHERE u.company_id = company AND u.created_at > since;

    SELECT jsonb_build_object(
        'total', count(*) FILTER (WHERE a.created_at > since),
        'waiting', count(*) FILTER (WHERE a.state::text IN ('quarantine', 'processing')),
        'waiting_since', min(a.created_at) FILTER (WHERE a.state::text IN ('quarantine', 'processing')))
        INTO files FROM public.attachments a WHERE a.company_id = company;
END $$
"""


def upgrade() -> None:
    op.execute(_HEALTH)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {_NAME} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {_NAME} TO bling_ai_api")


def downgrade() -> None:
    op.execute(f"DROP FUNCTION {_NAME}")
