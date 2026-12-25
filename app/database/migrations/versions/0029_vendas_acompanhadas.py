"""As vendas acompanhadas: o que o Teseu sabe de cada pedido que passou pelo caixa. Desenho em docs/POS_EVENTS.md.

Revisão: 0029
Anterior: 0028

- `pos_orders`: um pedido de uma geração da conexão, com o que o Bling respondeu por último.
- `pos_companies`: o contador de mudanças da empresa e quando as vendas do dia foram procuradas.

Só o worker grava, por funções. Cada leitura no Bling começa com um número (`claim`), e só vale se nenhuma leitura que
começou depois já tiver sido gravada. Um pedido excluído fica como excluído: nenhum aviso ou leitura o traz de volta.

O worker não é uma pessoa. As funções que perguntam quem está agindo passam a responder a empresa do contexto e o
papel `service`, que não administra nada. Assim ele usa a mesma conexão, o mesmo ritmo e a mesma renovação da página.
"""

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects import postgresql

revision = "0029"
down_revision = "0028"
branch_labels = None
depends_on = None

_API, _WORKER = "bling_ai_api", "bling_ai_worker"
_CONNECTORS = "'bling_mcp', 'bling_rest'"
_STAGES = "'open', 'finished', 'cancelled', 'deleted', 'unknown'"
_PICKING = 7_303_029  # trava consultiva: um worker escolhe por vez
_KEPT = 90  # dias
_GIVE_UP = 10  # leituras seguidas sem sucesso

# --- quem age: uma pessoa, ou o serviço ---------------------------------------------------------


def _actors(service: bool) -> dict[str, str]:
    isolation = _previous("0005")
    found = {}
    for name, (kind, query) in isolation._FUNCTIONS.items():
        if name == "person_choosing":
            continue
        if service:
            wanted = "c.id" if name == "actor_company" else "'service'::text"
            query = (
                f"SELECT {wanted} FROM public.companies c WHERE session_user = '{_WORKER}' "  # noqa: S608
                f"AND c.id = {isolation._COMPANY} AND c.deactivated_at IS NULL UNION ALL "
                f"({query} AND session_user <> '{_WORKER}')"
            )
        found[name] = (
            f"CREATE OR REPLACE FUNCTION {name}() RETURNS {kind} LANGUAGE sql STABLE SECURITY DEFINER "
            f"SET search_path = '' AS $$ {query} $$"
        )
    return found


# --- o que a API enxerga ------------------------------------------------------------------------

# As lojas das unidades em que a pessoa atua e os códigos de vendedor dela, só com vínculos confirmados nesta conexão.
_STORES = """
CREATE FUNCTION actor_sale_stores() RETURNS TABLE (connector text, code text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT k.connector, k.external_id FROM public.bling_store_links k
    WHERE k.company_id = public.actor_company() AND k.ended_at IS NULL AND public.actor_reaches_unit(k.unit_id)
      AND public.bling_link_holds(k.company_id, k.connector, k.generation, k.account_id)
$$
"""

_SELLERS = """
CREATE FUNCTION actor_sale_codes() RETURNS TABLE (connector text, code text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT k.connector, k.external_id FROM public.bling_person_links k
    WHERE k.company_id = public.actor_company() AND k.ended_at IS NULL AND k.kind = 'seller'
      AND k.user_id = nullif(current_setting('app.user_id', true), '')::uuid
      AND public.bling_link_holds(k.company_id, k.connector, k.generation, k.account_id)
$$
"""

# Os códigos de uma geração anterior podem ser de outra conta: aquelas vendas saem da tela.
_CURRENT = """
CREATE FUNCTION actor_generations() RETURNS TABLE (connector text, generation integer)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT c.connector, c.generation FROM public.bling_connections c
    WHERE c.company_id = public.actor_company() AND c.status = 'active'
$$
"""

# Tudo entre parênteses com SELECT roda uma vez por consulta, e não uma vez por venda.
_SEES = """
company_id = (SELECT public.actor_company())
AND (connector, generation) IN (SELECT g.connector, g.generation FROM public.actor_generations() g)
AND ((SELECT public.actor_role()) IN ('owner', 'admin') OR (
    (connector, store_ref) IN (SELECT s.connector, s.code FROM public.actor_sale_stores() s)
    AND ((SELECT public.actor_role()) = 'manager'
         OR (connector, seller_ref) IN (SELECT p.connector, p.code FROM public.actor_sale_codes() p))))
"""

