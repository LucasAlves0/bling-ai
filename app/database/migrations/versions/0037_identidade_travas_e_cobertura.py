"""Os avisos de venda: de que conta é cada um, a ordem das travas e até onde se procurou. Ver docs/POS_EVENTS.md.

Revisão: 0037
Anterior: 0036

Correções da auditoria das entregas 6 a 9 (Issues 94 e 93):

- D8-01: o identificador de um aviso só é único dentro da conexão em que chegou. Nada garante que duas contas não usem o
  mesmo, e um aviso da conta nova era descartado como repetição.
- D8-02: `claim_pos_order` travava o aviso antes da venda, e `settle_pos_order`, a venda antes do aviso. Dois avisos da
  mesma venda podiam esperar um pelo outro. A ordem agora é uma só: conexão, venda, avisos, empresa.
- D8-03: a procura pelas vendas do dia passa a continuar de onde parou, em vez de ler sempre as duas primeiras páginas,
  e a guardar se chegou ao fim. Uma venda encerrada que ainda mudou é lida de novo mais tarde.
- D9-01: a venda espera desde que o aviso é aceito, e não desde que alguém começa a lê-lo. Terminar uma leitura não
  apaga a espera de um aviso mais novo.
"""

import sqlalchemy as sa
from alembic import context, op

revision = "0037"
down_revision = "0036"
branch_labels = None
depends_on = None

_WORKER = "bling_ai_worker"
_PICKING = 7_303_029  # a mesma trava consultiva de 0029
_STUCK = "2 hours"  # uma varredura que não anda recomeça do início
_LATER = "6 hours"

# Lido sem trava, e conferido de novo depois de travar na ordem de sempre: outro worker pode ter respondido a ele.
_FIRST = """    UPDATE public.bling_events e SET attempts = e.attempts + 1
        WHERE e.id = p_event AND e.state = 'pending' RETURNING * INTO known;
    step := 'finished';
"""
_IN_ORDER = """    step := 'finished';
    SELECT * INTO known FROM public.bling_events e WHERE e.id = p_event AND e.state = 'pending';
    IF known.id IS NULL THEN
        RETURN;
    END IF;
    PERFORM FROM public.bling_connections c
        WHERE c.company_id = known.company_id AND c.connector = known.connector FOR SHARE;
    PERFORM FROM public.pos_orders o WHERE o.company_id = known.company_id AND o.connector = known.connector
        AND o.generation = known.generation AND o.order_ref = known.order_ref FOR UPDATE;
    UPDATE public.bling_events e SET attempts = e.attempts + 1
        WHERE e.id = p_event AND e.state = 'pending' RETURNING * INTO known;
"""

_LISTING = f"""
CREATE FUNCTION claim_pos_listing(p_every integer, p_step integer, OUT company uuid, OUT connector text,
                                  OUT generation integer, OUT claim integer, OUT start date, OUT page integer)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    moment timestamptz := clock_timestamp();
    known public.pos_companies;
BEGIN
    IF NOT pg_try_advisory_xact_lock({_PICKING}) THEN
        RETURN;
    END IF;
    SELECT c.company_id, c.connector, c.generation INTO company, connector, generation
        FROM public.bling_event_sources s
        JOIN public.bling_connections c ON c.company_id = s.company_id AND c.connector = s.connector
        JOIN public.companies n ON n.id = s.company_id AND n.deactivated_at IS NULL
        LEFT JOIN public.pos_companies p ON p.company_id = s.company_id
        WHERE s.ended_at IS NULL AND public.bling_link_holds(s.company_id, s.connector, s.generation, s.account_id)
          AND coalesce(p.listed_at, '-infinity') < moment - make_interval(secs =>
              CASE WHEN p.listing_page > 1 AND p.listing_generation = c.generation THEN p_step ELSE p_every END)
        ORDER BY p.listed_at NULLS FIRST LIMIT 1;
    IF NOT FOUND THEN
        RETURN;
    END IF;
    INSERT INTO public.pos_companies (company_id) VALUES (company) ON CONFLICT DO NOTHING;
    SELECT * INTO known FROM public.pos_companies p WHERE p.company_id = company FOR UPDATE;
    -- Começa do início se a anterior terminou, se a conexão é outra ou se ela parou de andar. O período fica o mesmo
    -- até o fim: em UTC, "hoje" já pode ser amanhã na loja, e com o dia anterior o dia dela está sempre incluído.
    IF known.listing_page = 1 OR known.listing_generation IS DISTINCT FROM generation
        OR known.listing_begun_at < moment - interval '{_STUCK}' THEN
        known.listing_page := 1;
        known.listing_begun_at := moment;
        known.listing_start := (moment AT TIME ZONE 'UTC')::date - 1;
    END IF;
    UPDATE public.pos_companies p SET listed_at = moment, listing_claim = p.listing_claim + 1,
            listing_generation = generation, listing_page = known.listing_page, listing_start = known.listing_start,
            listing_begun_at = known.listing_begun_at
        WHERE p.company_id = company RETURNING p.listing_claim INTO claim;
    start := known.listing_start;
    page := known.listing_page;
END $$
"""  # noqa: S608 (só constantes daqui)

