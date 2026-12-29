"""O conhecimento técnico publicado, e o que a equipe contribui para ele (Issue 226).

Revisão: 0064
Anterior: 0063

- `knowledge_publications` guarda só o cabeçalho de cada publicação aceita, para sempre: a data da mais nova é o que
  impede uma antiga de voltar. O conteúdo (`knowledge_entries`, `knowledge_codes`, `knowledge_candidates`) é só o da
  publicação em vigor. Trocar, revogar ou deixar vencer apaga o anterior na mesma transação.
- O conhecimento verificado é o mesmo para todas as empresas e só o worker o escreve. Os candidatos, que ninguém
  verificou, ficam em outra tabela, e só quem cuida da curadoria os lê.
- As contribuições são de uma empresa. Quem escreve vê as próprias; quem cuida da curadoria vê todas. Corrigir é
  escrever outra versão, e decidir é escrever uma decisão: nenhuma das duas muda depois. Aceitar uma contribuição não a
  torna conhecimento: ela só pode ser exportada para a base, onde um especialista a confere.
"""

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects import postgresql

revision = "0064"
down_revision = "0063"
branch_labels = None
depends_on = None

_API, _WORKER = "bling_ai_api", "bling_ai_worker"
_AUDITED = (
    "'contribution.submitted', 'contribution.corrected', 'contribution.withdrawn', 'contribution.reviewed', "
    "'contribution.exported'"
)
_CONTENT = "knowledge_entries", "knowledge_codes", "knowledge_candidates"
_OURS = "knowledge_contributions", "knowledge_contribution_versions", "knowledge_contribution_reviews"
_LOCK = 7303012
_A_DAY = 50  # contribuições de uma pessoa
_ACTOR = "nullif(current_setting('app.user_id', true), '')::uuid"

_INTERNAL = {
    "keep_contribution_history()": """
CREATE FUNCTION keep_contribution_history() RETURNS trigger LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
    RAISE EXCEPTION 'O histórico de uma contribuição não muda.' USING ERRCODE = 'restrict_violation';
END $$
""",
}

_FOR_WORKER = {
    # Termina a que estava em vigor e apaga o conteúdo dela. Quem consulta vê a anterior inteira até a confirmação.
    "end_knowledge_publication(text, text)": """
CREATE FUNCTION end_knowledge_publication(p_channel text, p_reason text) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    current uuid;
BEGIN
    UPDATE public.knowledge_publications p SET ended_at = clock_timestamp(), end_reason = p_reason
        WHERE p.channel = p_channel AND p.ended_at IS NULL RETURNING p.id INTO current;
    IF NOT FOUND THEN RETURN false; END IF;
    DELETE FROM public.knowledge_codes c WHERE c.publication_id = current;
    DELETE FROM public.knowledge_entries e WHERE e.publication_id = current;
    DELETE FROM public.knowledge_candidates c WHERE c.publication_id = current;
    RETURN true;
END $$
""",
    # Nulo: já é a que está em vigor, ou há uma mais nova. A conferência é aqui, com a vez na mão, e não só em quem lê o
    # arquivo: dois workers podem ter lido publicações diferentes.
    "open_knowledge_publication(text, jsonb)": f"""
CREATE FUNCTION open_knowledge_publication(p_channel text, p_header jsonb) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    made uuid;
    known record;
BEGIN
    PERFORM pg_advisory_xact_lock({_LOCK});
    SELECT * INTO known FROM jsonb_to_record(p_header) AS n (snapshot_id uuid, schema_version text,
        published_at timestamptz, expires_at timestamptz, key_id text, sha256 text, synthetic boolean, counts jsonb);
    IF known.published_at < (SELECT max(p.published_at) FROM public.knowledge_publications p
            WHERE p.channel = p_channel) OR EXISTS (SELECT FROM public.knowledge_publications p
            WHERE p.channel = p_channel AND p.ended_at IS NULL AND p.snapshot_id = known.snapshot_id) THEN
        RETURN NULL;
    END IF;
    PERFORM public.end_knowledge_publication(p_channel, 'replaced');
    INSERT INTO public.knowledge_publications (channel, snapshot_id, schema_version, published_at, expires_at, key_id,
            sha256, synthetic, counts, received_at)
        VALUES (p_channel, known.snapshot_id, known.schema_version, known.published_at, known.expires_at, known.key_id,
            known.sha256, known.synthetic, known.counts, clock_timestamp())
        RETURNING id INTO made;
    RETURN made;
END $$
""",  # noqa: S608 (só constantes daqui)
}