# Quem vê a venda pode pedir que ela seja lida de novo, com um intervalo entre os pedidos.
_ASK = f"""
CREATE FUNCTION request_pos_check(p_sale uuid) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    known public.pos_orders;
    moment timestamptz;
BEGIN
    SELECT * INTO known FROM public.pos_orders WHERE id = p_sale AND {_SEES} FOR UPDATE;
    moment := clock_timestamp();
    IF known.id IS NULL THEN
        RETURN 'missing';
    ELSIF known.deleted_at IS NOT NULL OR known.requested_at > moment - interval '30 seconds' THEN
        RETURN 'wait';
    END IF;
    UPDATE public.pos_orders o SET requested_at = moment, due_at = moment, failures = 0 WHERE o.id = p_sale;
    RETURN 'asked';
END $$
"""  # noqa: S608 (só constantes daqui)

# --- worker -------------------------------------------------------------------------------------

# A linha da empresa fica bloqueada até o fim da transação: a ordem dos números é a ordem em que as mudanças aparecem.
_VERSION = """
CREATE FUNCTION next_pos_version(p_company uuid) RETURNS bigint
LANGUAGE sql SECURITY DEFINER SET search_path = '' AS $$
    INSERT INTO public.pos_companies AS p (company_id, version) VALUES (p_company, 1)
        ON CONFLICT (company_id) DO UPDATE SET version = p.version + 1 RETURNING p.version
$$
"""

_CLAIMED = """OUT step text, OUT sale uuid, OUT claim integer, OUT company uuid, OUT connector text,
    OUT generation integer, OUT order_ref text, OUT events uuid[], OUT store_ref text, OUT seller_ref text,
    OUT status_ref text, OUT total numeric, OUT age double precision"""

# Junta todos os avisos que esperam pelo mesmo pedido. Travas sempre nesta ordem: conexão, pedido, avisos, empresa.
_OPEN = f"""
CREATE FUNCTION open_pos_claim(p_company uuid, p_connector text, p_generation integer, p_order text, {_CLAIMED})
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    known public.pos_orders;
    newest public.bling_events;
    first_at timestamptz;
    last_at timestamptz;
    gone boolean;
    moment timestamptz;
BEGIN
    step := 'finished';
    PERFORM FROM public.bling_connections c JOIN public.companies o ON o.id = c.company_id
        WHERE c.company_id = p_company AND c.connector = p_connector AND c.status = 'active'
          AND c.generation = p_generation AND o.deactivated_at IS NULL FOR SHARE OF c;
    IF NOT FOUND THEN
        UPDATE public.bling_events e
            SET state = 'ignored', outcome = 'old_connection', finished_at = clock_timestamp()
            WHERE e.company_id = p_company AND e.connector = p_connector AND e.order_ref = p_order
              AND e.generation = p_generation AND e.state = 'pending';
        RETURN;
    END IF;
    INSERT INTO public.pos_orders AS o (company_id, connector, generation, order_ref, version, created_at)
        SELECT p_company, p_connector, p_generation, p_order, 0, clock_timestamp()
        ON CONFLICT ON CONSTRAINT uq_pos_orders_order DO NOTHING;
    SELECT * INTO known FROM public.pos_orders o WHERE o.company_id = p_company AND o.connector = p_connector
        AND o.generation = p_generation AND o.order_ref = p_order FOR UPDATE;
    moment := clock_timestamp();
    SELECT array_agg(e.id), min(e.received_at), max(e.received_at), coalesce(bool_or(e.kind = 'deleted'), false)
        INTO events, first_at, last_at, gone FROM public.bling_events e
        WHERE e.company_id = p_company AND e.connector = p_connector AND e.order_ref = p_order
          AND e.generation = p_generation AND e.state = 'pending';
    UPDATE public.pos_orders o SET
            first_event_at = least(o.first_event_at, first_at), last_event_at = greatest(o.last_event_at, last_at),
            waiting_since = least(o.waiting_since, first_at)
        WHERE o.id = known.id;
    IF gone OR known.deleted_at IS NOT NULL THEN
        UPDATE public.bling_events e SET state = 'done', finished_at = moment,
                outcome = CASE e.kind WHEN 'deleted' THEN 'deleted' ELSE 'already_deleted' END
            WHERE e.id = ANY(events);
        UPDATE public.pos_orders o SET stage = 'deleted', doubt = NULL, due_at = NULL, waiting_since = NULL,
                deleted_at = coalesce(o.deleted_at, moment), changed_at = coalesce(o.deleted_at, moment),
                revision = o.revision + CASE WHEN o.deleted_at IS NULL THEN 1 ELSE 0 END,
                version = public.next_pos_version(p_company)
            WHERE o.id = known.id;
        RETURN;
    END IF;
    SELECT * INTO newest FROM public.bling_events e
        WHERE e.company_id = p_company AND e.connector = p_connector AND e.order_ref = p_order
          AND e.generation = p_generation ORDER BY e.occurred_at DESC, e.received_at DESC LIMIT 1;
    -- Se esta leitura nunca terminar, alguém a refaz.
    UPDATE public.pos_orders o SET claims = o.claims + 1, due_at = moment + interval '5 minutes',
            version = CASE o.version WHEN 0 THEN public.next_pos_version(p_company) ELSE o.version END
        WHERE o.id = known.id RETURNING o.claims INTO claim;
    step := 'read';
    sale := known.id;
    company := p_company;
    connector := p_connector;
    generation := p_generation;
    order_ref := p_order;
    events := coalesce(events, ARRAY[]::uuid[]);
    store_ref := newest.store_ref;
    seller_ref := newest.seller_ref;
    status_ref := newest.status_ref;
    total := newest.total;
    age := extract(epoch FROM moment - newest.received_at);
END $$
"""  # noqa: S608 (só constantes daqui)

