"""O que a pessoa fez com a sugestão e o que aconteceu com a venda depois. Desenho em docs/OFFERS.md.

Revisão: 0036
Anterior: 0035

- `offer_answers`: "já ofereci", "dispensada" e "incompatível". Uma linha por resposta, que nunca muda.
- `offers.added_at` e `added_when`: a primeira vez que a peça Y apareceu na venda, e se foi depois da sugestão.
- `offers.seller_ref`: de quem era a venda ao sugerir. Se ela terminar com outra pessoa, não conta para esta.

O resto (finalizada, cancelada, Y ainda presente) é lido da própria venda, que a conferência periódica corrige. Nada
aqui altera o Bling, e nada aqui prova que a sugestão causou a inclusão.
"""

import sqlalchemy as sa
from alembic import context, op

revision = "0036"
down_revision = "0035"
branch_labels = None
depends_on = None

_API = "bling_ai_api"
_LIMITS = "p_idle integer, p_seller_idle integer"
_KINDS = "'offered', 'dismissed', 'incompatible'"
_WHEN = "'after', 'before', 'unclear'"
# Quem oferece responde depois de atender. Passado isto, a memória já não é confiável.
_ANSWER_HOURS = 4

# Chamada a cada leitura completa da venda, na transação dela. O horário vem dos avisos do Bling: a leitura pode ter
# demorado. Sem um aviso, ou com avisos dos dois lados da sugestão, não se sabe quando Y entrou.
_NOTE = """
CREATE FUNCTION note_offered_item(p_sale uuid, p_events uuid[]) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    first_at timestamptz;
    last_at timestamptz;
BEGIN
    SELECT min(least(e.occurred_at, e.received_at)), max(least(e.occurred_at, e.received_at)) INTO first_at, last_at
        FROM public.bling_events e WHERE e.id = ANY(p_events);
    UPDATE public.offers o SET added_at = clock_timestamp(), added_when = CASE
            WHEN last_at <= coalesce(o.seen_at, o.created_at) THEN 'before'
            WHEN first_at > coalesce(o.seen_at, o.created_at) THEN 'after'
            ELSE 'unclear' END
        FROM public.offer_rule_versions v, public.pos_orders s
        WHERE o.sale_id = p_sale AND o.added_at IS NULL AND v.id = o.version_id AND s.id = p_sale
          AND public.sale_has_item(s.items, v.offer_product);
END $$
"""

_HAS = """
CREATE FUNCTION sale_has_item(p_items jsonb, p_product text) RETURNS boolean
LANGUAGE sql IMMUTABLE SET search_path = '' AS $$
    SELECT EXISTS (SELECT FROM jsonb_array_elements(coalesce(p_items, '[]')) AS i
        WHERE i ->> 'produto' = p_product AND (i ->> 'quantidade')::numeric > 0)
$$
"""

# --- a pessoa -------------------------------------------------------------------------------

# "Já ofereci" pode ser seguida de uma das outras: a cliente não quis, ou a peça não servia. As outras são finais.
# Responder retira a sugestão: nenhum aviso que ainda esperava sai depois disto.
_ANSWER = f"""
CREATE FUNCTION answer_offer(p_session bytea, p_offer uuid, p_kind text, {_LIMITS}, OUT step text, OUT result text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    who record;
    known public.offers;
    moment timestamptz;
    given text[];
BEGIN
    SELECT * INTO who FROM public.offer_reader(p_session, p_idle, p_seller_idle);
    step := who.step;
    IF step <> 'ready' THEN
        RETURN;
    END IF;
    SELECT * INTO known FROM public.offers o
        WHERE o.id = p_offer AND o.company_id = who.company AND o.user_id = who.person AND o.mode = 'live'
          AND o.delivered_at IS NOT NULL AND who.computer IS NOT NULL
          AND public.works_at_unit(o.company_id, o.user_id, o.unit_id) FOR UPDATE;
    moment := clock_timestamp();
    IF known.id IS NULL THEN
        result := 'missing';
        RETURN;
    END IF;
    given := ARRAY(SELECT a.kind FROM public.offer_answers a WHERE a.offer_id = known.id);
    result := CASE
        WHEN p_kind = ANY(given) THEN 'repeated'
        WHEN given && ARRAY['dismissed', 'incompatible'] OR p_kind = 'offered' AND given <> '{{}}' THEN 'conflict'
        WHEN known.created_at < moment - interval '{_ANSWER_HOURS} hours' THEN 'late'
        ELSE 'recorded' END;
    IF result <> 'recorded' THEN
        RETURN;
    END IF;
    INSERT INTO public.offer_answers (company_id, offer_id, kind, sale_revision, created_at)
        SELECT known.company_id, known.id, p_kind, s.revision, moment FROM public.pos_orders s
        WHERE s.id = known.sale_id;
    UPDATE public.offers o SET seen_at = coalesce(o.seen_at, moment), withdrawn_at = coalesce(o.withdrawn_at, moment),
        withdrawal = coalesce(o.withdrawal, 'respondida') WHERE o.id = known.id;
END $$
"""  # noqa: S608 (só constantes daqui)