_FOR_API = {
    "submit_contribution(text, text, jsonb, text)": f"""
CREATE FUNCTION submit_contribution(p_kind text, p_category text, p_content jsonb, p_evidence text,
    OUT outcome text, OUT made uuid)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    company uuid := public.actor_company();
    person uuid := {_ACTOR};
BEGIN
    PERFORM pg_advisory_xact_lock(hashtextextended('contributions:' || company || ':' || person, 0));
    IF (SELECT count(*) FROM public.knowledge_contributions c WHERE c.company_id = company AND c.author_id = person
            AND c.created_at > clock_timestamp() - interval '1 day') >= {_A_DAY} THEN
        outcome := 'too_many'; RETURN;
    END IF;
    INSERT INTO public.knowledge_contributions (company_id, author_id, kind, category, created_at, updated_at)
        VALUES (company, person, p_kind, p_category, clock_timestamp(), clock_timestamp()) RETURNING id INTO made;
    INSERT INTO public.knowledge_contribution_versions (company_id, contribution_id, number, content, evidence,
            created_by, created_at)
        VALUES (company, made, 1, p_content, p_evidence, person, clock_timestamp());
    outcome := 'submitted';
END $$
""",  # noqa: S608 (só constantes daqui)
    # `p_seen` é a versão que a tela mostrava. Só quem escreveu corrige, e só antes de uma decisão final.
    "correct_contribution(uuid, integer, text, jsonb, text)": f"""
CREATE FUNCTION correct_contribution(p_contribution uuid, p_seen integer, p_category text, p_content jsonb,
    p_evidence text) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    company uuid := public.actor_company();
    person uuid := {_ACTOR};
BEGIN
    UPDATE public.knowledge_contributions c SET version = p_seen + 1, state = 'waiting', category = p_category,
            updated_at = clock_timestamp()
        WHERE c.company_id = company AND c.id = p_contribution AND c.author_id = person AND c.version = p_seen
          AND c.state::text IN ('waiting', 'returned');
    IF NOT FOUND THEN RETURN false; END IF;
    INSERT INTO public.knowledge_contribution_versions (company_id, contribution_id, number, content, evidence,
            created_by, created_at)
        VALUES (company, p_contribution, p_seen + 1, p_content, p_evidence, person, clock_timestamp());
    RETURN true;
END $$
""",  # noqa: S608 (só constantes daqui)
    "withdraw_contribution(uuid, integer)": f"""
CREATE FUNCTION withdraw_contribution(p_contribution uuid, p_seen integer) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
    UPDATE public.knowledge_contributions c SET state = 'withdrawn', updated_at = clock_timestamp()
        WHERE c.company_id = public.actor_company() AND c.id = p_contribution AND c.author_id = {_ACTOR}
          AND c.version = p_seen AND c.state::text IN ('waiting', 'returned');
    RETURN FOUND;
END $$
""",  # noqa: S608 (só constantes daqui)
    # Uma já exportada não muda: a base pode tê-la recebido.
    "review_contribution(uuid, integer, text, text)": f"""
CREATE FUNCTION review_contribution(p_contribution uuid, p_seen integer, p_decision text, p_reason text)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    company uuid := public.actor_company();
BEGIN
    IF NOT public.actor_curates() THEN
        RAISE EXCEPTION 'Pessoa fora do alcance.' USING ERRCODE = 'insufficient_privilege';
    END IF;
    UPDATE public.knowledge_contributions c SET state = p_decision, updated_at = clock_timestamp()
        WHERE c.company_id = company AND c.id = p_contribution AND c.version = p_seen AND c.exported_at IS NULL
          AND c.state::text IN ('waiting', 'accepted') AND c.state::text <> p_decision;
    IF NOT FOUND THEN RETURN false; END IF;
    INSERT INTO public.knowledge_contribution_reviews (company_id, contribution_id, version, decision, reason,
            created_by, created_at)
        VALUES (company, p_contribution, p_seen, p_decision, p_reason, {_ACTOR}, clock_timestamp());
    RETURN true;
END $$
""",  # noqa: S608 (só constantes daqui)
    # As aceitas, até um limite. Exportar de novo repete as que já foram: a base reconhece cada uma pelo identificador.
    "export_contributions(integer, boolean)": """
CREATE FUNCTION export_contributions(p_most integer, p_again boolean) RETURNS SETOF uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
    IF NOT public.actor_curates() THEN
        RAISE EXCEPTION 'Pessoa fora do alcance.' USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN QUERY UPDATE public.knowledge_contributions c SET exported_at = coalesce(c.exported_at, clock_timestamp())
        WHERE c.id IN (SELECT o.id FROM public.knowledge_contributions o
            WHERE o.company_id = public.actor_company() AND o.state = 'accepted'
              AND (p_again OR o.exported_at IS NULL)
            ORDER BY o.exported_at NULLS FIRST, o.id LIMIT p_most FOR UPDATE)
        RETURNING c.id;
END $$
""",
}


