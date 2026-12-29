"""O que as vendas passadas sugerem que se ofereça junto (Issue 216).

Revisão: 0063
Anterior: 0062

- `learning_runs` é uma análise pedida por alguém; `learning_pairs`, o que ela achou, em contagens. Nenhum pedido,
  cliente ou cesta fica no banco: as vendas são lidas, contadas e esquecidas.
- `learning_reviews` só cresce. Corrigir uma decisão é escrever outra; a mais nova vale.
- Publicar cria regras de sugestão comuns (0032), com a mesma exigência de compatibilidade confirmada. Uma publicação
  em vigor por empresa, e reverter arquiva só as regras que ela criou. Uma regra escrita à mão nunca é tocada.
- Nenhuma função publica sozinha. O worker só escreve contagens, e confere de novo, na mesma transação, a conexão, a
  regra da empresa, as lojas da unidade e se quem pediu ainda pode ver o resultado.
"""

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects import postgresql

revision = "0063"
down_revision = "0062"
branch_labels = None
depends_on = None

_API, _WORKER = "bling_ai_api", "bling_ai_worker"
_AUDITED = "'learning.requested', 'learning.reviewed', 'learning.published', 'learning.reverted'"
_TABLES = "learning_runs", "learning_pairs", "learning_reviews", "learning_publications", "learning_rules"
_KEPT_DAYS = 90
_A_DAY = 20
_TRIES = 3

_REFUSE = """
    IF NOT public.actor_curates() THEN
        RAISE EXCEPTION 'Pessoa fora do alcance.' USING ERRCODE = 'insufficient_privilege';
    END IF;"""

_INTERNAL = {
    "unit_bling_stores(uuid, text, integer, uuid)": """
CREATE FUNCTION unit_bling_stores(p_company uuid, p_connector text, p_generation integer, p_unit uuid) RETURNS text[]
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT coalesce(array_agg(k.external_id::text ORDER BY k.external_id), '{}') FROM public.bling_store_links k
    JOIN public.bling_connections c ON c.company_id = k.company_id AND c.connector = k.connector
    JOIN public.units u ON u.company_id = k.company_id AND u.id = k.unit_id AND u.deactivated_at IS NULL
    WHERE k.company_id = p_company AND k.connector = p_connector AND k.unit_id = p_unit AND k.ended_at IS NULL
      AND c.generation = p_generation
      AND public.bling_link_holds(p_company, p_connector, k.generation, k.account_id)
$$
""",
    # Uma decisão não muda, nem pelas funções daqui: corrigir é escrever outra. Some só com a análise dela.
    "keep_learning_reviews()": """
CREATE FUNCTION keep_learning_reviews() RETURNS trigger LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
    RAISE EXCEPTION 'Uma decisão não muda.' USING ERRCODE = 'restrict_violation';
END $$
""",
}