# As que a pessoa recebeu há pouco e ainda pode responder, mesmo que a venda já tenha andado.
_RECENT = f"""
CREATE FUNCTION recent_offers(p_session bytea, {_LIMITS}, OUT step text, OUT offers jsonb)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    who record;
BEGIN
    SELECT * INTO who FROM public.offer_reader(p_session, p_idle, p_seller_idle);
    step := who.step;
    SELECT coalesce(jsonb_agg(jsonb_build_object('id', o.id, 'number', s.number, 'trigger', v.trigger_name,
            'trigger_code', v.trigger_code, 'offer', v.offer_name, 'offer_code', v.offer_code, 'unit', u.name,
            'created_at', o.created_at,
            'offered', EXISTS (SELECT FROM public.offer_answers a WHERE a.offer_id = o.id))
            ORDER BY o.created_at DESC, o.id), '[]')
        INTO offers FROM public.offers o JOIN public.pos_orders s ON s.id = o.sale_id
        JOIN public.offer_rule_versions v ON v.id = o.version_id JOIN public.units u ON u.id = o.unit_id
        WHERE o.company_id = who.company AND o.user_id = who.person AND who.computer IS NOT NULL AND o.mode = 'live'
          AND o.delivered_at IS NOT NULL AND (o.withdrawn_at IS NOT NULL OR o.expires_at <= clock_timestamp())
          AND o.created_at > clock_timestamp() - interval '{_ANSWER_HOURS} hours'
          AND public.works_at_unit(o.company_id, o.user_id, o.unit_id)
          AND NOT EXISTS (SELECT FROM public.offer_answers a WHERE a.offer_id = o.id AND a.kind <> 'offered');
END $$
"""  # noqa: S608 (só constantes daqui)

# --- quem acompanha a loja ------------------------------------------------------------------

# Só fatos. Como contá-los é decidido em app/offers/results.py, em um lugar só. O vendedor não alcança nada daqui.
_RESULTS = """
CREATE FUNCTION offer_results(p_since timestamptz, p_limit integer) RETURNS TABLE (
    id uuid, created_at timestamptz, live boolean, rule uuid, title text, version integer, unit text, person text,
    number text, trigger text, offer text, delivered boolean, received boolean, seen boolean, answers text[],
    stage text, doubt boolean, followed boolean, same_seller boolean, added_when text, present boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT o.id, o.created_at, o.mode = 'live', v.rule_id, v.title, v.number, u.name, p.name,
        s.number, v.trigger_name, v.offer_name, o.delivered_at IS NOT NULL,
        EXISTS (SELECT FROM public.offer_pushes h WHERE h.offer_id = o.id AND h.received_at IS NOT NULL),
        o.seen_at IS NOT NULL, ARRAY(SELECT a.kind::text FROM public.offer_answers a WHERE a.offer_id = o.id
                                     ORDER BY a.id),
        s.stage, s.doubt IS NOT NULL,
        -- Ainda há quem corrija esta venda: a conexão é a mesma, e a conferência periódica não desistiu dela.
        EXISTS (SELECT FROM public.bling_connections c WHERE c.company_id = s.company_id AND c.connector = s.connector
                AND c.generation = s.generation AND c.status = 'active')
            AND coalesce(s.last_event_at, s.created_at) > clock_timestamp() - interval '2 days',
        o.seller_ref IS NOT DISTINCT FROM s.seller_ref, o.added_when,
        public.sale_has_item(s.items, v.offer_product)
    FROM public.offers o JOIN public.pos_orders s ON s.id = o.sale_id
    JOIN public.offer_rule_versions v ON v.id = o.version_id JOIN public.units u ON u.id = o.unit_id
    JOIN public.users p ON p.id = o.user_id
    WHERE o.company_id = public.actor_company() AND o.created_at > p_since AND public.actor_reaches_unit(o.unit_id)
      AND (public.actor_role() IN ('owner', 'admin') OR public.actor_role() = 'manager' AND o.mode = 'live')
    ORDER BY o.created_at DESC, o.id LIMIT p_limit
$$
"""