_CLAIM = f"""
CREATE FUNCTION claim_pos_order(p_event uuid, {_CLAIMED})
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    known public.bling_events;
    picked record;
BEGIN
    UPDATE public.bling_events e SET attempts = e.attempts + 1
        WHERE e.id = p_event AND e.state = 'pending' RETURNING * INTO known;
    step := 'finished';
    IF known.id IS NOT NULL THEN
        SELECT * INTO picked
            FROM public.open_pos_claim(known.company_id, known.connector, known.generation, known.order_ref);
        {{copy}}
    END IF;
END $$
"""  # noqa: S608 (só constantes daqui)

# O que ficou para trás: um aviso cuja tarefa se perdeu, ou uma venda que está na hora de conferir.
_DUE = f"""
CREATE FUNCTION claim_due_pos_order({_CLAIMED})
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    late record;
    picked record;
    moment timestamptz := clock_timestamp();
BEGIN
    step := 'none';
    IF NOT pg_try_advisory_xact_lock({_PICKING}) THEN
        RETURN;
    END IF;
    SELECT e.company_id, e.connector, e.generation, e.order_ref INTO late FROM public.bling_events e
        LEFT JOIN public.pos_orders o ON o.company_id = e.company_id AND o.connector = e.connector
            AND o.generation = e.generation AND o.order_ref = e.order_ref
        WHERE e.state = 'pending' AND e.received_at < moment - interval '5 minutes'
          AND coalesce(o.due_at, '-infinity') <= moment
        ORDER BY e.received_at LIMIT 1;
    IF NOT FOUND THEN
        SELECT o.company_id, o.connector, o.generation, o.order_ref INTO late FROM public.pos_orders o
            JOIN public.bling_connections c ON c.company_id = o.company_id AND c.connector = o.connector
                AND c.generation = o.generation AND c.status = 'active'
            JOIN public.companies n ON n.id = o.company_id AND n.deactivated_at IS NULL
            WHERE o.due_at <= moment ORDER BY o.due_at LIMIT 1;
    END IF;
    IF FOUND THEN
        SELECT * INTO picked
            FROM public.open_pos_claim(late.company_id, late.connector, late.generation, late.order_ref);
        {{copy}}
    END IF;
END $$
"""  # noqa: S608 (só constantes daqui)

