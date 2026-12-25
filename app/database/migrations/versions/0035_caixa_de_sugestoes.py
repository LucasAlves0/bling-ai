"""A caixa de sugestões de cada pessoa e os avisos do navegador. Desenho em docs/OFFERS.md.

Revisão: 0035
Anterior: 0034

- `offers` passa a guardar quando a sugestão chegou à página, quando foi vista e quando deixou de valer.
- `offer_preferences`: a pessoa pode parar de receber.
- `push_subscriptions`: os navegadores em que alguém pediu avisos. O endereço fica cifrado e é apagado ao encerrar.
- `offer_pushes`: um aviso por sugestão e navegador. Aceito pelo serviço, recebido e visto são coisas diferentes.

A validade é conferida **de novo** em cada leitura, em cada envio e quando o navegador recebe. Quem pergunta prova quem
é com a sessão, e a sugestão só aparece no computador para onde foi decidida.
"""

import sqlalchemy as sa
from alembic import context, op

revision = "0035"
down_revision = "0034"
branch_labels = None
depends_on = None

_API = "bling_ai_api"
_WORKER = "bling_ai_worker"
_LIMITS = "p_idle integer, p_seller_idle integer"
_TRIES = 3
_RETRY_SECONDS = 15
_STUCK_SECONDS = 60
# Entre dois avisos à mesma pessoa. A sugestão continua na caixa; só o toque do computador é poupado.
_QUIET_SECONDS = 60
_STATES = "'created', 'sending', 'accepted', 'received', 'failed', 'expired', 'withdrawn', 'unsubscribed', 'skipped'"
_ENDS = "'left', 'replaced', 'computer_ended', 'gone', 'unreadable'"
# O que não tem volta: a sugestão some da caixa e não reaparece, mesmo que a venda ou a regra voltem atrás.
_FINAL = "'desligada', 'venda_nao_aberta', 'sem_o_produto_x', 'produto_y_ja_incluido', 'regra_mudou'"

# --- quem pergunta --------------------------------------------------------------------------

# A pessoa e o computador vêm da sessão, e nunca do navegador. Sem computador autorizado, `computer` fica vazio.
_READER = f"""
CREATE FUNCTION offer_reader(p_session bytea, {_LIMITS}, OUT step text, OUT company uuid, OUT person uuid,
                             OUT computer uuid)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    known public.sessions;
BEGIN
    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_session;
    step := public.session_step(known, p_idle, p_seller_idle);
    IF step <> 'ready' THEN
        step := CASE step WHEN 'idle' THEN 'expired' ELSE step END;
        RETURN;
    END IF;
    company := known.company_id;
    person := known.user_id;
    SELECT c.id INTO computer FROM public.computers c
        WHERE c.session_id = known.id AND c.company_id = company AND c.user_id = person AND c.approved_at IS NOT NULL
          AND c.ended_at IS NULL AND c.expires_at > clock_timestamp()
        ORDER BY c.seen_at DESC LIMIT 1;
END $$
"""  # noqa: S608 (só constantes daqui)