_INTERNAL = {"sale_has_item(jsonb, text)": _HAS, "note_offered_item(uuid, uuid[])": _NOTE}
_FOR_API = {
    "answer_offer(bytea, uuid, text, integer, integer)": _ANSWER,
    "recent_offers(bytea, integer, integer)": _RECENT,
    "offer_results(timestamptz, integer)": _RESULTS,
}


def _previous(number: str):
    return context.script.get_revision(number).module


def _settle(noting: bool) -> str:
    text = _previous("0033")._settle(asking=True)
    if not noting:
        return text
    old = "    IF p_finish AND p_doubt IS NULL AND p_content IS NOT NULL THEN\n"
    new = (
        "    IF p_doubt IS NULL AND p_content IS NOT NULL THEN\n"
        "        PERFORM public.note_offered_item(p_sale, p_events);\n    END IF;\n"
    )
    return _previous("0034")._change(text, (old, new + old))


def _emit(keeping: bool) -> str:
    text = _previous("0035")._emit(pushing=True)
    if not keeping:
        return text
    return _previous("0034")._change(
        text,
        (
            "sale_revision, available, created_at, expires_at)",
            "sale_revision, seller_ref, available, created_at,\n                expires_at)",
        ),
        ("sale.revision, p_available, moment,", "sale.revision, sale.seller_ref, p_available, moment,"),
    )


def upgrade() -> None:
    op.add_column("offers", sa.Column("seller_ref", sa.String(length=64), nullable=True))
    op.add_column("offers", sa.Column("added_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("offers", sa.Column("added_when", sa.String(length=20), nullable=True))
    op.create_check_constraint(op.f("ck_offers_added_when_known"), "offers", f"added_when::text IN ({_WHEN})")
    op.create_check_constraint(op.f("ck_offers_added_whole"), "offers", "(added_at IS NULL) = (added_when IS NULL)")
    op.create_table(
        "offer_answers",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("offer_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        # Como a venda estava ao responder. Quem respondeu é quem recebeu, e já está em `offers`.
        sa.Column("sale_revision", sa.Integer(), nullable=False),
        _previous("0023")._moment("created_at", nullable=False),
        sa.CheckConstraint(f"kind::text IN ({_KINDS})", name=op.f("ck_offer_answers_kind_known")),
        sa.ForeignKeyConstraint(
            ["company_id", "offer_id"],
            ["offers.company_id", "offers.id"],
            name=op.f("fk_offer_answers_offers"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_offer_answers")),
        sa.UniqueConstraint("offer_id", "kind", name="uq_offer_answers_once"),
    )
    for statement in (*_INTERNAL.values(), *_FOR_API.values(), _settle(noting=True), _emit(keeping=True)):
        op.execute(statement)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {', '.join((*_INTERNAL, *_FOR_API))} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {', '.join(_FOR_API)} TO {_API}")
    op.execute("ALTER TABLE offer_answers ENABLE ROW LEVEL SECURITY")  # ninguém lê direto: só as funções acima


def downgrade() -> None:
    op.execute(_emit(keeping=False))
    op.execute(_settle(noting=False))
    op.execute(f"DROP FUNCTION {', '.join((*_FOR_API, *_INTERNAL))}")
    op.drop_table("offer_answers")
    for name in ("added_whole", "added_when_known"):
        op.drop_constraint(op.f(f"ck_offers_{name}"), "offers")
    for name in ("added_when", "added_at", "seller_ref"):
        op.drop_column("offers", name)
