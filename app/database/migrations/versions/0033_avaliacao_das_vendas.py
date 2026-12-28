"""Decidir se uma venda merece uma sugestão, e registrar por que sim ou por que não. Desenho em docs/OFFERS.md.

Revisão: 0033
Anterior: 0032

- `offer_settings` diz se a empresa avalia as vendas: desligado, em silêncio ou avisando. Começa desligado, e nada de
  antes de ligar é avaliado.
- `offer_decisions` nasce na mesma transação que guarda a leitura do Bling, e só quando ela respondeu a um aviso. Uma
  conferência nunca cria uma. Se o worker cair no meio, a decisão continua esperando, até ficar velha demais.
- `offers` tem no máximo uma linha por venda, para sempre. `emit_offer` confere tudo de novo com as linhas bloqueadas:
  entre a consulta do estoque e a gravação, a venda, a regra, o vínculo ou o acesso podem ter mudado.
"""

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects import postgresql

revision = "0033"
down_revision = "0032"
branch_labels = None
depends_on = None

_API, _WORKER = "bling_ai_api", "bling_ai_worker"
_AUDITED = "'offer_settings.changed'"
_MODES = "'off', 'shadow', 'live'"
_RETRY_SECONDS = 60
_TRIES = 3

_SET_MODE = """
CREATE FUNCTION set_offer_mode(p_mode text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
    IF public.actor_role() IS DISTINCT FROM 'owner' THEN
        RAISE EXCEPTION 'Só o proprietário liga as sugestões.' USING ERRCODE = 'insufficient_privilege';
    END IF;
    INSERT INTO public.offer_settings (company_id, mode, since) VALUES (public.actor_company(), p_mode,
            clock_timestamp())
        ON CONFLICT (company_id) DO UPDATE SET mode = EXCLUDED.mode, since = EXCLUDED.since
        WHERE offer_settings.mode IS DISTINCT FROM EXCLUDED.mode;
END $$
"""

# Só avisos que chegaram depois de ligar. Os que esperavam a mesma leitura contam uma vez, pelo mais novo.
_ASK = """
CREATE FUNCTION ask_offer_decision(p_sale uuid, p_claim integer, p_events uuid[]) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    sale public.pos_orders;
    settings public.offer_settings;
    happened timestamptz;
BEGIN
    SELECT * INTO sale FROM public.pos_orders o WHERE o.id = p_sale;
    SELECT * INTO settings FROM public.offer_settings s WHERE s.company_id = sale.company_id AND s.mode <> 'off';
    IF NOT FOUND THEN
        RETURN;
    END IF;
    SELECT max(least(e.occurred_at, e.received_at)) INTO happened FROM public.bling_events e
        WHERE e.id = ANY(p_events) AND e.state = 'pending' AND e.received_at > settings.since;
    IF happened IS NULL THEN
        RETURN;
    END IF;
    UPDATE public.offer_decisions d SET outcome = 'substituida', finished_at = clock_timestamp()
        WHERE d.company_id = sale.company_id AND d.sale_id = p_sale AND d.outcome IS NULL;
    INSERT INTO public.offer_decisions (company_id, sale_id, claim, revision, event_at, created_at)
        VALUES (sale.company_id, p_sale, p_claim, sale.revision, happened, clock_timestamp())
        ON CONFLICT ON CONSTRAINT uq_offer_decisions_claim DO NOTHING;
END $$
"""