_FOR_API = {
    "request_learning_run(uuid, date, date, jsonb, text, boolean)": f"""
CREATE FUNCTION request_learning_run(p_unit uuid, p_start date, p_end date, p_criteria jsonb, p_source text,
    p_simulated boolean, OUT outcome text, OUT run uuid)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    company uuid := public.actor_company();
    connection public.bling_connections;
BEGIN{_REFUSE}
    SELECT * INTO connection FROM public.bling_connections c WHERE c.company_id = company
        AND c.connector = 'bling_mcp' AND c.status = 'active' FOR SHARE;
    IF NOT FOUND THEN outcome := 'no_connection'; RETURN; END IF;
    IF p_unit IS NOT NULL
            AND public.unit_bling_stores(company, connection.connector, connection.generation, p_unit) = '{{}}' THEN
        outcome := 'no_store'; RETURN;
    END IF;
    IF (SELECT count(*) FROM public.learning_runs r WHERE r.company_id = company
            AND r.requested_at > clock_timestamp() - interval '1 day') >= {_A_DAY} THEN
        outcome := 'too_many'; RETURN;
    END IF;
    INSERT INTO public.learning_runs (company_id, connector, generation, unit_id, starts_on, ends_on, criteria, source,
            simulated, requested_by, requested_at)
        VALUES (company, connection.connector, connection.generation, p_unit, p_start, p_end, p_criteria, p_source,
            p_simulated, nullif(current_setting('app.user_id', true), '')::uuid, clock_timestamp())
        ON CONFLICT (company_id) WHERE state::text IN ('waiting', 'running') DO NOTHING RETURNING id INTO run;
    outcome := CASE WHEN run IS NULL THEN 'busy' ELSE 'requested' END;
END $$
""",  # noqa: S608 (só constantes daqui)
    # `p_seen` é o número da decisão que a tela mostrava. Com outra no lugar, nada é gravado.
    "review_learning_pair(uuid, integer, jsonb)": f"""
CREATE FUNCTION review_learning_pair(p_pair uuid, p_seen integer, p_content jsonb) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    company uuid := public.actor_company();
    made uuid;
BEGIN{_REFUSE}
    PERFORM FROM public.learning_pairs p WHERE p.company_id = company AND p.id = p_pair FOR UPDATE;
    IF NOT FOUND OR p_seen <> coalesce((SELECT max(v.number) FROM public.learning_reviews v
            WHERE v.company_id = company AND v.pair_id = p_pair), 0) THEN
        RETURN NULL;
    END IF;
    INSERT INTO public.learning_reviews (company_id, pair_id, number, decision, title, compatibility, evidence, reason,
            min_stock, priority, created_by, created_at)
        SELECT company, p_pair, p_seen + 1, n.decisao, n.titulo, n.compatibilidade, n.evidencia, n.motivo,
            n.estoque_minimo, n.prioridade, nullif(current_setting('app.user_id', true), '')::uuid, clock_timestamp()
        FROM jsonb_to_record(p_content) AS n (decisao text, titulo text, compatibilidade text, evidencia text,
            motivo text, estoque_minimo numeric, prioridade integer)
        RETURNING id INTO made;
    RETURN made;
END $$
""",  # noqa: S608 (só constantes daqui)
    # Tira de vigor o que a publicação criou, e só isso. Nada em vigor também serve, se era o que a tela mostrava.
    "end_learning_publication(uuid)": f"""
CREATE FUNCTION end_learning_publication(p_seen uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    company uuid := public.actor_company();
    moment timestamptz := clock_timestamp();
    current uuid;
    made record;
BEGIN{_REFUSE}
    SELECT p.id INTO current FROM public.learning_publications p WHERE p.company_id = company AND p.ended_at IS NULL
        FOR UPDATE;
    IF current IS DISTINCT FROM p_seen THEN RETURN false; END IF;
    FOR made IN SELECT o.id, o.revision FROM public.learning_rules l
            JOIN public.offer_rules o ON o.company_id = l.company_id AND o.id = l.rule_id
            WHERE l.company_id = company AND l.publication_id = current AND o.archived_at IS NULL ORDER BY o.id
            FOR UPDATE OF o LOOP
        PERFORM public.archive_offer_rule(made.id, made.revision);
    END LOOP;
    -- O instante é o de antes do laço: uma regra arquivada antes dele foi alguém que tirou, e não esta função.
    UPDATE public.learning_publications p SET ended_at = moment,
            ended_by = nullif(current_setting('app.user_id', true), '')::uuid
        WHERE p.company_id = company AND p.id = current;
    RETURN true;
END $$
""",  # noqa: S608 (só constantes daqui)
    "open_learning_publication(uuid)": f"""
CREATE FUNCTION open_learning_publication(p_restored uuid) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    company uuid := public.actor_company();
    made uuid;
BEGIN{_REFUSE}
    INSERT INTO public.learning_publications (company_id, number, restored_from, published_by, published_at)
        SELECT company, coalesce((SELECT max(p.number) FROM public.learning_publications p
                WHERE p.company_id = company), 0) + 1, p_restored,
            nullif(current_setting('app.user_id', true), '')::uuid, clock_timestamp()
        RETURNING id INTO made;
    RETURN made;
END $$
""",  # noqa: S608 (só constantes daqui)
    # Vale a decisão mais nova sobre os dois produtos, em qualquer análise desta conexão e desta unidade: outra análise
    # escreve o mesmo par em outra linha, e uma recusa lá também é uma recusa. Ela precisa aceitar e confirmar, e ser a
    # própria `p_review`. Só em uma restauração pode ser outra, e aí `p_review` precisa ter estado na publicação
    # restaurada. Falso desfaz a publicação inteira. Quem alguém pausou ou arquivou volta pausada.
    "add_learning_rule(uuid, uuid, uuid)": f"""
CREATE FUNCTION add_learning_rule(p_publication uuid, p_review uuid, p_rule uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    company uuid := public.actor_company();
    pair record;
BEGIN{_REFUSE}
    SELECT p.trigger_product AS x, p.offer_product AS y, r.unit_id, r.connector, r.generation INTO pair
        FROM public.learning_reviews v
        JOIN public.learning_pairs p ON p.company_id = v.company_id AND p.id = v.pair_id
        JOIN public.learning_runs r ON r.company_id = p.company_id AND r.id = p.run_id
        WHERE v.company_id = company AND v.id = p_review;
    INSERT INTO public.learning_rules (company_id, publication_id, review_id, rule_id)
        SELECT company, p_publication, v.id, o.rule_id FROM public.learning_reviews v
        JOIN public.learning_pairs p ON p.company_id = v.company_id AND p.id = v.pair_id
        JOIN public.learning_runs r ON r.company_id = p.company_id AND r.id = p.run_id
        JOIN public.offer_rule_versions o ON o.company_id = v.company_id AND o.rule_id = p_rule
            AND o.published_at IS NOT NULL AND o.ended_at IS NULL AND o.trigger_product = p.trigger_product
            AND o.offer_product = p.offer_product AND o.unit_id IS NOT DISTINCT FROM r.unit_id
            AND o.connector = r.connector AND o.generation = r.generation
        WHERE v.company_id = company AND v.id = p_review AND v.decision = 'accepted'
          AND v.compatibility = 'confirmed'
          AND EXISTS (SELECT FROM public.learning_publications u WHERE u.company_id = company AND u.id = p_publication
                          AND u.ended_at IS NULL AND (u.restored_from IS NOT NULL OR NOT EXISTS (
                              SELECT FROM public.learning_reviews n WHERE n.company_id = company
                                  AND n.pair_id = v.pair_id AND n.number > v.number)))
          AND (SELECT n.decision = 'accepted' AND n.compatibility = 'confirmed' AND (n.id = v.id OR EXISTS (
                      SELECT FROM public.learning_publications u
                      JOIN public.learning_rules l ON l.company_id = u.company_id AND l.publication_id = u.restored_from
                      WHERE u.company_id = company AND u.id = p_publication AND l.review_id = v.id))
                  FROM public.learning_reviews n
                  JOIN public.learning_pairs q ON q.company_id = n.company_id AND q.id = n.pair_id
                  JOIN public.learning_runs s ON s.company_id = q.company_id AND s.id = q.run_id
                  WHERE n.company_id = company AND q.trigger_product = pair.x AND q.offer_product = pair.y
                    AND s.unit_id IS NOT DISTINCT FROM pair.unit_id AND s.connector = pair.connector
                    AND s.generation = pair.generation
                  ORDER BY n.created_at DESC, n.id DESC LIMIT 1);
    IF NOT FOUND THEN RETURN false; END IF;
    IF (SELECT o.paused_at IS NOT NULL OR o.archived_at < u.ended_at FROM public.learning_rules l
            JOIN public.learning_publications u ON u.company_id = l.company_id AND u.id = l.publication_id
            JOIN public.offer_rules o ON o.company_id = l.company_id AND o.id = l.rule_id
            JOIN public.offer_rule_versions w ON w.company_id = o.company_id AND w.rule_id = o.id
                AND w.published_at IS NOT NULL
            WHERE l.company_id = company AND l.publication_id <> p_publication AND w.trigger_product = pair.x
              AND w.offer_product = pair.y AND w.unit_id IS NOT DISTINCT FROM pair.unit_id
              AND w.connector = pair.connector AND w.generation = pair.generation
            ORDER BY u.number DESC LIMIT 1) THEN
        PERFORM public.pause_offer_rule(o.id, o.revision, true) FROM public.offer_rules o
            WHERE o.company_id = company AND o.id = p_rule;
    END IF;
    RETURN true;
END $$
""",  # noqa: S608 (só constantes daqui)
}