# `p_next` nulo: a varredura terminou. `p_whole` diz se foi até a última página ou se parou antes.
_ADVANCE = """
    UPDATE public.pos_companies p SET listing_page = coalesce(p_next, 1),
            covered_at = CASE WHEN p_next IS NULL THEN moment ELSE p.covered_at END,
            covered_whole = CASE WHEN p_next IS NULL THEN p_whole ELSE p.covered_whole END
        WHERE p.company_id = p_company AND p.listing_claim = p_claim;
    RETURN added + different;
"""

_NAMES = "claim_pos_listing(integer)", "note_listed_pos_orders(uuid, text, integer, jsonb)"
_NEW_NAMES = (
    "claim_pos_listing(integer, integer)",
    "note_listed_pos_orders(uuid, text, integer, integer, integer, boolean, jsonb)",
)


def _previous(number: str):
    return context.script.get_revision(number).module


def _change(source: str, *changes: tuple[str, str]) -> str:
    return _previous("0025")._change(source, *changes)


def _replace(source: str) -> str:
    return source.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1)


def _receive(waiting: bool) -> str:
    text = _replace(_previous("0028")._RECEIVE)
    if not waiting:
        return text
    return _change(
        text,
        ("ON CONFLICT (company_id, connector, event_id)", "ON CONFLICT (company_id, connector, generation, event_id)"),
        (
            "    outcome := CASE WHEN event IS NULL",
            "    IF event IS NOT NULL THEN\n"
            # A venda antes do contador: em um UPDATE direto, `next_pos_version` travaria primeiro.
            "        PERFORM FROM public.pos_orders o WHERE o.company_id = source.company_id\n"
            "            AND o.connector = source.connector AND o.generation = conn.generation\n"
            "            AND o.order_ref = p_order FOR UPDATE;\n"
            "        UPDATE public.pos_orders o SET waiting_since = clock_timestamp(),\n"
            "                version = public.next_pos_version(o.company_id)\n"
            "            WHERE o.company_id = source.company_id AND o.connector = source.connector\n"
            "              AND o.generation = conn.generation AND o.order_ref = p_order AND o.waiting_since IS NULL\n"
            "              AND o.deleted_at IS NULL;\n"
            "    END IF;\n"
            "    outcome := CASE WHEN event IS NULL",
        ),
    )


def _claim(ordered: bool) -> str:
    text = _replace(_previous("0029")._FOR_WORKER["claim_pos_order(uuid)"])
    return _change(text, (_FIRST, _IN_ORDER)) if ordered else text