def _previous(number: str):
    return context.script.get_revision(number).module


def _known() -> str:
    before = _previous("0063")
    return f"{before._known()}, {before._AUDITED}"


def _publication(table: str) -> tuple:
    return (
        sa.Column("publication_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["publication_id"],
            ["knowledge_publications.id"],
            name=op.f(f"fk_{table}_knowledge_publications"),
            ondelete="CASCADE",
        ),
        sa.Column("record_id", sa.Uuid(), nullable=False),
    )


def _words() -> tuple[sa.Column, sa.Column]:
    """As palavras já sem acento, e o índice delas. O radical em português junta “bomba” e “bombas”."""
    found = sa.Computed("to_tsvector('portuguese'::regconfig, words)", persisted=True)
    return (
        sa.Column("words", sa.Text(), nullable=False),
        sa.Column("search", postgresql.TSVECTOR(), found, nullable=False),
    )


def upgrade() -> None:
    links, learned = _previous("0023"), _previous("0063")
    moment, checks = links._moment, _previous("0052")._checks
    op.create_table(
        "knowledge_publications",
        learned._id(),
        sa.Column("channel", sa.String(20), nullable=False),
        sa.Column("snapshot_id", sa.Uuid(), nullable=False),
        sa.Column("schema_version", sa.String(40), nullable=False),
        moment("published_at", nullable=False),
        moment("expires_at", nullable=False),
        sa.Column("key_id", sa.String(16), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("synthetic", sa.Boolean(), nullable=False),
        sa.Column("counts", postgresql.JSONB(), nullable=False),
        moment("received_at", nullable=False),
        moment("ended_at", nullable=True),
        sa.Column("end_reason", sa.String(20), nullable=True),
        *checks(
            "knowledge_publications",
            channel_known="channel::text IN ('verified', 'exploratory')",
            window_in_order="published_at < expires_at",
            ended_whole="(ended_at IS NULL) = (end_reason IS NULL)",
            reason_known="end_reason::text IN ('replaced', 'expired', 'untrusted_key', 'withdrawn')",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_knowledge_publications")),
    )
    op.create_index(
        "uq_knowledge_publications_current",
        "knowledge_publications",
        ["channel"],
        unique=True,
        postgresql_where=sa.text("ended_at IS NULL"),
    )
    op.create_index("ix_knowledge_publications_newest", "knowledge_publications", ["channel", "published_at"])
    op.create_table(
        "knowledge_entries",
        *_publication("knowledge_entries"),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("brand", sa.String(80), nullable=False),
        sa.Column("category", sa.String(60), nullable=False),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("refs", postgresql.ARRAY(sa.Uuid()), nullable=False),
        sa.Column("body", postgresql.JSONB(), nullable=False),
        *_words(),
        *checks(
            "knowledge_entries",
            kind_known="kind::text IN ('model', 'variant', 'part', 'compatibility', 'equivalence', 'error_code')",
        ),
        sa.PrimaryKeyConstraint("publication_id", "record_id", name=op.f("pk_knowledge_entries")),
    )
    op.create_index("ix_knowledge_entries_search", "knowledge_entries", ["search"], postgresql_using="gin")
    op.create_index("ix_knowledge_entries_refs", "knowledge_entries", ["refs"], postgresql_using="gin")
    op.create_table(
        "knowledge_codes",
        *_publication("knowledge_codes"),
        sa.Column("code", sa.String(120), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("issuer", sa.String(80), nullable=False),
        sa.PrimaryKeyConstraint(
            "publication_id", "code", "kind", "record_id", "issuer", name=op.f("pk_knowledge_codes")
        ),
    )
    # Só para sugerir códigos parecidos: sem os zeros da frente, ou pelo começo.
    op.execute(
        "CREATE INDEX ix_knowledge_codes_near ON knowledge_codes (publication_id, ltrim(code, '0') text_pattern_ops)"
    )
    op.create_table(
        "knowledge_candidates",
        *_publication("knowledge_candidates"),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("confidence", sa.String(20), nullable=False),
        sa.Column("label", sa.String(300), nullable=False),
        sa.Column("brand", sa.String(80), nullable=True),
        sa.Column("category", sa.String(60), nullable=True),
        sa.Column("voltage", sa.String(20), nullable=True),
        sa.Column("markets", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("divergences", postgresql.JSONB(), nullable=False),
        sa.Column("sources", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("codes", postgresql.ARRAY(sa.Text()), nullable=False),
        *_words(),
        *checks(
            "knowledge_candidates",
            confidence_known="confidence::text IN ('candidate', 'incomplete', 'conflicting')",
        ),
        sa.PrimaryKeyConstraint("publication_id", "record_id", name=op.f("pk_knowledge_candidates")),
    )
    op.create_index("ix_knowledge_candidates_search", "knowledge_candidates", ["search"], postgresql_using="gin")
    op.create_index("ix_knowledge_candidates_codes", "knowledge_candidates", ["codes"], postgresql_using="gin")

    op.create_table(
        "knowledge_contributions",
        learned._id(),
        learned._company(),
        sa.Column("author_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("category", sa.String(60), nullable=False),
        sa.Column("state", sa.String(20), server_default=sa.text("'waiting'"), nullable=False),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        moment("created_at", nullable=False),
        moment("updated_at", nullable=False),
        moment("exported_at", nullable=True),
        *checks(
            "knowledge_contributions",
            kind_known="kind::text IN ('model', 'part', 'compatibility', 'equivalence', 'error_code', 'correction', "
            "'field_report')",
            state_known="state::text IN ('waiting', 'returned', 'accepted', 'rejected', 'withdrawn')",
            exported_when_accepted="exported_at IS NULL OR state = 'accepted'",
        ),
        links._member_key("knowledge_contributions", "author_id", "author_id"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_knowledge_contributions")),
        sa.UniqueConstraint("company_id", "id", name="uq_knowledge_contributions_company"),
    )
    op.create_index("ix_knowledge_contributions_queue", "knowledge_contributions", ["company_id", "state", "id"])
    op.create_index(
        "ix_knowledge_contributions_author", "knowledge_contributions", ["company_id", "author_id", "created_at"]
    )
    op.create_table(
        "knowledge_contribution_versions",
        learned._company(),
        sa.Column("contribution_id", sa.Uuid(), nullable=False),
        learned._count("number"),
        sa.Column("content", postgresql.JSONB(), nullable=False),
        sa.Column("evidence", sa.String(600), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        moment("created_at", nullable=False),
        *checks(
            "knowledge_contribution_versions",
            content_is_an_object="jsonb_typeof(content) = 'object' AND pg_column_size(content) < 20000",
            with_evidence="btrim(evidence) <> ''",
        ),
        learned._parent("knowledge_contribution_versions", "contribution_id", "knowledge_contributions", "RESTRICT"),
        links._member_key("knowledge_contribution_versions", "created_by", "created_by"),
        sa.PrimaryKeyConstraint("contribution_id", "number", name=op.f("pk_knowledge_contribution_versions")),
    )
    op.create_table(
        "knowledge_contribution_reviews",
        learned._id(),
        learned._company(),
        sa.Column("contribution_id", sa.Uuid(), nullable=False),
        learned._count("version"),
        sa.Column("decision", sa.String(20), nullable=False),
        sa.Column("reason", sa.String(500), nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        moment("created_at", nullable=False),
        *checks(
            "knowledge_contribution_reviews",
            decision_known="decision::text IN ('returned', 'accepted', 'rejected')",
            refused_with_reason="decision = 'accepted' OR btrim(coalesce(reason, '')) <> ''",
        ),
        learned._parent("knowledge_contribution_reviews", "contribution_id", "knowledge_contributions", "RESTRICT"),
        links._member_key("knowledge_contribution_reviews", "created_by", "created_by"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_knowledge_contribution_reviews")),
    )
    op.create_index(
        "ix_knowledge_contribution_reviews_of", "knowledge_contribution_reviews", ["contribution_id", "created_at"]
    )

    _previous("0028")._allow(f"{_known()}, {_AUDITED}")
    functions = _INTERNAL | _FOR_WORKER | _FOR_API
    for statement in functions.values():
        op.execute(statement)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {', '.join(functions)} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {', '.join(_FOR_API)} TO {_API}")
    op.execute(f"GRANT EXECUTE ON FUNCTION {', '.join(_FOR_WORKER)} TO {_WORKER}")
    for table in _OURS[1:]:
        op.execute(
            f"CREATE TRIGGER {table}_keep BEFORE UPDATE OR DELETE ON {table} FOR EACH ROW "
            "EXECUTE FUNCTION keep_contribution_history()"
        )

    member = "(SELECT actor_company()) IS NOT NULL"
    curator = "(SELECT actor_curates())"
    readers = {
        "knowledge_publications": f"{member} AND (channel = 'verified' OR {curator})",
        "knowledge_entries": member,
        "knowledge_codes": member,
        "knowledge_candidates": curator,
    }
    for table, rule in readers.items():
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY for_readers ON {table} FOR SELECT TO {_API} USING ({rule})")
        op.execute(f"GRANT SELECT ON {table} TO {_API}")
    # O worker escreve o conteúdo em partes, na transação que abriu a publicação. Mudar e apagar, só pelas funções.
    op.execute(f"CREATE POLICY for_the_service ON knowledge_publications FOR SELECT TO {_WORKER} USING (true)")
    op.execute(f"GRANT SELECT ON knowledge_publications TO {_WORKER}")
    for table in _CONTENT:
        op.execute(
            f"CREATE POLICY for_the_service ON {table} FOR INSERT TO {_WORKER} WITH CHECK (EXISTS (SELECT FROM "
            "knowledge_publications p WHERE p.id = publication_id AND p.ended_at IS NULL))"
        )
        op.execute(f"GRANT INSERT ON {table} TO {_WORKER}")
    own = "company_id = (SELECT actor_company())"
    author = f"{own} AND (author_id = (SELECT {_ACTOR}) OR {curator})"
    history = (
        f"{own} AND ({curator} OR EXISTS (SELECT FROM knowledge_contributions c WHERE c.id = contribution_id "
        f"AND c.author_id = (SELECT {_ACTOR})))"
    )
    for table in _OURS:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        rule = author if table == _OURS[0] else history
        op.execute(f"CREATE POLICY for_author_and_curators ON {table} FOR SELECT TO {_API} USING ({rule})")
        op.execute(f"GRANT SELECT ON {table} TO {_API}")


def downgrade() -> None:
    # As contribuições se perdem, e a trilha já usada impede a volta: é para antes do primeiro uso.
    for table in (*reversed(_OURS), *reversed(_CONTENT), "knowledge_publications"):
        op.drop_table(table)
    op.execute(f"DROP FUNCTION {', '.join(_FOR_API | _FOR_WORKER | _INTERNAL)}")
    _previous("0028")._allow(_known())