# `p_content` nulo: nada novo foi lido. `p_finish` diz se os avisos juntados terminaram com esta leitura.
_SETTLE = f"""
CREATE FUNCTION settle_pos_order(p_sale uuid, p_claim integer, p_events uuid[], p_finish boolean, p_doubt text,
                                 p_content jsonb) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    known public.pos_orders;
    fresh public.pos_orders;
    moment timestamptz;
    changed boolean := false;
    tries integer;
BEGIN
    SELECT * INTO known FROM public.pos_orders o WHERE o.id = p_sale;
    PERFORM FROM public.bling_connections c WHERE c.company_id = known.company_id AND c.connector = known.connector
        AND c.generation = known.generation AND c.status = 'active' FOR SHARE;
    IF NOT FOUND THEN
        UPDATE public.bling_events e SET state = 'ignored', outcome = 'old_connection', finished_at = clock_timestamp()
            WHERE e.id = ANY(p_events) AND e.state = 'pending';
        RETURN 'old_connection';
    END IF;
    SELECT * INTO known FROM public.pos_orders o WHERE o.id = p_sale FOR UPDATE;
    moment := clock_timestamp();
    IF known.deleted_at IS NOT NULL THEN
        RETURN 'deleted';
    ELSIF p_claim <= known.applied THEN
        RETURN 'superseded';
    END IF;
    fresh := known;
    IF p_content IS NOT NULL THEN
        fresh.number := p_content ->> 'numero';
        fresh.store_ref := p_content ->> 'loja';
        fresh.seller_ref := p_content ->> 'vendedor';
        fresh.status_ref := p_content ->> 'situacao';
        fresh.stage := p_content ->> 'etapa';
        fresh.total := (p_content ->> 'total')::numeric;
        fresh.items := p_content -> 'itens';
        fresh.rules_number := (p_content ->> 'regras')::integer;
        fresh.observed_at := moment;
        changed := (fresh.number, fresh.store_ref, fresh.seller_ref, fresh.status_ref, fresh.stage, fresh.total,
                    fresh.items)
            IS DISTINCT FROM (known.number, known.store_ref, known.seller_ref, known.status_ref, known.stage,
                              known.total, known.items);
    END IF;
    tries := CASE WHEN p_doubt IS NULL THEN 0 ELSE known.failures + 1 END;
    UPDATE public.pos_orders o SET number = fresh.number, store_ref = fresh.store_ref, seller_ref = fresh.seller_ref,
            status_ref = fresh.status_ref, stage = fresh.stage, total = fresh.total, items = fresh.items,
            rules_number = fresh.rules_number, observed_at = fresh.observed_at, doubt = p_doubt, failures = tries,
            applied = p_claim, revision = o.revision + changed::integer,
            changed_at = CASE WHEN changed THEN moment ELSE o.changed_at END,
            waiting_since = CASE WHEN p_finish THEN NULL ELSE o.waiting_since END,
            due_at = CASE
                WHEN tries >= {_GIVE_UP} THEN NULL
                WHEN p_doubt IS NOT NULL THEN moment + least(interval '5 minutes' * 2 ^ (tries - 1), interval '6 hours')
                WHEN fresh.stage IN ('open', 'unknown')
                    AND coalesce(o.last_event_at, o.created_at) > moment - interval '2 days'
                    THEN moment + interval '15 minutes' END,
            version = public.next_pos_version(o.company_id)
        WHERE o.id = p_sale;
    IF p_finish OR tries >= {_GIVE_UP} THEN
        UPDATE public.bling_events e SET state = CASE WHEN p_finish THEN 'done' ELSE 'failed' END,
                outcome = coalesce(p_doubt, 'applied'), finished_at = moment
            WHERE e.id = ANY(p_events) AND e.state = 'pending';
    END IF;
    RETURN 'applied';
END $$
"""  # noqa: S608 (só constantes daqui)

# De tempos em tempos, uma empresa com avisos ligados tem as vendas do dia procuradas: um aviso pode nunca chegar.
_LISTING = f"""
CREATE FUNCTION claim_pos_listing(p_every integer, OUT company uuid, OUT connector text, OUT generation integer)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    moment timestamptz := clock_timestamp();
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
          AND coalesce(p.listed_at, '-infinity') < moment - make_interval(secs => p_every)
        ORDER BY p.listed_at NULLS FIRST LIMIT 1;
    IF FOUND THEN
        INSERT INTO public.pos_companies AS p (company_id, listed_at) VALUES (company, moment)
            ON CONFLICT (company_id) DO UPDATE SET listed_at = moment;
    END IF;
END $$
"""  # noqa: S608 (só constantes daqui)