# Por que uma sugestão não vale mais; nulo se ainda vale. As condições são as de app/offers/engine.py e as de
# `emit_offer`, menos o estoque: conferi-lo de novo custaria uma consulta ao Bling por leitura da página.
_PROBLEM = f"""
CREATE FUNCTION offer_problem(p_offer uuid, p_live boolean, {_LIMITS}) RETURNS text
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    known public.offers;
    sale public.pos_orders;
    version public.offer_rule_versions;
    rule public.offer_rules;
    place record;
    moment timestamptz := clock_timestamp();
BEGIN
    SELECT * INTO known FROM public.offers o WHERE o.id = p_offer;
    SELECT * INTO sale FROM public.pos_orders s WHERE s.id = known.sale_id;
    SELECT * INTO version FROM public.offer_rule_versions v WHERE v.id = known.version_id;
    SELECT * INTO rule FROM public.offer_rules r WHERE r.id = version.rule_id;
    IF known.id IS NULL OR known.mode <> 'live' THEN
        RETURN 'desconhecida';
    ELSIF known.withdrawn_at IS NOT NULL THEN
        RETURN known.withdrawal;
    ELSIF known.expires_at <= moment THEN
        RETURN 'vencida';
    ELSIF NOT p_live THEN
        RETURN 'avisos_desligados';
    ELSIF NOT EXISTS (SELECT FROM public.offer_settings s
                      WHERE s.company_id = known.company_id AND s.mode = 'live') THEN
        RETURN 'desligada';
    ELSIF sale.stage <> 'open' THEN
        RETURN 'venda_nao_aberta';
    ELSIF sale.doubt IS NOT NULL THEN
        RETURN 'venda_com_duvida';
    ELSIF EXISTS (SELECT FROM jsonb_array_elements(sale.items) AS i
                  WHERE i ->> 'produto' = version.offer_product) THEN
        RETURN 'produto_y_ja_incluido';
    ELSIF NOT EXISTS (SELECT FROM jsonb_array_elements(sale.items) AS i
                      WHERE i ->> 'produto' = version.trigger_product AND (i ->> 'quantidade')::numeric > 0) THEN
        RETURN 'sem_o_produto_x';
    ELSIF version.ended_at IS NOT NULL OR rule.paused_at IS NOT NULL OR rule.archived_at IS NOT NULL
        OR version.ends_at <= moment
        OR NOT public.bling_link_holds(sale.company_id, version.connector, version.generation, version.account_id) THEN
        RETURN 'regra_mudou';
    ELSIF EXISTS (SELECT FROM public.offer_preferences p WHERE p.company_id = known.company_id
                  AND p.user_id = known.user_id AND p.paused_at IS NOT NULL) THEN
        RETURN 'pessoa_pausou';
    END IF;
    SELECT * INTO place FROM public.resolve_bling_destination(sale.company_id, sale.connector, sale.generation,
        sale.store_ref, nullif(sale.seller_ref, '0'), NULL, p_idle, p_seller_idle);
    IF place.outcome <> 'found' THEN
        RETURN place.outcome;
    ELSIF (place.user_id, place.unit_id, place.computer)
        IS DISTINCT FROM (known.user_id, known.unit_id, known.computer_id) THEN
        RETURN 'destino_mudou';
    END IF;
    RETURN NULL;
END $$
"""  # noqa: S608 (só constantes daqui)

_CHECK = f"""
CREATE FUNCTION check_offer(p_offer uuid, p_live boolean, {_LIMITS}) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    problem text := public.offer_problem(p_offer, p_live, p_idle, p_seller_idle);
BEGIN
    IF problem IN ({_FINAL}) THEN
        UPDATE public.offers o SET withdrawn_at = clock_timestamp(), withdrawal = problem
            WHERE o.id = p_offer AND o.withdrawn_at IS NULL;
    END IF;
    RETURN problem;
END $$
"""  # noqa: S608 (só constantes daqui)

# --- a página -------------------------------------------------------------------------------