# A vez de uma decisão. `attempt` identifica quem a pegou: quem demorou demais não grava por cima de quem recomeçou.
_CLAIM = f"""
CREATE FUNCTION claim_offer_decision(p_sale uuid, p_late integer, OUT decision uuid, OUT attempt integer,
        OUT mode text, OUT company uuid, OUT connector text, OUT generation integer, OUT store text, OUT seller text,
        OUT stage text, OUT doubt boolean, OUT items jsonb, OUT revision integer, OUT offered boolean)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    known public.offer_decisions;
    sale public.pos_orders;
    moment timestamptz;
    refused text;
BEGIN
    LOOP
        moment := clock_timestamp();
        SELECT * INTO known FROM public.offer_decisions d
            WHERE d.outcome IS NULL AND (p_sale IS NULL OR d.sale_id = p_sale)
              AND (d.claimed_at IS NULL OR d.claimed_at < moment - interval '{_RETRY_SECONDS} seconds')
            ORDER BY d.created_at LIMIT 1 FOR UPDATE SKIP LOCKED;
        IF NOT FOUND THEN
            RETURN;
        END IF;
        SELECT s.mode INTO mode FROM public.offer_settings s WHERE s.company_id = known.company_id;
        refused := CASE WHEN mode = 'off' THEN 'desligada'
            WHEN known.event_at < moment - make_interval(secs => p_late) THEN 'atrasada'
            WHEN known.attempts >= {_TRIES} THEN 'falha_na_consulta' END;
        EXIT WHEN refused IS NULL;
        UPDATE public.offer_decisions d SET outcome = refused, finished_at = moment WHERE d.id = known.id;
    END LOOP;
    UPDATE public.offer_decisions d SET claimed_at = moment, attempts = d.attempts + 1 WHERE d.id = known.id
        RETURNING d.attempts INTO attempt;
    SELECT * INTO sale FROM public.pos_orders o WHERE o.id = known.sale_id;
    decision := known.id;
    company := sale.company_id;
    connector := sale.connector;
    generation := sale.generation;
    store := sale.store_ref;
    seller := sale.seller_ref;
    stage := sale.stage;
    doubt := sale.doubt IS NOT NULL OR sale.waiting_since IS NOT NULL;
    items := sale.items;
    revision := sale.revision;
    offered := EXISTS (SELECT FROM public.offers f WHERE f.company_id = sale.company_id AND f.sale_id = sale.id);
END $$
"""  # noqa: S608 (só constantes daqui)

_DEPOSITS = """
CREATE FUNCTION unit_bling_deposits(p_company uuid, p_connector text, p_generation integer, p_unit uuid) RETURNS text[]
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT coalesce(array_agg(k.external_id::text ORDER BY k.external_id), '{}') FROM public.bling_deposit_links k
    JOIN public.bling_connections c ON c.company_id = k.company_id AND c.connector = k.connector
    WHERE k.company_id = p_company AND k.connector = p_connector AND k.unit_id = p_unit AND k.ended_at IS NULL
      AND c.generation = p_generation
      AND public.bling_link_holds(p_company, p_connector, k.generation, k.account_id)
$$
"""

_FINISH = """
CREATE FUNCTION finish_offer_decision(p_decision uuid, p_attempt integer, p_outcome text, p_refusals jsonb,
                                      p_calls integer) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
    UPDATE public.offer_decisions d SET outcome = p_outcome, refusals = p_refusals, stock_calls = p_calls,
            finished_at = clock_timestamp()
        WHERE d.id = p_decision AND d.attempts = p_attempt AND d.outcome IS NULL;
    RETURN FOUND;
END $$
"""