# Só marca o que falta ou difere para ser lido pelo caminho comum. Nada da lista entra direto na venda.
_LISTED = """
CREATE FUNCTION note_listed_pos_orders(p_company uuid, p_connector text, p_generation integer, p_orders jsonb)
RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    moment timestamptz := clock_timestamp();
    added integer;
    different integer;
BEGIN
    PERFORM FROM public.bling_connections c WHERE c.company_id = p_company AND c.connector = p_connector
        AND c.generation = p_generation AND c.status = 'active' FOR SHARE;
    IF NOT FOUND THEN
        RETURN 0;
    END IF;
    UPDATE public.pos_orders o SET due_at = moment
        FROM jsonb_to_recordset(p_orders) AS l (pedido text, situacao text, total numeric)
        WHERE o.company_id = p_company AND o.connector = p_connector AND o.generation = p_generation
          AND o.order_ref = l.pedido AND o.deleted_at IS NULL AND o.waiting_since IS NULL AND o.doubt IS NULL
          AND (o.status_ref, o.total) IS DISTINCT FROM (l.situacao, l.total);
    GET DIAGNOSTICS different = ROW_COUNT;
    INSERT INTO public.pos_orders (company_id, connector, generation, order_ref, version, created_at, due_at)
        SELECT DISTINCT p_company, p_connector, p_generation, l.pedido, 0, moment, moment
        FROM jsonb_to_recordset(p_orders) AS l (pedido text)
        ON CONFLICT ON CONSTRAINT uq_pos_orders_order DO NOTHING;
    GET DIAGNOSTICS added = ROW_COUNT;
    RETURN added + different;
END $$
"""

_FORGET = f"""
CREATE FUNCTION forget_pos_orders() RETURNS bigint
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    gone bigint;
BEGIN
    DELETE FROM public.pos_orders o
        WHERE greatest(o.created_at, o.last_event_at, o.observed_at) < clock_timestamp() - interval '{_KEPT} days';
    GET DIAGNOSTICS gone = ROW_COUNT;
    RETURN gone;
END $$
"""  # noqa: S608 (só constantes daqui)

_OUT = (
    "step", "sale", "claim", "company", "connector", "generation", "order_ref", "events", "store_ref", "seller_ref",
    "status_ref", "total", "age",
)  # fmt: skip
_COPY = "\n        ".join(f"{name} := picked.{name};" for name in _OUT)

_FOR_POLICY = {"actor_sale_stores()": _STORES, "actor_sale_codes()": _SELLERS, "actor_generations()": _CURRENT}
_INTERNAL = {"next_pos_version(uuid)": _VERSION, "open_pos_claim(uuid, text, integer, text)": _OPEN}
_FOR_API = {**_FOR_POLICY, "request_pos_check(uuid)": _ASK}
_FOR_WORKER = {
    "claim_pos_order(uuid)": _CLAIM.replace("{copy}", _COPY),
    "claim_due_pos_order()": _DUE.replace("{copy}", _COPY),
    "settle_pos_order(uuid, integer, uuid[], boolean, text, jsonb)": _SETTLE,
    "claim_pos_listing(integer)": _LISTING,
    "note_listed_pos_orders(uuid, text, integer, jsonb)": _LISTED,
    "forget_pos_orders()": _FORGET,
}
_REPLACED = "begin_bling_event(uuid)", "finish_bling_event(uuid, text, text)"  # de quando o aviso só era guardado
# O que o worker passa a usar da conexão. Autorizar, desconectar e ver a saúde continuam só com a API.
_SHARED = (
    "actor_company()",
    "actor_role()",
    "take_bling_turn(text, text, double precision, double precision)",
    "bling_pause(text)",
    "hold_bling(text, integer, double precision)",
    "note_bling_call(text, integer, text, integer, integer, boolean, bytea, text[], text[])",
    "begin_bling_renewal(text, integer, integer, uuid, integer)",
    "finish_bling_renewal(uuid, text[], timestamptz, integer, bytea, bytea, bytea)",
    "fail_bling_renewal(uuid, boolean)",
    "settle_bling_renewal(uuid)",
    "refuse_bling_authorization(text, integer, integer)",
)
_READ_BY_WORKER = {
    "bling_connections": "company_id = (SELECT actor_company())",
    "bling_credentials": "company_id = (SELECT actor_company())",
    "business_rules": "company_id = (SELECT actor_company()) AND published_at IS NOT NULL",
}


def _previous(number: str):
    return context.script.get_revision(number).module