_INBOX = f"""
CREATE FUNCTION offer_inbox(p_session bytea, p_live boolean, {_LIMITS}, OUT step text, OUT mode text,
                            OUT computer uuid, OUT paused boolean, OUT subscribed boolean, OUT now timestamptz,
                            OUT offers jsonb)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    who record;
    valid uuid[] := '{{}}';
    one uuid;
BEGIN
    SELECT * INTO who FROM public.offer_reader(p_session, p_idle, p_seller_idle);
    step := who.step;
    IF step <> 'ready' THEN
        RETURN;
    END IF;
    computer := who.computer;
    now := clock_timestamp();
    mode := coalesce((SELECT s.mode FROM public.offer_settings s WHERE s.company_id = who.company), 'off');
    paused := EXISTS (SELECT FROM public.offer_preferences p
        WHERE p.company_id = who.company AND p.user_id = who.person AND p.paused_at IS NOT NULL);
    subscribed := EXISTS (SELECT FROM public.push_subscriptions s
        WHERE s.company_id = who.company AND s.computer_id = who.computer AND s.ended_at IS NULL);
    FOR one IN SELECT o.id FROM public.offers o
        WHERE o.company_id = who.company AND o.user_id = who.person AND o.computer_id = who.computer
          AND o.mode = 'live' AND o.withdrawn_at IS NULL AND o.expires_at > clock_timestamp()
    LOOP
        IF public.check_offer(one, p_live, p_idle, p_seller_idle) IS NULL THEN
            valid := valid || one;
        END IF;
    END LOOP;
    UPDATE public.offers o SET delivered_at = clock_timestamp() WHERE o.id = ANY(valid) AND o.delivered_at IS NULL;
    SELECT coalesce(jsonb_agg(jsonb_build_object('id', o.id, 'number', s.number, 'trigger', v.trigger_name,
            'trigger_code', v.trigger_code, 'offer', v.offer_name, 'offer_code', v.offer_code, 'note', v.note,
            'unit', u.name, 'available', o.available::text, 'created_at', o.created_at, 'expires_at', o.expires_at,
            'seen_at', o.seen_at) ORDER BY o.created_at DESC, o.id), '[]')
        INTO offers FROM public.offers o JOIN public.pos_orders s ON s.id = o.sale_id
        JOIN public.offer_rule_versions v ON v.id = o.version_id JOIN public.units u ON u.id = o.unit_id
        WHERE o.id = ANY(valid);
END $$
"""  # noqa: S608 (só constantes daqui)

# Só o que ainda vale e está neste computador. Repetir não muda a primeira data.
_SEEN = f"""
CREATE FUNCTION mark_offers_seen(p_session bytea, p_offers uuid[], {_LIMITS}, OUT step text, OUT seen integer)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    who record;
BEGIN
    SELECT * INTO who FROM public.offer_reader(p_session, p_idle, p_seller_idle);
    step := who.step;
    UPDATE public.offers o SET seen_at = clock_timestamp()
        WHERE o.id = ANY(p_offers) AND o.company_id = who.company AND o.user_id = who.person
          AND o.computer_id = who.computer AND o.delivered_at IS NOT NULL AND o.seen_at IS NULL
          AND o.withdrawn_at IS NULL AND o.expires_at > clock_timestamp();
    GET DIAGNOSTICS seen = ROW_COUNT;
END $$
"""  # noqa: S608 (só constantes daqui)

_PAUSE = f"""
CREATE FUNCTION pause_my_offers(p_session bytea, p_paused boolean, {_LIMITS}) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    who record;
BEGIN
    SELECT * INTO who FROM public.offer_reader(p_session, p_idle, p_seller_idle);
    IF who.step = 'ready' THEN
        INSERT INTO public.offer_preferences AS p (company_id, user_id, paused_at)
            VALUES (who.company, who.person, CASE WHEN p_paused THEN clock_timestamp() END)
            ON CONFLICT (company_id, user_id) DO UPDATE
                SET paused_at = CASE WHEN p_paused THEN coalesce(p.paused_at, clock_timestamp()) END;
    END IF;
    RETURN who.step;
END $$
"""  # noqa: S608 (só constantes daqui)

# --- os navegadores -------------------------------------------------------------------------