# Trava na ordem de `settle_pos_order`: conexão, venda. Depois a regra, que quem pausa também trava.
_EMIT = """
CREATE FUNCTION emit_offer(p_decision uuid, p_attempt integer, p_revision integer, p_version uuid, p_user uuid,
        p_unit uuid, p_computer uuid, p_available numeric, p_refusals jsonb, p_calls integer, p_live boolean,
        p_lasts integer, p_idle integer, p_seller_idle integer) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    known public.offer_decisions;
    sale public.pos_orders;
    version public.offer_rule_versions;
    rule public.offer_rules;
    settings public.offer_settings;
    destination record;
    moment timestamptz;
    said text;
BEGIN
    SELECT * INTO known FROM public.offer_decisions d WHERE d.id = p_decision;
    SELECT * INTO sale FROM public.pos_orders o WHERE o.id = known.sale_id;
    PERFORM FROM public.bling_connections c WHERE c.company_id = sale.company_id AND c.connector = sale.connector
        AND c.generation = sale.generation AND c.status = 'active' FOR SHARE;
    IF NOT FOUND THEN
        said := 'old_connection';
    END IF;
    SELECT * INTO sale FROM public.pos_orders o WHERE o.id = known.sale_id FOR UPDATE;
    SELECT * INTO known FROM public.offer_decisions d WHERE d.id = p_decision FOR UPDATE;
    IF known.outcome IS NOT NULL OR known.attempts <> p_attempt THEN
        RETURN coalesce(known.outcome, 'substituida');
    END IF;
    SELECT * INTO version FROM public.offer_rule_versions v
        WHERE v.company_id = sale.company_id AND v.id = p_version FOR SHARE;
    SELECT * INTO rule FROM public.offer_rules r WHERE r.id = version.rule_id FOR SHARE;
    SELECT * INTO settings FROM public.offer_settings s WHERE s.company_id = sale.company_id FOR SHARE;
    SELECT * INTO destination FROM public.resolve_bling_destination(sale.company_id, sale.connector, sale.generation,
        sale.store_ref, nullif(sale.seller_ref, '0'), NULL, p_idle, p_seller_idle);
    moment := clock_timestamp();
    said := coalesce(said, CASE
        WHEN settings.mode IS NULL OR settings.mode = 'off' THEN 'desligada'
        WHEN settings.mode = 'live' AND NOT p_live THEN 'avisos_desligados'
        WHEN sale.revision <> p_revision OR sale.stage <> 'open' OR sale.doubt IS NOT NULL
            OR sale.waiting_since IS NOT NULL THEN 'venda_mudou'
        WHEN version.id IS NULL OR version.published_at IS NULL OR version.ended_at IS NOT NULL
            OR rule.paused_at IS NOT NULL OR rule.archived_at IS NOT NULL OR version.starts_at > moment
            OR version.ends_at <= moment OR version.min_stock > p_available
            OR NOT public.bling_link_holds(sale.company_id, version.connector, version.generation, version.account_id)
            THEN 'regra_mudou'
        WHEN destination.outcome <> 'found' THEN destination.outcome
        WHEN (destination.user_id, destination.unit_id, destination.computer)
            IS DISTINCT FROM (p_user, p_unit, p_computer) THEN 'destino_mudou'
        END);
    IF said IS NULL THEN
        INSERT INTO public.offers (company_id, sale_id, decision_id, version_id, user_id, unit_id, computer_id, mode,
                sale_revision, available, created_at, expires_at)
            VALUES (sale.company_id, sale.id, p_decision, version.id, p_user, p_unit, p_computer, settings.mode,
                sale.revision, p_available, moment, moment + make_interval(secs => p_lasts))
            ON CONFLICT ON CONSTRAINT uq_offers_sale DO NOTHING;
        said := CASE WHEN NOT FOUND THEN 'ja_sugerida' WHEN settings.mode = 'live' THEN 'sugerida'
            ELSE 'em_silencio' END;
    END IF;
    UPDATE public.offer_decisions d SET outcome = said, refusals = p_refusals, stock_calls = p_calls,
        finished_at = moment WHERE d.id = p_decision;
    RETURN said;
END $$
"""

_FOR_API = {"set_offer_mode(text)": _SET_MODE}
_FOR_WORKER = {
    "claim_offer_decision(uuid, integer)": _CLAIM,
    "unit_bling_deposits(uuid, text, integer, uuid)": _DEPOSITS,
    "finish_offer_decision(uuid, integer, text, jsonb, integer)": _FINISH,
    "emit_offer(uuid, integer, integer, uuid, uuid, uuid, uuid, numeric, jsonb, integer, boolean, integer, integer, "
    "integer)": _EMIT,
}
_INTERNAL = {"ask_offer_decision(uuid, integer, uuid[])": _ASK}
_TABLES = "offer_settings", "offer_decisions", "offers"

_OWN = "company_id = (SELECT actor_company())"
_POLICIES = {
    "offer_settings": _OWN,
    "offer_decisions": f"{_OWN} AND (SELECT actor_role()) IN ('owner', 'admin')",
    # O que foi avaliado em silêncio não chegou a ninguém: só quem administra o vê.
    "offers": f"{_OWN} AND ((SELECT actor_role()) IN ('owner', 'admin') OR mode::text = 'live' AND ("
    "user_id = nullif(current_setting('app.user_id', true), '')::uuid "
    "OR (SELECT actor_role()) = 'manager' AND actor_reaches_unit(unit_id)))",
}


def _previous(number: str):
    return context.script.get_revision(number).module


def _known() -> str:
    rules = _previous("0032")
    return f"{rules._known()}, {rules._AUDITED}"


def _settle(asking: bool) -> str:
    text = _previous("0030")._settle(named=True)
    old = "    IF p_finish OR tries >="
    if text.count(old) != 1:
        raise RuntimeError("A função publicada não é a esperada.")
    new = (
        "    IF p_finish AND p_doubt IS NULL AND p_content IS NOT NULL THEN\n"
        "        PERFORM public.ask_offer_decision(p_sale, p_claim, p_events);\n    END IF;\n"
    )
    return text.replace(old, new + old) if asking else text


