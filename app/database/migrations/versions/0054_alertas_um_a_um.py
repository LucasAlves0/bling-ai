"""Cada ocorrência de um alerta passa a ser conferida sozinha, inclusive as agrupadas (D14-01).

Revisão: 0054
Anterior: 0053

Antes, só o primeiro alerta de um grupo era conferido. Se ele deixasse de valer, os outros sumiam junto, e nada os
criava de novo. E a quantidade ao lado dele contava todos, inclusive os de uma unidade que a pessoa não alcança.

- `valid_alerts` confere um por um e só depois agrupa, por unidade de agora. O primeiro que vale representa o grupo.
- `alerts.grouped_into` continua dizendo o que o intervalo da regra segurou. Ele deixa de decidir quem aparece.
- Marcar como visto vale para tudo o que a pessoa via no grupo: se outro passar a representá-lo, não volta como novo.
- O que passou do limite por hora volta em uma linha só, com a quantidade inteira.

Nenhuma tabela muda, e nenhum alerta guardado é alterado.
"""

from alembic import context, op

revision = "0054"
down_revision = "0053"
branch_labels = None
depends_on = None

_API = "bling_ai_api"
_VALID = """
CREATE FUNCTION valid_alerts()
RETURNS TABLE (id uuid, head uuid, version_id uuid, sale_id uuid, unit_id uuid, happened_at timestamptz,
    created_at timestamptz, held boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT v.id, first_value(v.id) OVER same, v.version_id, v.sale_id, v.place, v.happened_at, v.created_at, v.held
    FROM (
        SELECT a.*, coalesce(a.grouped_into, a.id) AS group_id, w.place
        FROM public.alerts a
        JOIN public.alert_settings s ON s.company_id = a.company_id
        JOIN public.alert_rules r ON r.id = a.version_id
        JOIN public.pos_orders o ON o.company_id = a.company_id AND o.id = a.sale_id
        CROSS JOIN LATERAL (SELECT public.alert_unit(o) AS place) w
        WHERE a.company_id = public.actor_company() AND a.expires_at > clock_timestamp()
          AND a.happened_at >= s.enabled_since AND a.happened_at >= r.active_since
          AND (r.ends_at IS NULL OR r.ends_at > clock_timestamp())
          AND public.actor_role()::text = ANY (r.roles)
          AND (public.actor_role() IN ('owner', 'admin') OR public.actor_reaches_unit(w.place))
          AND public.alert_applies(r, o) AND a.occurrence = public.alert_occurrence(r, o)
    ) v
    WINDOW same AS (PARTITION BY v.group_id, v.place
        ORDER BY v.grouped_into IS NOT NULL, v.created_at, v.id)
$$
"""
_MINE = """
CREATE FUNCTION my_alerts()
RETURNS TABLE (id uuid, kind text, title text, priority text, sale uuid, sale_number text, total numeric, unit_id uuid,
    unit_name text, happened_at timestamptz, created_at timestamptz, more integer, held boolean, seen_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    WITH valid AS MATERIALIZED (SELECT * FROM public.valid_alerts()),
    -- Um grupo, ou tudo o que foi retido: nos dois casos, uma linha e quantas outras ela representa.
    lines AS (
        SELECT v.head AS id, count(*)::integer - 1 AS more, false AS held FROM valid v WHERE NOT v.held GROUP BY v.head
        UNION ALL
        SELECT max(v.id::text)::uuid, count(*)::integer - 1, true FROM valid v WHERE v.held HAVING count(*) > 0
    )
    SELECT v.id, r.kind::text, r.title::text, r.priority::text, o.id, o.number::text, o.total, u.id, u.name::text,
        v.happened_at, v.created_at, l.more, l.held, e.seen_at
    FROM lines l JOIN valid v ON v.id = l.id
    JOIN public.alert_rules r ON r.id = v.version_id
    JOIN public.pos_orders o ON o.id = v.sale_id
    LEFT JOIN public.units u ON u.id = v.unit_id
    LEFT JOIN public.alert_reads e ON e.alert_id = v.id
        AND e.user_id = nullif(current_setting('app.user_id', true), '')::uuid
    ORDER BY l.held DESC, v.created_at DESC, v.id DESC LIMIT 201
$$
"""
_SEE = """
CREATE FUNCTION see_alerts(p_alerts uuid[]) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    seen integer;
BEGIN
    INSERT INTO public.alert_reads (company_id, alert_id, user_id)
        SELECT public.actor_company(), v.id, current_setting('app.user_id')::uuid
        FROM public.valid_alerts() v WHERE v.head = ANY (p_alerts) AND NOT v.held ON CONFLICT DO NOTHING;
    GET DIAGNOSTICS seen = ROW_COUNT;
    RETURN seen;
END $$
"""
_NAMES = "my_alerts(), see_alerts(uuid[])"


def _replace(*functions: str) -> None:
    op.execute(f"DROP FUNCTION {_NAMES}")
    for function in functions:
        op.execute(function)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {_NAMES} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {_NAMES} TO {_API}")


def upgrade() -> None:
    op.execute(_VALID)
    op.execute("REVOKE EXECUTE ON FUNCTION valid_alerts() FROM PUBLIC")  # interna: sem agrupar, ela diz demais
    _replace(_MINE, _SEE)


def downgrade() -> None:
    before = context.script.get_revision("0052").module._FOR_API
    _replace(before["my_alerts()"], before["see_alerts(uuid[])"])
    op.execute("DROP FUNCTION valid_alerts()")