# Um navegador só avisa uma pessoa: quem pede por último fica com ele. A anterior precisa pedir de novo.
_SUBSCRIBE = f"""
CREATE FUNCTION subscribe_push(p_session bytea, p_id uuid, p_endpoint bytea, p_version integer, p_sealed bytea,
                               {_LIMITS}) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    who record;
BEGIN
    SELECT * INTO who FROM public.offer_reader(p_session, p_idle, p_seller_idle);
    IF who.step <> 'ready' THEN
        RETURN who.step;
    END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended('push:' || encode(p_endpoint, 'hex'), 0));
    PERFORM FROM public.computers c WHERE c.id = who.computer AND c.ended_at IS NULL FOR UPDATE;
    IF NOT FOUND THEN
        RETURN 'no_computer';
    END IF;
    UPDATE public.push_subscriptions s SET ended_at = clock_timestamp(), end_reason = 'replaced', sealed = NULL
        WHERE s.ended_at IS NULL AND (s.endpoint_hash = p_endpoint OR s.computer_id = who.computer);
    INSERT INTO public.push_subscriptions
            (id, company_id, user_id, computer_id, endpoint_hash, key_version, sealed, created_at)
        VALUES (p_id, who.company, who.person, who.computer, p_endpoint, p_version, p_sealed, clock_timestamp());
    RETURN 'subscribed';
END $$
"""  # noqa: S608 (só constantes daqui)

_UNSUBSCRIBE = f"""
CREATE FUNCTION unsubscribe_push(p_session bytea, {_LIMITS}) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    who record;
BEGIN
    SELECT * INTO who FROM public.offer_reader(p_session, p_idle, p_seller_idle);
    UPDATE public.push_subscriptions s SET ended_at = clock_timestamp(), end_reason = 'left', sealed = NULL
        WHERE s.company_id = who.company AND s.computer_id = who.computer AND s.ended_at IS NULL;
    RETURN who.step;
END $$
"""  # noqa: S608 (só constantes daqui)

_COMPUTER_ENDED = """
CREATE FUNCTION end_push_subscriptions() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
    UPDATE public.push_subscriptions s SET ended_at = NEW.ended_at, end_reason = 'computer_ended', sealed = NULL
        WHERE s.computer_id = NEW.id AND s.ended_at IS NULL;
    RETURN NULL;
END $$
"""

# O navegador acordou com o aviso. Só mostra se a mesma pessoa ainda está nele e a sugestão ainda vale.
_RECEIVE = f"""
CREATE FUNCTION receive_offer_push(p_session bytea, p_push uuid, p_live boolean, {_LIMITS}, OUT step text,
                                   OUT show boolean)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    who record;
    known public.offer_pushes;
    offer public.offers;
BEGIN
    show := false;
    SELECT * INTO who FROM public.offer_reader(p_session, p_idle, p_seller_idle);
    step := who.step;
    SELECT * INTO known FROM public.offer_pushes p WHERE p.id = p_push AND p.company_id = who.company FOR UPDATE;
    SELECT * INTO offer FROM public.offers o WHERE o.id = known.offer_id;
    IF step <> 'ready' OR offer.user_id IS DISTINCT FROM who.person
        OR offer.computer_id IS DISTINCT FROM who.computer THEN
        RETURN;
    END IF;
    -- A resposta do serviço pode chegar depois do navegador: `finish_offer_push` não volta este estado atrás.
    UPDATE public.offer_pushes p SET state = 'received', received_at = clock_timestamp()
        WHERE p.id = known.id AND p.received_at IS NULL AND p.sent_at IS NOT NULL;
    show := public.check_offer(offer.id, p_live, p_idle, p_seller_idle) IS NULL AND offer.seen_at IS NULL;
END $$
"""  # noqa: S608 (só constantes daqui)

# --- o worker -------------------------------------------------------------------------------