def upgrade() -> None:
    links = _previous("0023")
    moment = links._moment
    sale = lambda table: sa.ForeignKeyConstraint(  # noqa: E731
        ["company_id", "sale_id"],
        ["pos_orders.company_id", "pos_orders.id"],
        name=op.f(f"fk_{table}_pos_orders"),
        ondelete="CASCADE",
    )
    op.create_table(
        "offer_settings",
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("mode", sa.String(length=20), server_default=sa.text("'off'"), nullable=False),
        moment("since", nullable=False),
        sa.CheckConstraint(f"mode::text IN ({_MODES})", name=op.f("ck_offer_settings_mode_known")),
        sa.ForeignKeyConstraint(
            ["company_id"], ["companies.id"], name=op.f("fk_offer_settings_company_id_companies"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("company_id", name=op.f("pk_offer_settings")),
    )
    op.create_table(
        "offer_decisions",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("sale_id", sa.Uuid(), nullable=False),
        sa.Column("claim", sa.Integer(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        moment("event_at", nullable=False),
        moment("created_at", nullable=False),
        moment("claimed_at", nullable=True),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        moment("finished_at", nullable=True),
        sa.Column("outcome", sa.String(length=40), nullable=True),
        sa.Column("refusals", postgresql.JSONB(), nullable=True),
        sa.Column("stock_calls", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.CheckConstraint("outcome::text ~ '^[a-z_]{3,40}$'", name=op.f("ck_offer_decisions_outcome_is_a_code")),
        sa.CheckConstraint("(outcome IS NULL) = (finished_at IS NULL)", name=op.f("ck_offer_decisions_finished_whole")),
        sale("offer_decisions"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_offer_decisions")),
        sa.UniqueConstraint("company_id", "id", name=op.f("uq_offer_decisions_company_id_id")),
        sa.UniqueConstraint("company_id", "sale_id", "claim", name="uq_offer_decisions_claim"),
    )
    op.create_index("ix_offer_decisions_created", "offer_decisions", ["company_id", "created_at"])
    op.create_index(
        "ix_offer_decisions_waiting", "offer_decisions", ["created_at"], postgresql_where=sa.text("outcome IS NULL")
    )
    op.create_table(
        "offers",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("sale_id", sa.Uuid(), nullable=False),
        sa.Column("decision_id", sa.Uuid(), nullable=False),
        sa.Column("version_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("unit_id", sa.Uuid(), nullable=False),
        # Sem chave estrangeira: os computadores não voltam de uma cópia de segurança.
        sa.Column("computer_id", sa.Uuid(), nullable=False),
        sa.Column("mode", sa.String(length=20), nullable=False),
        sa.Column("sale_revision", sa.Integer(), nullable=False),
        sa.Column("available", sa.Numeric(20, 4), nullable=False),
        moment("created_at", nullable=False),
        moment("expires_at", nullable=False),
        sa.CheckConstraint("mode::text IN ('shadow', 'live')", name=op.f("ck_offers_mode_known")),
        sale("offers"),
        sa.ForeignKeyConstraint(
            ["company_id", "decision_id"],
            ["offer_decisions.company_id", "offer_decisions.id"],
            name=op.f("fk_offers_offer_decisions"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["company_id", "version_id"],
            ["offer_rule_versions.company_id", "offer_rule_versions.id"],
            name=op.f("fk_offers_offer_rule_versions"),
            ondelete="RESTRICT",
        ),
        links._member_key("offers", "user_id", "user_id"),
        links._unit_key("offers"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_offers")),
        sa.UniqueConstraint("company_id", "id", name=op.f("uq_offers_company_id_id")),
        sa.UniqueConstraint("company_id", "sale_id", name="uq_offers_sale"),
    )
    op.create_index("ix_offers_person", "offers", ["company_id", "user_id", "created_at"])
    _previous("0028")._allow(f"{_known()}, {_AUDITED}")
    for statement in (*_INTERNAL.values(), *_FOR_API.values(), *_FOR_WORKER.values(), _settle(asking=True)):
        op.execute(statement)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {', '.join((*_INTERNAL, *_FOR_API, *_FOR_WORKER))} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {', '.join(_FOR_API)} TO {_API}")
    op.execute(f"GRANT EXECUTE ON FUNCTION {', '.join(_FOR_WORKER)} TO {_WORKER}")
    for table, visible in _POLICIES.items():
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY for_people ON {table} FOR SELECT TO {_API} USING ({visible})")
        op.execute(f"GRANT SELECT ON {table} TO {_API}")


def downgrade() -> None:
    op.execute(_settle(asking=False))
    for table in reversed(_TABLES):
        op.drop_table(table)
    op.execute(f"DROP FUNCTION {', '.join((*_FOR_WORKER, *_FOR_API, *_INTERNAL))}")
    _previous("0028")._allow(_known())