def upgrade() -> None:
    moment, code = _previous("0023")._moment, _previous("0028")._code
    number = lambda name, start="0", kind=sa.Integer: sa.Column(  # noqa: E731
        name, kind(), server_default=sa.text(start), nullable=False
    )
    op.create_table(
        "pos_companies",
        sa.Column("company_id", sa.Uuid(), nullable=False),
        number("version", kind=sa.BigInteger),
        moment("listed_at", nullable=True),
        sa.ForeignKeyConstraint(
            ["company_id"], ["companies.id"], name=op.f("fk_pos_companies_company_id_companies"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("company_id", name=op.f("pk_pos_companies")),
    )
    op.create_table(
        "pos_orders",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("connector", sa.String(length=20), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        code("order_ref", nullable=False),
        code("number"),
        code("store_ref"),
        code("seller_ref"),
        code("status_ref"),
        sa.Column("stage", sa.String(length=20), server_default=sa.text("'unknown'"), nullable=False),
        sa.Column("doubt", sa.String(length=40), server_default=sa.text("'not_read'"), nullable=True),
        sa.Column("total", sa.Numeric(20, 6), nullable=True),
        sa.Column("items", postgresql.JSONB(), server_default=sa.text("'[]'"), nullable=False),
        sa.Column("rules_number", sa.Integer(), nullable=True),
        number("revision"),
        number("version", kind=sa.BigInteger),
        number("claims"),
        number("applied"),
        number("failures"),
        moment("created_at", nullable=False),
        *(
            moment(name, nullable=True)
            for name in (
                "first_event_at",
                "last_event_at",
                "waiting_since",
                "observed_at",
                "changed_at",
                "due_at",
                "requested_at",
                "deleted_at",
            )
        ),  # fmt: skip
        sa.CheckConstraint(f"stage::text IN ({_STAGES})", name=op.f("ck_pos_orders_stage_known")),
        sa.CheckConstraint(
            "(deleted_at IS NOT NULL) = (stage::text = 'deleted')", name=op.f("ck_pos_orders_deleted_stays")
        ),
        _previous("0028")._connection_key("pos_orders"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_pos_orders")),
        sa.UniqueConstraint("company_id", "connector", "generation", "order_ref", name=op.f("uq_pos_orders_order")),
        sa.UniqueConstraint("company_id", "id", name=op.f("uq_pos_orders_company_id_id")),
    )
    op.create_index("ix_pos_orders_version", "pos_orders", ["company_id", "version"])
    op.create_index("ix_pos_orders_due", "pos_orders", ["due_at"], postgresql_where=sa.text("due_at IS NOT NULL"))
    op.create_index("ix_bling_events_order", "bling_events", ["company_id", "connector", "order_ref", "occurred_at"])
    functions = {**_FOR_POLICY, **_INTERNAL, "request_pos_check(uuid)": _ASK, **_FOR_WORKER}
    for statement in (*_actors(service=True).values(), *functions.values()):
        op.execute(statement)
    op.execute(f"DROP FUNCTION {', '.join(_REPLACED)}")
    op.execute(f"REVOKE EXECUTE ON FUNCTION {', '.join(functions)} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {', '.join(_FOR_API)} TO {_API}")
    op.execute(f"GRANT EXECUTE ON FUNCTION {', '.join((*_FOR_WORKER, *_SHARED))} TO {_WORKER}")
    for table, reads in (("pos_orders", _SEES), ("pos_companies", "company_id = (SELECT actor_company())")):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY own_company ON {table} FOR SELECT TO {_API} USING ({reads})")
        op.execute(f"GRANT SELECT ON {table} TO {_API}")
    for table, reads in _READ_BY_WORKER.items():
        op.execute(f"CREATE POLICY service ON {table} FOR SELECT TO {_WORKER} USING ({reads})")
        op.execute(f"GRANT SELECT ON {table} TO {_WORKER}")


def downgrade() -> None:
    for table in _READ_BY_WORKER:
        op.execute(f"REVOKE SELECT ON {table} FROM {_WORKER}")  # noqa: S608 (só constantes daqui)
        op.execute(f"DROP POLICY service ON {table}")
    op.execute(f"REVOKE EXECUTE ON FUNCTION {', '.join(_SHARED)} FROM {_WORKER}")
    op.drop_index("ix_bling_events_order", "bling_events")
    op.execute("DROP POLICY own_company ON pos_orders")
    op.execute(f"DROP FUNCTION {', '.join((*_FOR_WORKER, *_FOR_API, *_INTERNAL))}")
    op.drop_table("pos_orders")
    op.drop_table("pos_companies")
    before = _previous("0028")._FOR_WORKER
    for statement in (*_actors(service=False).values(), *(before[name] for name in _REPLACED)):
        op.execute(statement)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {', '.join(_REPLACED)} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {', '.join(_REPLACED)} TO {_WORKER}")