_CLAIM = f"""
CREATE FUNCTION claim_offer_push(p_live boolean, {_LIMITS}, OUT push uuid, OUT attempt integer, OUT company uuid,
                                 OUT subscription uuid, OUT key_version integer, OUT sealed bytea, OUT seconds integer)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    known public.offer_pushes;
    offer public.offers;
    target public.push_subscriptions;
    problem text;
    ending text;
    moment timestamptz;
BEGIN
    LOOP
        moment := clock_timestamp();
        SELECT p.* INTO known FROM public.offer_pushes p
            JOIN public.offers o ON o.id = p.offer_id JOIN public.pos_orders s ON s.id = o.sale_id
            WHERE (p.state = 'created' AND (p.claimed_at IS NULL
                       OR p.claimed_at < moment - interval '{_RETRY_SECONDS} seconds')
                   OR p.state = 'sending' AND p.claimed_at < moment - interval '{_STUCK_SECONDS} seconds')
              -- A venda está sendo lida de novo: espera o resultado, que pode retirar a sugestão.
              AND (s.waiting_since IS NULL OR o.expires_at <= moment)
            ORDER BY p.created_at LIMIT 1 FOR UPDATE OF p SKIP LOCKED;
        IF NOT FOUND THEN
            RETURN;
        END IF;
        SELECT * INTO offer FROM public.offers o WHERE o.id = known.offer_id;
        SELECT * INTO target FROM public.push_subscriptions t WHERE t.id = known.subscription_id;
        problem := public.check_offer(offer.id, p_live, p_idle, p_seller_idle);
        ending := CASE
            WHEN offer.expires_at <= moment THEN 'expired'
            WHEN problem IS NOT NULL THEN 'withdrawn'
            WHEN target.id IS NULL OR target.ended_at IS NOT NULL THEN 'unsubscribed'
            WHEN known.attempts >= {_TRIES} THEN 'failed'
            WHEN offer.seen_at IS NOT NULL THEN 'skipped'
            WHEN EXISTS (SELECT FROM public.offer_pushes p JOIN public.offers o ON o.id = p.offer_id
                WHERE o.company_id = offer.company_id AND o.user_id = offer.user_id AND p.id <> known.id
                  AND p.sent_at > moment - interval '{_QUIET_SECONDS} seconds') THEN 'skipped' END;
        EXIT WHEN ending IS NULL;
        UPDATE public.offer_pushes p SET state = ending, finished_at = moment,
            failure = CASE ending WHEN 'withdrawn' THEN problem ELSE p.failure END WHERE p.id = known.id;
    END LOOP;
    UPDATE public.offer_pushes p SET state = 'sending', claimed_at = moment, attempts = p.attempts + 1,
        sent_at = coalesce(p.sent_at, moment) WHERE p.id = known.id RETURNING p.attempts INTO attempt;
    push := known.id;
    company := offer.company_id;
    subscription := target.id;
    key_version := target.key_version;
    sealed := target.sealed;
    seconds := greatest(1, floor(extract(epoch FROM offer.expires_at - moment)));
END $$
"""  # noqa: S608 (só constantes daqui)

_FINISH = """
CREATE FUNCTION finish_offer_push(p_push uuid, p_attempt integer, p_result text, p_failure text) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    known public.offer_pushes;
BEGIN
    SELECT * INTO known FROM public.offer_pushes p WHERE p.id = p_push FOR UPDATE;
    IF known.id IS NULL OR known.attempts <> p_attempt OR known.finished_at IS NOT NULL THEN
        RETURN false;
    END IF;
    UPDATE public.offer_pushes p SET
        state = CASE WHEN p.state = 'received' THEN 'received' WHEN p_result = 'accepted' THEN 'accepted'
            WHEN p_result = 'retry' THEN 'created' ELSE 'failed' END,
        accepted_at = CASE WHEN p_result = 'accepted' THEN clock_timestamp() END,
        finished_at = CASE WHEN p_result <> 'retry' OR p.state = 'received' THEN clock_timestamp() END,
        failure = p_failure WHERE p.id = p_push;
    IF p_result IN ('gone', 'unreadable') THEN
        UPDATE public.push_subscriptions s SET ended_at = clock_timestamp(), end_reason = p_result, sealed = NULL
            WHERE s.id = known.subscription_id AND s.ended_at IS NULL;
    END IF;
    RETURN true;
END $$
"""