_FOR_WORKER = {
    # Uma por vez em todo o servidor. A que ficou para trás em um worker que caiu volta, até três vezes.
    "claim_learning_run(integer)": f"""
CREATE FUNCTION claim_learning_run(p_stale integer, OUT run uuid, OUT attempt integer, OUT company uuid,
    OUT generation integer, OUT unit uuid, OUT stores text[], OUT starts_on date, OUT ends_on date, OUT criteria jsonb)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    late timestamptz := clock_timestamp() - make_interval(secs => p_stale);
    chosen public.learning_runs;
BEGIN
    IF NOT pg_try_advisory_xact_lock(7303011) THEN RETURN; END IF;
    UPDATE public.learning_runs r SET state = 'refused', reason = 'leitura_falhou', finished_at = clock_timestamp()
        WHERE r.state = 'running' AND r.claimed_at < late AND r.attempts >= {_TRIES};
    IF EXISTS (SELECT FROM public.learning_runs r WHERE r.state = 'running' AND r.claimed_at >= late) THEN
        RETURN;
    END IF;
    SELECT r.* INTO chosen FROM public.learning_runs r
        JOIN public.companies c ON c.id = r.company_id AND c.deactivated_at IS NULL
        WHERE r.state::text IN ('waiting', 'running') ORDER BY r.id LIMIT 1 FOR UPDATE OF r SKIP LOCKED;
    IF NOT FOUND THEN RETURN; END IF;
    UPDATE public.learning_runs r SET state = 'running', attempts = r.attempts + 1, claimed_at = clock_timestamp()
        WHERE r.id = chosen.id RETURNING r.attempts INTO attempt;
    run := chosen.id;
    company := chosen.company_id;
    generation := chosen.generation;
    unit := chosen.unit_id;
    stores := CASE WHEN unit IS NOT NULL
        THEN public.unit_bling_stores(company, chosen.connector, generation, unit) END;
    starts_on := chosen.starts_on;
    ends_on := chosen.ends_on;
    criteria := chosen.criteria;
END $$
""",  # noqa: S608 (só constantes daqui)
    # O que mudou enquanto as vendas eram lidas vence. Nada do resultado é gravado nesse caso.
    "finish_learning_run(uuid, integer, text, uuid, text[], jsonb, jsonb)": """
CREATE FUNCTION finish_learning_run(p_run uuid, p_attempt integer, p_reason text, p_rules uuid, p_stores text[],
    p_facts jsonb, p_pairs jsonb) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    known public.learning_runs;
    why text := p_reason;
    version integer;
BEGIN
    SELECT * INTO known FROM public.learning_runs r WHERE r.id = p_run AND r.state = 'running'
        AND r.attempts = p_attempt FOR UPDATE;
    IF NOT FOUND THEN RETURN 'perdida'; END IF;
    PERFORM FROM public.bling_connections c WHERE c.company_id = known.company_id AND c.connector = known.connector
        AND c.generation = known.generation AND c.status = 'active' FOR SHARE;
    IF NOT FOUND THEN why := coalesce(why, 'conexao_mudou'); END IF;
    PERFORM FROM public.company_memberships m JOIN public.users u ON u.id = m.user_id
        WHERE m.company_id = known.company_id AND m.user_id = known.requested_by AND m.deactivated_at IS NULL
          AND (m.role = 'owner' OR m.can_curate) AND u.deactivated_at IS NULL FOR SHARE OF m;
    IF NOT FOUND THEN why := coalesce(why, 'acesso_encerrado'); END IF;
    IF why IS NULL AND p_rules IS DISTINCT FROM (SELECT b.id FROM public.business_rules b
            WHERE b.company_id = known.company_id AND b.published_at IS NOT NULL AND b.ended_at IS NULL) THEN
        why := 'regra_mudou';
    END IF;
    IF why IS NULL AND known.unit_id IS NOT NULL AND (p_stores IS NULL OR p_stores = '{}' OR p_stores <>
            public.unit_bling_stores(known.company_id, known.connector, known.generation, known.unit_id)) THEN
        why := 'unidade_mudou';
    END IF;
    SELECT b.number INTO version FROM public.business_rules b WHERE b.id = p_rules;
    UPDATE public.learning_runs r SET state = CASE WHEN why IS NULL THEN 'done' ELSE 'refused' END, reason = why,
            rules_number = CASE WHEN why IS NULL THEN coalesce(version, 0) END,
            facts = CASE WHEN why IS NULL THEN p_facts END, finished_at = clock_timestamp()
        WHERE r.id = known.id;
    IF why IS NULL THEN
        INSERT INTO public.learning_pairs (company_id, run_id, place, trigger_product, trigger_code, trigger_name,
                offer_product, offer_code, offer_name, with_trigger, with_offer, together, later_trigger, later_offer,
                later_together, weeks)
            SELECT known.company_id, known.id, n.place, n.trigger_product, n.trigger_code, n.trigger_name,
                n.offer_product, n.offer_code, n.offer_name, n.with_trigger, n.with_offer, n.together,
                n.later_trigger, n.later_offer, n.later_together, n.weeks
            FROM jsonb_to_recordset(p_pairs) AS n (place integer, trigger_product text, trigger_code text,
                trigger_name text, offer_product text, offer_code text, offer_name text, with_trigger integer,
                with_offer integer, together integer, later_trigger integer, later_offer integer,
                later_together integer, weeks integer);
    END IF;
    RETURN coalesce(why, 'feita');
END $$
""",
    # As contagens sobre as quais ninguém decidiu nada. Uma decisão fica sempre: ela explica uma regra que valeu, ou
    # impede que uma análise mais velha traga de volta o que foi recusado.
    "forget_learning_runs()": f"""
CREATE FUNCTION forget_learning_runs() RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    gone integer;
BEGIN
    DELETE FROM public.learning_runs r WHERE r.finished_at < clock_timestamp() - interval '{_KEPT_DAYS} days'
        AND NOT EXISTS (SELECT FROM public.learning_pairs p JOIN public.learning_reviews v ON v.pair_id = p.id
                            WHERE p.run_id = r.id);
    GET DIAGNOSTICS gone = ROW_COUNT;
    RETURN gone;
END $$
""",  # noqa: S608 (só constantes daqui)
}


