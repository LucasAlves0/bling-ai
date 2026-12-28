"""A Central de Operações: situação, unidade, vendedor, inatividade e avisos. Desenho em docs/OPERATIONS.md.

Revisão: 0030
Anterior: 0029

- `pos_orders.status_name`: a situação como a conta a chama. Sem ela, uma etapa desconhecida não diria nada a ninguém.
- `pos_companies.inactive_minutes`: depois de quanto tempo sem mudança uma venda aparece como parada. Só o proprietário
  muda. Uma venda parada continua com a mesma etapa.
- `pos_sale_places`: a unidade e o vendedor das vendas que a pessoa já vê. O gerente não lê os vínculos dos outros, mas
  precisa saber de quem é cada venda da unidade dele.
- `pos_feed_state`: se os avisos estão chegando. Só datas da empresa, sem nada de nenhuma venda.
"""

import sqlalchemy as sa
from alembic import context, op

revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None

_API = "bling_ai_api"
_AUDITED = "'pos_settings.changed'"
_PLACES = "pos_sale_places(uuid[])"

_SET = """
CREATE FUNCTION set_pos_inactivity(p_minutes integer) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
    IF public.actor_role() IS DISTINCT FROM 'owner' THEN
        RAISE EXCEPTION 'Pessoa fora do alcance.' USING ERRCODE = 'insufficient_privilege';
    END IF;
    INSERT INTO public.pos_companies AS p (company_id, inactive_minutes) VALUES (public.actor_company(), p_minutes)
        ON CONFLICT (company_id) DO UPDATE SET inactive_minutes = p_minutes;
END $$
"""

_STATE = """
CREATE FUNCTION pos_feed_state(OUT connected boolean, OUT registered boolean, OUT holds boolean,
                               OUT last_event_at timestamptz, OUT waiting_since timestamptz,
                               OUT last_read_at timestamptz)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    company uuid := public.actor_company();
    source public.bling_event_sources;
BEGIN
    connected := EXISTS (SELECT FROM public.bling_connections c WHERE c.company_id = company AND c.status = 'active');
    SELECT * INTO source FROM public.bling_event_sources s WHERE s.company_id = company AND s.ended_at IS NULL
        ORDER BY s.created_at DESC LIMIT 1;
    registered := source.id IS NOT NULL;
    holds := registered AND public.bling_link_holds(company, source.connector, source.generation, source.account_id);
    SELECT max(e.received_at), min(e.received_at) FILTER (WHERE e.state = 'pending') INTO last_event_at, waiting_since
        FROM public.bling_events e JOIN public.bling_connections c ON c.company_id = e.company_id
            AND c.connector = e.connector AND c.generation = e.generation
        WHERE e.company_id = company;
    SELECT max(o.observed_at) INTO last_read_at
        FROM public.pos_orders o JOIN public.bling_connections c ON c.company_id = o.company_id
            AND c.connector = o.connector AND c.generation = o.generation
        WHERE o.company_id = company;
END $$
"""


# Só com vínculos confirmados na conexão de agora. Os outros são como se não existissem.
def _places() -> str:
    def linked(link: str, code: str) -> str:
        return (
            f"{link}.company_id = o.company_id AND {link}.connector = o.connector AND {link}.external_id = {code} "
            f"AND {link}.ended_at IS NULL "
            f"AND public.bling_link_holds({link}.company_id, {link}.connector, {link}.generation, {link}.account_id)"
        )

    return f"""
CREATE FUNCTION pos_sale_places(p_sales uuid[])
RETURNS TABLE (sale uuid, unit_id uuid, unit_name text, person_id uuid, person_name text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT o.id, u.id, u.name::text, w.id, w.name::text
    FROM (SELECT * FROM public.pos_orders WHERE id = ANY (p_sales) AND {_previous("0029")._SEES}) o
    LEFT JOIN public.bling_store_links k ON {linked("k", "o.store_ref")}
    LEFT JOIN public.units u ON u.company_id = k.company_id AND u.id = k.unit_id
    LEFT JOIN public.bling_person_links p ON p.kind = 'seller' AND {linked("p", "o.seller_ref")}
    LEFT JOIN public.users w ON w.id = p.user_id
$$
"""  # noqa: S608 (só constantes daqui)


_FUNCTIONS = {"set_pos_inactivity(integer)": _SET, "pos_feed_state()": _STATE}


def _previous(number: str):
    return context.script.get_revision(number).module


def _known() -> str:
    events = _previous("0028")
    return f"{events._known()}, {events._AUDITED}"


def _settle(named: bool) -> str:
    text = _previous("0029")._SETTLE.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1)
    if not named:
        return text
    for old, new in (
        (
            "        fresh.stage :=",
            "        fresh.status_name := p_content ->> 'situacao_nome';\n        fresh.stage :=",
        ),
        (
            "status_ref = fresh.status_ref, stage",
            "status_ref = fresh.status_ref, status_name = fresh.status_name, stage",
        ),
    ):
        if text.count(old) != 1:
            raise RuntimeError("A função publicada não é a esperada.")
        text = text.replace(old, new)
    return text


def upgrade() -> None:
    op.add_column("pos_orders", sa.Column("status_name", sa.String(length=80), nullable=True))
    op.add_column(
        "pos_companies", sa.Column("inactive_minutes", sa.Integer(), server_default=sa.text("20"), nullable=False)
    )
    op.create_check_constraint(
        op.f("ck_pos_companies_inactivity_bounded"), "pos_companies", "inactive_minutes BETWEEN 5 AND 480"
    )
    op.create_index("ix_bling_events_received", "bling_events", ["company_id", "received_at"])
    _previous("0028")._allow(f"{_known()}, {_AUDITED}")
    for statement in (_settle(named=True), _places(), *_FUNCTIONS.values()):
        op.execute(statement)
    names = ", ".join((_PLACES, *_FUNCTIONS))
    op.execute(f"REVOKE EXECUTE ON FUNCTION {names} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {names} TO {_API}")


def downgrade() -> None:
    op.execute(f"DROP FUNCTION {', '.join((_PLACES, *_FUNCTIONS))}")
    op.execute(_settle(named=False))
    _previous("0028")._allow(_known())
    op.drop_index("ix_bling_events_received", "bling_events")
    op.drop_column("pos_companies", "inactive_minutes")
    op.drop_column("pos_orders", "status_name")