_INTERNAL = {
    "offer_reader(bytea, integer, integer)": _READER,
    "offer_problem(uuid, boolean, integer, integer)": _PROBLEM,
    "check_offer(uuid, boolean, integer, integer)": _CHECK,
    "end_push_subscriptions()": _COMPUTER_ENDED,
}
_FOR_API = {
    "offer_inbox(bytea, boolean, integer, integer)": _INBOX,
    "mark_offers_seen(bytea, uuid[], integer, integer)": _SEEN,
    "pause_my_offers(bytea, boolean, integer, integer)": _PAUSE,
    "subscribe_push(bytea, uuid, bytea, integer, bytea, integer, integer)": _SUBSCRIBE,
    "unsubscribe_push(bytea, integer, integer)": _UNSUBSCRIBE,
    "receive_offer_push(bytea, uuid, boolean, integer, integer)": _RECEIVE,
}
_FOR_WORKER = {
    "claim_offer_push(boolean, integer, integer)": _CLAIM,
    "finish_offer_push(uuid, integer, text, text)": _FINISH,
}
_TABLES = "offer_preferences", "push_subscriptions", "offer_pushes"


def _previous(number: str):
    return context.script.get_revision(number).module


def _emit(pushing: bool) -> str:
    """A sugestão e o aviso dela nascem juntos. Quem pediu para não receber não gasta a única sugestão da venda."""
    timed = _previous("0034")
    text = timed._change(timed._timed()[timed._NEW_EMIT], ("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION"))
    if not pushing:
        return text
    return timed._change(
        text,
        (
            "        WHEN destination.outcome <> 'found' THEN destination.outcome\n",
            "        WHEN settings.mode = 'live' AND EXISTS (SELECT FROM public.offer_preferences p\n"
            "            WHERE p.company_id = sale.company_id AND p.user_id = p_user AND p.paused_at IS NOT NULL)\n"
            "            THEN 'pessoa_pausou'\n"
            "        WHEN destination.outcome <> 'found' THEN destination.outcome\n",
        ),
        (
            "            ELSE 'em_silencio' END;\n",
            "            ELSE 'em_silencio' END;\n"
            "        IF said = 'sugerida' THEN\n"
            "            INSERT INTO public.offer_pushes (company_id, offer_id, subscription_id, created_at)\n"
            "                SELECT o.company_id, o.id, s.id, moment FROM public.offers o\n"
            "                JOIN public.push_subscriptions s ON s.company_id = o.company_id\n"
            "                    AND s.user_id = o.user_id AND s.computer_id = o.computer_id AND s.ended_at IS NULL\n"
            "                WHERE o.company_id = sale.company_id AND o.sale_id = sale.id;\n"
            "        END IF;\n",
        ),
    )


