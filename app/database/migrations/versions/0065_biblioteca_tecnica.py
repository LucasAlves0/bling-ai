"""A biblioteca da loja: manuais, procedimentos e outros documentos, procurados por trecho (Issue 236).

Revisão: 0065
Anterior: 0064

- `library_documents` diz qual versão vale, e `library_versions` guarda o cabeçalho de todas. O texto
  (`library_passages`) é só o da versão que vale: trocar ou retirar apaga os trechos e os vetores na mesma transação.
- Um texto simples entra na hora. Um PDF espera em `library_files`, em quarentena, até o worker procurar ameaças e
  abri-lo em um processo isolado, como um anexo (0046). Ele é apagado no fim, aceito ou não: ficam só os trechos.
- Tudo é de uma empresa. Quem não cuida da curadoria só lê o que está valendo, é para a equipe e é de uma unidade que a
  pessoa alcança. O worker lê os trechos só pelas funções, para calcular os vetores neste computador.
- `rights` diz com que direito a loja usa o documento. Com `unknown`, ele não responde a ninguém no chat.
"""

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects import postgresql

revision = "0065"
down_revision = "0064"
branch_labels = None
depends_on = None

_API, _WORKER = "bling_ai_api", "bling_ai_worker"
_AUDITED = "'library.added', 'library.replaced', 'library.withdrawn'"
_TABLES = "library_documents", "library_versions", "library_files", "library_passages"
_MOST = 500  # documentos de uma empresa
_WAITING = 10  # arquivos em análise ao mesmo tempo
_TRIES = 3
_ACTOR = "nullif(current_setting('app.user_id', true), '')::uuid"

_REFUSE = """
    IF NOT public.actor_curates() THEN
        RAISE EXCEPTION 'Pessoa fora do alcance.' USING ERRCODE = 'insufficient_privilege';
    END IF;"""

_INTERNAL = {
    # Passa a valer: os trechos da anterior, com os vetores deles, saem na mesma transação em que os novos entram.
    "put_library_passages(uuid, uuid, integer, jsonb)": """
CREATE FUNCTION put_library_passages(p_company uuid, p_document uuid, p_number integer, p_passages jsonb) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
    DELETE FROM public.library_passages p WHERE p.company_id = p_company AND p.document_id = p_document;
    INSERT INTO public.library_passages (company_id, document_id, number, place, page, section, body, codes, words)
        SELECT p_company, p_document, p_number, n.place, n.page, n.section, n.body, n.codes, n.words
        FROM jsonb_to_recordset(p_passages) AS n (place integer, page integer, section text, body text, codes text[],
            words text);
    UPDATE public.library_versions v SET state = 'ready', refusal = NULL
        WHERE v.company_id = p_company AND v.document_id = p_document AND v.number = p_number;
    UPDATE public.library_documents d SET current = p_number, updated_at = clock_timestamp()
        WHERE d.company_id = p_company AND d.id = p_document;
END $$
""",
}