def _settle(waiting: bool) -> str:
    text = _previous("0036")._settle(noting=True)
    if not waiting:
        return text
    return _change(
        text,
        (
            "    IF NOT FOUND THEN\n        UPDATE public.bling_events e SET state = 'ignored'",
            "    IF NOT FOUND THEN\n        PERFORM FROM public.pos_orders o WHERE o.id = p_sale FOR UPDATE;\n"
            "        UPDATE public.bling_events e SET state = 'ignored'",
        ),
        (
            "waiting_since = CASE WHEN p_finish THEN NULL ELSE o.waiting_since END,",
            "waiting_since = CASE WHEN p_finish THEN (SELECT min(e.received_at) FROM public.bling_events e\n"
            "                    WHERE e.company_id = o.company_id AND e.connector = o.connector\n"
            "                      AND e.generation = o.generation AND e.order_ref = o.order_ref\n"
            "                      AND e.state = 'pending' AND e.id <> ALL(p_events))\n"
            "                ELSE o.waiting_since END,",
        ),
        (
            "                    THEN moment + interval '15 minutes' END,",
            "                    THEN moment + interval '15 minutes'\n"
            # A lista do dia não mostra os itens: só uma leitura inteira percebe que eles mudaram.
            "                WHEN changed AND coalesce(o.last_event_at, o.created_at) > moment - interval '2 days'\n"
            f"                    THEN moment + interval '{_LATER}' END,",
        ),
    )


def _listed() -> str:
    return _change(
        _previous("0029")._LISTED,
        (
            "p_generation integer, p_orders jsonb)",
            "p_generation integer, p_claim integer,\n"
            "                                       p_next integer, p_whole boolean, p_orders jsonb)",
        ),
        (
            "    IF NOT FOUND THEN\n        RETURN 0;",
            "    IF NOT FOUND OR NOT EXISTS (SELECT FROM public.pos_companies p WHERE p.company_id = p_company\n"
            "            AND p.listing_claim = p_claim AND p.listing_generation = p_generation) THEN\n"
            "        RETURN 0;",
        ),
        ("\n    RETURN added + different;\n", _ADVANCE),
    )


def _swap(old: tuple[str, ...], new: tuple[str, ...], statements: tuple[str, ...]) -> None:
    op.execute(f"DROP FUNCTION {', '.join(old)}")
    for statement in statements:
        op.execute(statement)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {', '.join(new)} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {', '.join(new)} TO {_WORKER}")


def upgrade() -> None:
    op.drop_constraint("uq_bling_events_company_id_connector_event_id", "bling_events")
    op.create_unique_constraint(
        "uq_bling_events_once", "bling_events", ["company_id", "connector", "generation", "event_id"]
    )
    moment = _previous("0023")._moment
    for column in (
        sa.Column("listing_generation", sa.Integer(), nullable=True),
        sa.Column("listing_claim", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("listing_page", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("listing_start", sa.Date(), nullable=True),
        moment("listing_begun_at", nullable=True),
        moment("covered_at", nullable=True),
        sa.Column("covered_whole", sa.Boolean(), nullable=True),
    ):
        op.add_column("pos_companies", column)
    for statement in (_receive(waiting=True), _claim(ordered=True), _settle(waiting=True)):
        op.execute(statement)
    _swap(_NAMES, _NEW_NAMES, (_LISTING, _listed()))
    # O que já esperava quando a migração entrou.
    op.execute(
        "UPDATE pos_orders o SET waiting_since = e.since FROM (SELECT company_id, connector, generation, order_ref, "
        "min(received_at) AS since FROM bling_events WHERE state = 'pending' GROUP BY 1, 2, 3, 4) e "
        "WHERE (o.company_id, o.connector, o.generation, o.order_ref) = "
        "(e.company_id, e.connector, e.generation, e.order_ref) AND o.waiting_since IS NULL AND o.deleted_at IS NULL"
    )


def downgrade() -> None:
    before = _previous("0029")
    _swap(_NEW_NAMES, _NAMES, (before._LISTING, before._LISTED))
    for statement in (_settle(waiting=False), _claim(ordered=False), _receive(waiting=False)):
        op.execute(statement)
    for name in ("covered_whole", "covered_at", "listing_begun_at", "listing_start", "listing_page", "listing_claim"):
        op.drop_column("pos_companies", name)
    op.drop_column("pos_companies", "listing_generation")
    op.drop_constraint("uq_bling_events_once", "bling_events")
    # A regra anterior não aceita o mesmo identificador em duas conexões: fica o mais novo.
    op.execute(
        "DELETE FROM bling_events o USING bling_events n WHERE (o.company_id, o.connector, o.event_id) = "
        "(n.company_id, n.connector, n.event_id) AND o.generation < n.generation"
    )
    op.create_unique_constraint(
        "uq_bling_events_company_id_connector_event_id", "bling_events", ["company_id", "connector", "event_id"]
    )