def upgrade() -> None:
    links = _previous("0023")
    moment = links._moment
    for name in ("delivered_at", "seen_at", "withdrawn_at"):
        op.add_column("offers", sa.Column(name, sa.DateTime(timezone=True), nullable=True))
    op.add_column("offers", sa.Column("withdrawal", sa.String(length=40), nullable=True))
    op.create_check_constraint(
        op.f("ck_offers_withdrawn_whole"), "offers", "(withdrawn_at IS NULL) = (withdrawal IS NULL)"
    )
    op.create_table(
        "offer_preferences",
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        moment("paused_at", nullable=True),
        links._member_key("offer_preferences", "user_id", "user_id"),
        sa.PrimaryKeyConstraint("company_id", "user_id", name=op.f("pk_offer_preferences")),
    )
    op.create_table(
        "push_subscriptions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("computer_id", sa.Uuid(), nullable=False),
        sa.Column("endpoint_hash", sa.LargeBinary(), nullable=False),
        sa.Column("key_version", sa.SmallInteger(), nullable=False),
        sa.Column("sealed", sa.LargeBinary(), nullable=True),
        moment("created_at", nullable=False),
        moment("ended_at", nullable=True),
        sa.Column("end_reason", sa.String(length=20), nullable=True),
        sa.CheckConstraint("octet_length(endpoint_hash) = 32", name=op.f("ck_push_subscriptions_endpoint_is_hashed")),
        sa.CheckConstraint(
            "(ended_at IS NULL) = (end_reason IS NULL) AND (ended_at IS NULL) = (sealed IS NOT NULL)",
            name=op.f("ck_push_subscriptions_ended_whole"),
        ),
        sa.CheckConstraint(f"end_reason::text IN ({_ENDS})", name=op.f("ck_push_subscriptions_end_reason_known")),
        links._member_key("push_subscriptions", "user_id", "user_id"),
        sa.ForeignKeyConstraint(
            ["computer_id"], ["computers.id"], name=op.f("fk_push_subscriptions_computers"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_push_subscriptions")),
    )
    for name in ("endpoint_hash", "computer_id"):
        op.create_index(
            f"uq_push_subscriptions_{name}",
            "push_subscriptions",
            [name],
            unique=True,
            postgresql_where=sa.text("ended_at IS NULL"),
        )
    op.create_table(
        "offer_pushes",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("offer_id", sa.Uuid(), nullable=False),
        # Sem chave estrangeira: as inscrições não voltam de uma cópia de segurança.
        sa.Column("subscription_id", sa.Uuid(), nullable=False),
        sa.Column("state", sa.String(length=20), server_default=sa.text("'created'"), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        moment("created_at", nullable=False),
        moment("claimed_at", nullable=True),
        moment("sent_at", nullable=True),
        moment("accepted_at", nullable=True),
        moment("received_at", nullable=True),
        moment("finished_at", nullable=True),
        sa.Column("failure", sa.String(length=40), nullable=True),
        sa.CheckConstraint(f"state::text IN ({_STATES})", name=op.f("ck_offer_pushes_state_known")),
        sa.CheckConstraint("failure::text ~ '^[a-z_]{3,40}$'", name=op.f("ck_offer_pushes_failure_is_a_code")),
        sa.ForeignKeyConstraint(
            ["company_id", "offer_id"],
            ["offers.company_id", "offers.id"],
            name=op.f("fk_offer_pushes_offers"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_offer_pushes")),
        sa.UniqueConstraint("offer_id", "subscription_id", name="uq_offer_pushes_once"),
    )
    op.create_index(
        "ix_offer_pushes_waiting",
        "offer_pushes",
        ["created_at"],
        postgresql_where=sa.text("state::text IN ('created', 'sending')"),
    )
    for statement in (*_INTERNAL.values(), *_FOR_API.values(), *_FOR_WORKER.values(), _emit(pushing=True)):
        op.execute(statement)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {', '.join((*_INTERNAL, *_FOR_API, *_FOR_WORKER))} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {', '.join(_FOR_API)} TO {_API}")
    op.execute(f"GRANT EXECUTE ON FUNCTION {', '.join(_FOR_WORKER)} TO {_WORKER}")
    op.execute(
        "CREATE TRIGGER end_push_subscriptions AFTER UPDATE OF ended_at ON computers FOR EACH ROW "
        "WHEN (OLD.ended_at IS NULL AND NEW.ended_at IS NOT NULL) EXECUTE FUNCTION end_push_subscriptions()"
    )
    for table in _TABLES:  # ninguém lê direto: só as funções acima
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.execute(_emit(pushing=False))
    op.execute("DROP TRIGGER end_push_subscriptions ON computers")
    op.execute(f"DROP FUNCTION {', '.join((*_FOR_WORKER, *_FOR_API, *_INTERNAL))}")
    for table in reversed(_TABLES):
        op.drop_table(table)
    op.drop_constraint(op.f("ck_offers_withdrawn_whole"), "offers")
    for name in ("withdrawal", "withdrawn_at", "seen_at", "delivered_at"):
        op.drop_column("offers", name)