_FOR_API = {
    # Sem `p_document`, é um documento novo. `p_seen` é a última versão que a tela mostrava. Vem `p_passages` ou
    # `p_content`, e nunca os dois: o que ainda não foi analisado não tem trechos.
    "add_library_version(uuid, integer, jsonb, jsonb, bytea)": f"""
CREATE FUNCTION add_library_version(p_document uuid, p_seen integer, p_header jsonb, p_passages jsonb,
    p_content bytea, OUT outcome text, OUT made uuid, OUT number integer)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    company uuid := public.actor_company();
    person uuid := {_ACTOR};
BEGIN{_REFUSE}
    PERFORM pg_advisory_xact_lock(hashtextextended('library:' || company, 0));
    IF p_document IS NULL THEN
        IF (SELECT count(*) FROM public.library_documents d WHERE d.company_id = company
                AND d.withdrawn_at IS NULL) >= {_MOST} THEN
            outcome := 'too_many'; RETURN;
        END IF;
        INSERT INTO public.library_documents (company_id, latest, created_by, created_at, updated_at)
            VALUES (company, 1, person, clock_timestamp(), clock_timestamp()) RETURNING id INTO made;
        number := 1;
    ELSE
        UPDATE public.library_documents d SET latest = p_seen + 1, withdrawn_at = NULL, updated_at = clock_timestamp()
            WHERE d.company_id = company AND d.id = p_document AND d.latest = p_seen
            RETURNING d.id, d.latest INTO made, number;
        IF NOT FOUND THEN outcome := 'changed'; RETURN; END IF;
        -- Uma versão ainda em análise deixa de fazer sentido quando outra chega.
        DELETE FROM public.library_files f WHERE f.company_id = company AND f.document_id = made;
        UPDATE public.library_versions v SET state = 'refused', refusal = 'trocada'
            WHERE v.company_id = company AND v.document_id = made AND v.state = 'waiting';
    END IF;
    IF p_content IS NOT NULL AND (SELECT count(*) FROM public.library_files f WHERE f.company_id = company)
            >= {_WAITING} THEN
        RAISE EXCEPTION 'Há arquivos demais em análise.' USING ERRCODE = 'program_limit_exceeded';
    END IF;
    INSERT INTO public.library_versions (company_id, document_id, number, state, kind, title, category, brand, models,
            unit_id, audience, edition, origin, rights, valid_until, media, file_name, sha256, created_by, created_at)
        SELECT company, made, add_library_version.number, 'waiting', n.kind, n.title, n.category, n.brand,
            coalesce(n.models, '{{}}'), n.unit_id, n.audience, n.edition, n.origin, n.rights, n.valid_until, n.media,
            n.file_name, n.sha256, person, clock_timestamp()
        FROM jsonb_to_record(p_header) AS n (kind text, title text, category text, brand text, models text[],
            unit_id uuid, audience text, edition text, origin text, rights text, valid_until date, media text,
            file_name text, sha256 text);
    IF p_content IS NULL THEN
        PERFORM public.put_library_passages(company, made, number, p_passages);
        outcome := 'ready';
    ELSE
        INSERT INTO public.library_files (company_id, document_id, number, content, next_at)
            VALUES (company, made, number, p_content, clock_timestamp());
        outcome := 'waiting';
    END IF;
END $$
""",  # noqa: S608 (só constantes daqui)
    "withdraw_library_document(uuid, integer)": f"""
CREATE FUNCTION withdraw_library_document(p_document uuid, p_seen integer) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    company uuid := public.actor_company();
BEGIN{_REFUSE}
    UPDATE public.library_documents d SET current = NULL, withdrawn_at = clock_timestamp(),
            updated_at = clock_timestamp()
        WHERE d.company_id = company AND d.id = p_document AND d.latest = p_seen AND d.withdrawn_at IS NULL;
    IF NOT FOUND THEN RETURN false; END IF;
    DELETE FROM public.library_passages p WHERE p.company_id = company AND p.document_id = p_document;
    DELETE FROM public.library_files f WHERE f.company_id = company AND f.document_id = p_document;
    UPDATE public.library_versions v SET state = 'refused', refusal = 'retirada'
        WHERE v.company_id = company AND v.document_id = p_document AND v.state = 'waiting';
    RETURN true;
END $$
""",  # noqa: S608 (só constantes daqui)
}

