"""A atualização da Central de Operações sem perder nem repetir mudanças. Desenho em docs/OPERATIONS.md.

Revisão: 0031
Anterior: 0030

- Um aviso novo de uma venda conhecida já avança a versão dela ao ser atendido, antes da consulta ao Bling: sem isso, a
  tela só saberia da espera quando ela terminasse.
- `pos_scope`: um resumo de tudo que decide o que a pessoa vê e como é escrito. Se ele muda, a tela recomeça do zero.
- `pos_feed_state` procura só o mais novo e o mais antigo, com índices: antes somava o histórico a cada pergunta.
- `ix_pos_orders_moved` evita percorrer 90 dias de vendas a cada atualização.
"""

import sqlalchemy as sa
from alembic import context, op

revision = "0031"
down_revision = "0030"
branch_labels = None
depends_on = None

_API = "bling_ai_api"
_MOVED = "GREATEST(last_event_at, changed_at, created_at)"

_SCOPE = """
CREATE FUNCTION pos_scope() RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT encode(sha256(convert_to(concat_ws('|',
        public.actor_company(), nullif(current_setting('app.user_id', true), ''), public.actor_role(),
        (SELECT string_agg(concat_ws(',', g.connector, g.generation), ';' ORDER BY g.connector)
            FROM public.actor_generations() g),
        (SELECT string_agg(concat_ws(',', k.connector, k.external_id, u.id, u.name), ';'
                           ORDER BY k.connector, k.external_id)
            FROM public.bling_store_links k JOIN public.units u ON u.company_id = k.company_id AND u.id = k.unit_id
            WHERE k.company_id = public.actor_company() AND k.ended_at IS NULL AND public.actor_reaches_unit(k.unit_id)
              AND public.bling_link_holds(k.company_id, k.connector, k.generation, k.account_id)),
        (SELECT string_agg(concat_ws(',', p.connector, p.external_id, w.id, w.name), ';'
                           ORDER BY p.connector, p.external_id)
            FROM public.bling_person_links p JOIN public.users w ON w.id = p.user_id
            WHERE p.company_id = public.actor_company() AND p.ended_at IS NULL AND p.kind = 'seller'
              AND public.bling_link_holds(p.company_id, p.connector, p.generation, p.account_id))
    ), 'UTF8')), 'hex')
$$
"""

_STATE = """
CREATE OR REPLACE FUNCTION pos_feed_state(OUT connected boolean, OUT registered boolean, OUT holds boolean,
                                          OUT last_event_at timestamptz, OUT waiting_since timestamptz,
                                          OUT last_read_at timestamptz)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    company uuid := public.actor_company();
    source public.bling_event_sources;
    current public.bling_connections;
BEGIN
    SELECT * INTO source FROM public.bling_event_sources s WHERE s.company_id = company AND s.ended_at IS NULL
        ORDER BY s.created_at DESC LIMIT 1;
    registered := source.id IS NOT NULL;
    holds := registered AND public.bling_link_holds(company, source.connector, source.generation, source.account_id);
    connected := false;
    FOR current IN SELECT * FROM public.bling_connections c WHERE c.company_id = company LOOP
        connected := connected OR current.status = 'active';
        last_event_at := greatest(last_event_at, (
            SELECT e.received_at FROM public.bling_events e
            WHERE e.company_id = company AND e.connector = current.connector AND e.generation = current.generation
            ORDER BY e.received_at DESC LIMIT 1));
        waiting_since := least(waiting_since, (
            SELECT e.received_at FROM public.bling_events e
            WHERE e.company_id = company AND e.connector = current.connector AND e.generation = current.generation
              AND e.state = 'pending' ORDER BY e.received_at LIMIT 1));
        last_read_at := greatest(last_read_at, (
            SELECT o.observed_at FROM public.pos_orders o
            WHERE o.company_id = company AND o.connector = current.connector AND o.generation = current.generation
              AND o.observed_at IS NOT NULL ORDER BY o.observed_at DESC LIMIT 1));
    END LOOP;
END $$
"""


def _module(number: str):
    return context.script.get_revision(number).module


def _open(moving: bool) -> str:
    text = _module("0029")._OPEN.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1)
    old = "version = CASE o.version WHEN 0 THEN"
    if text.count(old) != 1:
        raise RuntimeError("A função publicada não é a esperada.")
    return text.replace(old, "version = CASE WHEN o.version = 0 OR events IS NOT NULL THEN") if moving else text


def upgrade() -> None:
    op.create_index("ix_pos_orders_moved", "pos_orders", ["company_id", sa.text(_MOVED)])
    op.create_index(
        "ix_pos_orders_observed",
        "pos_orders",
        ["company_id", "observed_at"],
        postgresql_where=sa.text("observed_at IS NOT NULL"),
    )
    op.create_index(
        "ix_bling_events_waiting",
        "bling_events",
        ["company_id", "received_at"],
        postgresql_where=sa.text("state::text = 'pending'"),
    )
    op.execute(_open(moving=True))
    op.execute(_STATE)
    op.execute(_SCOPE)
    op.execute("REVOKE EXECUTE ON FUNCTION pos_scope() FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION pos_scope() TO {_API}")


def downgrade() -> None:
    op.execute("DROP FUNCTION pos_scope()")
    op.execute(_open(moving=False))
    op.execute(_module("0030")._STATE.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1))
    op.drop_index("ix_bling_events_waiting", "bling_events")
    op.drop_index("ix_pos_orders_observed", "pos_orders")
    op.drop_index("ix_pos_orders_moved", "pos_orders")