def _previous(number: str):
    return context.script.get_revision(number).module


def _known() -> str:
    before = _previous("0052")
    return f"{before._known()}, {before._AUDITED}"


def _id() -> sa.Column:
    return sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False)


def _company() -> sa.Column:
    return sa.Column("company_id", sa.Uuid(), nullable=False)


def _count(name: str) -> sa.Column:
    return sa.Column(name, sa.Integer(), nullable=False)


def _parent(table: str, column: str, parent: str, ondelete: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["company_id", column], [f"{parent}.company_id", f"{parent}.id"], name=f"fk_{table}_{parent}", ondelete=ondelete
    )


def upgrade() -> None:
    links, sales, alerts = _previous("0023"), _previous("0028"), _previous("0052")
    moment, checks = links._moment, alerts._checks
    op.create_table(
        "learning_runs",
        _id(),
        _company(),
        sa.Column("connector", sa.String(20), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("unit_id", sa.Uuid(), nullable=True),
        sa.Column("starts_on", sa.Date(), nullable=False),
        sa.Column("ends_on", sa.Date(), nullable=False),
        sa.Column("criteria", postgresql.JSONB(), nullable=False),
        sa.Column("source", sa.String(80), nullable=False),
        sa.Column("simulated", sa.Boolean(), nullable=False),
        sa.Column("requested_by", sa.Uuid(), nullable=False),
        moment("requested_at", nullable=False),
        sa.Column("state", sa.String(10), server_default=sa.text("'waiting'"), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        moment("claimed_at", nullable=True),
        moment("finished_at", nullable=True),
        sa.Column("reason", sa.String(40), nullable=True),
        sa.Column("rules_number", sa.Integer(), nullable=True),
        sa.Column("facts", postgresql.JSONB(), nullable=True),
        *checks(
            "learning_runs",
            state_known="state::text IN ('waiting', 'running', 'done', 'refused')",
            window_in_order="starts_on < ends_on AND ends_on - starts_on < 400",
            reason_when_refused="(state = 'refused') = (reason IS NOT NULL)",
            facts_when_done="(state = 'done') = (facts IS NOT NULL AND rules_number IS NOT NULL)",
            finished_whole="(state::text IN ('done', 'refused')) = (finished_at IS NOT NULL)",
        ),
        sales._connection_key("learning_runs"),
        links._unit_key("learning_runs"),
        links._member_key("learning_runs", "requested_by", "requested_by"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_learning_runs")),
        sa.UniqueConstraint("company_id", "id", name="uq_learning_runs_company"),
    )
    op.create_index(
        "uq_learning_runs_open",
        "learning_runs",
        ["company_id"],
        unique=True,
        postgresql_where=sa.text("state::text IN ('waiting', 'running')"),
    )
    op.create_table(
        "learning_pairs",
        _id(),
        _company(),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        _count("place"),
        *(
            column
            for side in ("trigger", "offer")
            for column in (
                sa.Column(f"{side}_product", sa.String(64), nullable=False),
                sa.Column(f"{side}_code", sa.String(64), nullable=True),
                sa.Column(f"{side}_name", sa.String(200), nullable=False),
            )
        ),
        *map(_count, ("with_trigger", "with_offer", "together")),
        *map(_count, ("later_trigger", "later_offer", "later_together", "weeks")),
        *checks(
            "learning_pairs",
            different_products="trigger_product <> offer_product",
            counts_fit="together > 0 AND together <= least(with_trigger, with_offer)",
            later_fits="later_together >= 0 AND later_together <= least(later_trigger, later_offer)",
        ),
        _parent("learning_pairs", "run_id", "learning_runs", "CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_learning_pairs")),
        sa.UniqueConstraint("company_id", "id", name="uq_learning_pairs_company"),
        sa.UniqueConstraint("run_id", "trigger_product", "offer_product", name="uq_learning_pairs_once"),
    )
    op.create_table(
        "learning_reviews",
        _id(),
        _company(),
        sa.Column("pair_id", sa.Uuid(), nullable=False),
        _count("number"),
        sa.Column("decision", sa.String(10), nullable=False),
        sa.Column("title", sa.String(80), nullable=True),
        sa.Column("compatibility", sa.String(20), nullable=False),
        sa.Column("evidence", sa.String(500), nullable=True),
        sa.Column("reason", sa.String(500), nullable=True),
        sa.Column("min_stock", sa.Numeric(14, 4), nullable=False),
        _count("priority"),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        moment("created_at", nullable=False),
        *checks(
            "learning_reviews",
            decision_known="decision::text IN ('accepted', 'rejected')",
            compatibility_known="compatibility::text IN ('unknown', 'confirmed', 'incompatible')",
            accepted_with_title="decision = 'rejected' OR btrim(coalesce(title, '')) <> ''",
            accepted_fits="decision = 'rejected' OR compatibility <> 'incompatible'",
            confirmed_with_evidence="compatibility <> 'confirmed' OR btrim(coalesce(evidence, '')) <> ''",
            rejected_with_reason="decision = 'accepted' OR btrim(coalesce(reason, '')) <> ''",
            stock_positive="min_stock > 0",
            priority_bounded="priority BETWEEN 1 AND 100",
        ),
        _parent("learning_reviews", "pair_id", "learning_pairs", "RESTRICT"),  # uma decisão nunca some com a limpeza
        links._member_key("learning_reviews", "created_by", "created_by"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_learning_reviews")),
        sa.UniqueConstraint("company_id", "id", name="uq_learning_reviews_company"),
        sa.UniqueConstraint("pair_id", "number", name="uq_learning_reviews_number"),
    )
    op.create_table(
        "learning_publications",
        _id(),
        _company(),
        _count("number"),
        sa.Column("restored_from", sa.Uuid(), nullable=True),
        sa.Column("published_by", sa.Uuid(), nullable=False),
        moment("published_at", nullable=False),
        sa.Column("ended_by", sa.Uuid(), nullable=True),
        moment("ended_at", nullable=True),
        *checks("learning_publications", ended_whole="(ended_at IS NULL) = (ended_by IS NULL)"),
        _parent("learning_publications", "restored_from", "learning_publications", "RESTRICT"),
        links._member_key("learning_publications", "published_by", "published_by"),
        links._member_key("learning_publications", "ended_by", "ended_by"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_learning_publications")),
        sa.UniqueConstraint("company_id", "id", name="uq_learning_publications_company"),
        sa.UniqueConstraint("company_id", "number", name="uq_learning_publications_number"),
    )
    op.create_index(
        "uq_learning_publications_current",
        "learning_publications",
        ["company_id"],
        unique=True,
        postgresql_where=sa.text("ended_at IS NULL"),
    )
    op.create_table(
        "learning_rules",
        _company(),
        sa.Column("publication_id", sa.Uuid(), nullable=False),
        sa.Column("review_id", sa.Uuid(), nullable=False),
        sa.Column("rule_id", sa.Uuid(), nullable=False),
        _parent("learning_rules", "publication_id", "learning_publications", "RESTRICT"),
        _parent("learning_rules", "review_id", "learning_reviews", "RESTRICT"),
        _parent("learning_rules", "rule_id", "offer_rules", "RESTRICT"),
        sa.PrimaryKeyConstraint("rule_id", name=op.f("pk_learning_rules")),
        sa.UniqueConstraint("publication_id", "review_id", name="uq_learning_rules_once"),
    )
    sales._allow(f"{_known()}, {_AUDITED}")
    functions = _INTERNAL | _FOR_API | _FOR_WORKER
    for statement in functions.values():
        op.execute(statement)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {', '.join(functions)} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {', '.join(_FOR_API)} TO {_API}")
    op.execute(f"GRANT EXECUTE ON FUNCTION {', '.join(_FOR_WORKER)} TO {_WORKER}")
    op.execute(
        "CREATE TRIGGER keep_learning_reviews BEFORE UPDATE ON learning_reviews FOR EACH ROW "
        "EXECUTE FUNCTION keep_learning_reviews()"
    )
    own = "company_id = (SELECT actor_company())"
    for table in _TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY for_curators ON {table} FOR SELECT TO {_API} USING ({own} AND (SELECT actor_curates()))"
        )
        op.execute(f"GRANT SELECT ON {table} TO {_API}")
    # Só para o worker saber quais regras vieram daqui, e ignorá-las com o recurso desligado.
    op.execute(f"CREATE POLICY for_the_service ON learning_rules FOR SELECT TO {_WORKER} USING ({own})")
    op.execute(f"GRANT SELECT ON learning_rules TO {_WORKER}")


def downgrade() -> None:
    # Só serve antes do primeiro uso. Depois, a trilha guarda as ações daqui, e a troca da lista delas, no fim, desfaz a
    # volta inteira. É o que se quer: sem estas tabelas, uma regra aprendida viraria uma comum e valeria sempre.
    for table in reversed(_TABLES):
        op.drop_table(table)
    op.execute(f"DROP FUNCTION {', '.join(_FOR_API | _FOR_WORKER | _INTERNAL)}")
    _previous("0028")._allow(_known())