_FOR_WORKER = {
    # Pega por um prazo, com um código novo. A terceira vez sem resposta recusa: o arquivo derruba quem o abre.
    "claim_library_file(integer)": f"""
CREATE FUNCTION claim_library_file(p_seconds integer) RETURNS TABLE (company uuid, document uuid, number integer,
    lease uuid, content bytea, title text, about jsonb)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    dead record;
BEGIN
    FOR dead IN DELETE FROM public.library_files f WHERE f.attempts >= {_TRIES} AND f.next_at <= clock_timestamp()
            RETURNING f.company_id, f.document_id, f.number LOOP
        UPDATE public.library_versions v SET state = 'refused', refusal = 'invalido'
            WHERE v.company_id = dead.company_id AND v.document_id = dead.document_id AND v.number = dead.number;
    END LOOP;
    RETURN QUERY
    WITH taken AS (
        UPDATE public.library_files f SET attempts = f.attempts + 1, lease = uuidv7(),
                next_at = clock_timestamp() + make_interval(secs => p_seconds)
            WHERE (f.document_id, f.number) = (SELECT o.document_id, o.number FROM public.library_files o
                WHERE o.next_at <= clock_timestamp() ORDER BY o.next_at LIMIT 1 FOR UPDATE SKIP LOCKED)
            RETURNING f.*)
    SELECT t.company_id, t.document_id, t.number, t.lease, t.content, v.title::text,
           jsonb_build_object('kind', v.kind, 'category', v.category, 'brand', v.brand, 'models', v.models)
        FROM taken t JOIN public.library_versions v ON v.company_id = t.company_id AND v.document_id = t.document_id
            AND v.number = t.number;
END $$
""",  # noqa: S608 (só constantes daqui)
    # Sem quem procure ameaças não há resposta: a tentativa não conta, e o arquivo espera.
    "release_library_file(uuid, uuid, integer)": """
CREATE FUNCTION release_library_file(p_document uuid, p_lease uuid, p_seconds integer) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
    UPDATE public.library_files f SET attempts = f.attempts - 1, lease = NULL,
            next_at = clock_timestamp() + make_interval(secs => p_seconds)
        WHERE f.document_id = p_document AND f.lease = p_lease;
    RETURN FOUND;
END $$
""",
    # Com `p_refusal`, nada passa a valer, e a versão anterior continua. O arquivo some nos dois casos.
    "finish_library_file(uuid, uuid, text, integer, jsonb)": """
CREATE FUNCTION finish_library_file(p_document uuid, p_lease uuid, p_refusal text, p_pages integer, p_passages jsonb)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    done record;
BEGIN
    -- Primeiro o documento, como em quem o troca ou retira: na ordem contrária, os dois esperariam um pelo outro.
    PERFORM FROM public.library_documents d WHERE d.id = p_document FOR UPDATE;
    DELETE FROM public.library_files f WHERE f.document_id = p_document AND f.lease = p_lease
        RETURNING f.company_id, f.number INTO done;
    IF NOT FOUND THEN RETURN false; END IF;
    UPDATE public.library_versions v SET pages = p_pages, refusal = p_refusal,
            state = CASE WHEN p_refusal IS NULL THEN v.state ELSE 'refused' END
        WHERE v.company_id = done.company_id AND v.document_id = p_document AND v.number = done.number;
    IF p_refusal IS NULL THEN
        PERFORM public.put_library_passages(done.company_id, p_document, done.number, p_passages);
    END IF;
    RETURN true;
END $$
""",
    "passages_without_meaning(text, integer)": """
CREATE FUNCTION passages_without_meaning(p_model text, p_most integer) RETURNS TABLE (passage uuid, words text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT p.id, concat_ws(E'\\n', v.title, p.section, p.body) FROM public.library_passages p
        JOIN public.library_versions v ON v.company_id = p.company_id AND v.document_id = p.document_id
            AND v.number = p.number
        WHERE p.vector_model IS DISTINCT FROM p_model ORDER BY p.id LIMIT p_most
$$
""",
    # Um trecho apagado enquanto o vetor era calculado não volta: a identidade dele não existe mais.
    "save_passage_meaning(uuid, text, bytea)": """
CREATE FUNCTION save_passage_meaning(p_passage uuid, p_model text, p_vector bytea) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
    UPDATE public.library_passages p SET vector = p_vector, vector_model = p_model WHERE p.id = p_passage;
    RETURN FOUND;
END $$
""",
}


def _previous(number: str):
    return context.script.get_revision(number).module


def _known() -> str:
    before = _previous("0064")
    return f"{before._known()}, {before._AUDITED}"


def _version_key(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["company_id", "document_id", "number"],
        ["library_versions.company_id", "library_versions.document_id", "library_versions.number"],
        name=f"fk_{table}_library_versions",
        ondelete="CASCADE",
    )


def upgrade() -> None:
    links, learned, knowledge = _previous("0023"), _previous("0063"), _previous("0064")
    moment, checks = links._moment, _previous("0052")._checks
    op.create_table(
        "library_documents",
        learned._id(),
        learned._company(),
        sa.Column("current", sa.Integer(), nullable=True),
        learned._count("latest"),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        moment("created_at", nullable=False),
        moment("updated_at", nullable=False),
        moment("withdrawn_at", nullable=True),
        *checks(
            "library_documents",
            current_exists="current BETWEEN 1 AND latest",
            withdrawn_is_empty="withdrawn_at IS NULL OR current IS NULL",
        ),
        links._member_key("library_documents", "created_by", "created_by"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_library_documents")),
        sa.UniqueConstraint("company_id", "id", name="uq_library_documents_company"),
    )
    op.create_table(
        "library_versions",
        learned._company(),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        learned._count("number"),
        sa.Column("state", sa.String(10), nullable=False),
        sa.Column("refusal", sa.String(20), nullable=True),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("title", sa.String(160), nullable=False),
        sa.Column("category", sa.String(60), nullable=True),
        sa.Column("brand", sa.String(80), nullable=True),
        sa.Column("models", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("unit_id", sa.Uuid(), nullable=True),
        sa.Column("audience", sa.String(10), nullable=False),
        sa.Column("edition", sa.String(60), nullable=True),
        sa.Column("origin", sa.String(300), nullable=False),
        sa.Column("rights", sa.String(20), nullable=False),
        sa.Column("valid_until", sa.Date(), nullable=True),
        sa.Column("media", sa.String(10), nullable=False),
        sa.Column("file_name", sa.String(120), nullable=True),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("pages", sa.Integer(), nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        moment("created_at", nullable=False),
        *checks(
            "library_versions",
            state_known="state::text IN ('waiting', 'ready', 'refused')",
            refused_with_reason="(state = 'refused') = (refusal IS NOT NULL)",
            kind_known="kind::text IN ('manual', 'procedure', 'reference')",
            audience_known="audience::text IN ('team', 'curators')",
            rights_known="rights::text IN ('own', 'authorized', 'public', 'unknown')",
            media_known="media::text IN ('text', 'pdf')",
            with_title="btrim(title) <> '' AND btrim(origin) <> ''",
        ),
        learned._parent("library_versions", "document_id", "library_documents", "RESTRICT"),
        links._unit_key("library_versions"),
        links._member_key("library_versions", "created_by", "created_by"),
        sa.PrimaryKeyConstraint("company_id", "document_id", "number", name=op.f("pk_library_versions")),
    )
    op.create_table(
        "library_files",
        learned._company(),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        learned._count("number"),
        sa.Column("content", postgresql.BYTEA(), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("lease", sa.Uuid(), nullable=True),
        moment("next_at", nullable=False),
        _version_key("library_files"),
        sa.PrimaryKeyConstraint("document_id", name=op.f("pk_library_files")),
    )
    op.create_index("ix_library_files_next", "library_files", ["next_at"])
    op.create_table(
        "library_passages",
        learned._id(),
        learned._company(),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        learned._count("number"),
        learned._count("place"),
        sa.Column("page", sa.Integer(), nullable=True),
        sa.Column("section", sa.String(120), nullable=True),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("codes", postgresql.ARRAY(sa.Text()), nullable=False),
        *knowledge._words(),
        sa.Column("vector", postgresql.BYTEA(), nullable=True),
        sa.Column("vector_model", sa.String(80), nullable=True),
        *checks("library_passages", vector_whole="(vector IS NULL) = (vector_model IS NULL)"),
        _version_key("library_passages"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_library_passages")),
        sa.UniqueConstraint("document_id", "place", name="uq_library_passages_place"),
    )
    op.create_index("ix_library_passages_company", "library_passages", ["company_id", "document_id"])
    op.create_index("ix_library_passages_search", "library_passages", ["search"], postgresql_using="gin")
    op.create_index("ix_library_passages_codes", "library_passages", ["codes"], postgresql_using="gin")

    _previous("0028")._allow(f"{_known()}, {_AUDITED}")
    functions = _INTERNAL | _FOR_API | _FOR_WORKER
    for statement in functions.values():
        op.execute(statement)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {', '.join(functions)} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {', '.join(_FOR_API)} TO {_API}")
    op.execute(f"GRANT EXECUTE ON FUNCTION {', '.join(_FOR_WORKER)} TO {_WORKER}")

    own = "company_id = (SELECT actor_company())"
    curator = "(SELECT actor_curates())"
    rules = {
        "library_documents": f"{own} AND (withdrawn_at IS NULL OR {curator})",
        "library_versions": f"{own} AND ({curator} OR (state = 'ready' AND audience = 'team' "
        "AND (unit_id IS NULL OR actor_reaches_unit(unit_id)) "
        "AND (valid_until IS NULL OR valid_until >= (now() AT TIME ZONE 'America/Sao_Paulo')::date) "
        "AND EXISTS (SELECT FROM library_documents d WHERE d.id = document_id AND d.current = number)))",
        # A regra da versão vale aqui dentro: quem não a lê também não lê os trechos.
        "library_passages": f"{own} AND EXISTS (SELECT FROM library_versions v "
        "WHERE v.document_id = library_passages.document_id AND v.number = library_passages.number)",
    }
    for table in _TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    for table, rule in rules.items():  # `library_files` fica sem nenhuma: ninguém lê a quarentena pela API
        op.execute(f"CREATE POLICY for_readers ON {table} FOR SELECT TO {_API} USING ({rule})")
        op.execute(f"GRANT SELECT ON {table} TO {_API}")


def downgrade() -> None:
    # Os documentos se perdem, e a trilha já usada impede a volta: é para antes do primeiro uso.
    for table in reversed(_TABLES):
        op.drop_table(table)
    op.execute(f"DROP FUNCTION {', '.join(_FOR_API | _FOR_WORKER | _INTERNAL)}")
    _previous("0028")._allow(_known())
