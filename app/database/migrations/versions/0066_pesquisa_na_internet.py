"""Se a empresa pesquisa na internet, até quanto, e quantas vezes já pesquisou (Issue 246).

Revisão: 0066
Anterior: 0065

- `web_settings` começa vazia, e sem uma linha **nada é pesquisado**. Só o proprietário a grava, pela função.
- `web_searches` tem uma linha por pesquisa: quem, quando, por qual mecanismo, com que resultado e a que custo. **As
  palavras pesquisadas não ficam aqui**, nem os endereços: a pergunta e as referências estão só na conversa da pessoa.
- Quem soma e decide é `reserve_web_search`, com a linha da empresa travada, antes de qualquer pedido sair. Uma pesquisa
  sem fim conhecido continua contando.
- A mesma função recusa o nome da empresa, de uma unidade ou de alguém da equipe. Ela devolve só que recusou, porque um
  vendedor não lê os nomes dos colegas.
- O custo é em bilionésimos de dólar, como em `ai_usage`. Um buscador próprio custa zero.
"""

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects import postgresql

revision = "0066"
down_revision = "0065"
branch_labels = None
depends_on = None

_API = "bling_ai_api"
_AUDITED = "'web_settings.changed'"
_ROLES = "ARRAY['owner'::text, 'admin'::text, 'manager'::text, 'seller'::text]"
_FUNCTIONS = {
    # NULL: outra pessoa gravou antes, e nada foi feito.
    "save_web_settings(integer, text, text[], integer, integer)": """
CREATE FUNCTION save_web_settings(p_expected integer, p_mode text, p_roles text[], p_person integer, p_day integer)
RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    company uuid := public.actor_company();
    saved integer;
BEGIN
    IF public.actor_role() IS DISTINCT FROM 'owner' THEN
        RAISE EXCEPTION 'Só o proprietário configura a pesquisa.' USING ERRCODE = 'insufficient_privilege';
    END IF;
    INSERT INTO public.web_settings AS s (company_id, mode, roles, person_day_limit, company_day_limit, version,
            changed_at)
        SELECT company, p_mode, p_roles, p_person, p_day, 1, clock_timestamp() WHERE p_expected = 0
        ON CONFLICT (company_id) DO NOTHING RETURNING s.version INTO saved;
    IF saved IS NULL THEN
        UPDATE public.web_settings s SET mode = p_mode, roles = p_roles, person_day_limit = p_person,
                company_day_limit = p_day, version = s.version + 1, changed_at = clock_timestamp()
            WHERE s.company_id = company AND s.version = p_expected RETURNING s.version INTO saved;
    END IF;
    RETURN saved;
END $$
""",
    # O motivo da recusa, ou NULL se a pesquisa pode sair. `p_words` já vem sem acentos e em minúsculas.
    "reserve_web_search(uuid, text, text[])": """
CREATE FUNCTION reserve_web_search(p_id uuid, p_origin text, p_words text[]) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    company uuid := public.actor_company();
    person uuid := public.actor_person();
    rule public.web_settings%ROWTYPE;
    mine bigint; day bigint;
    moment timestamptz;
BEGIN
    IF person IS NULL OR public.actor_role() IS NULL THEN
        RAISE EXCEPTION 'Sem uma pessoa na empresa.' USING ERRCODE = 'insufficient_privilege';
    END IF;
    SELECT * INTO rule FROM public.web_settings s WHERE s.company_id = company FOR UPDATE;
    IF NOT FOUND OR rule.mode = 'off' OR (p_origin = 'automatic' AND rule.mode <> 'automatic') THEN
        RETURN 'off';
    END IF;
    IF public.actor_role()::text <> ALL (rule.roles) THEN RETURN 'role'; END IF;
    IF EXISTS (
        SELECT FROM (
            SELECT 'c' AS kind, c.id, c.name FROM public.companies c WHERE c.id = company
            UNION ALL SELECT 'u', u.id, u.name FROM public.units u WHERE u.company_id = company
            UNION ALL SELECT 'p', p.id, p.name FROM public.users p
                JOIN public.company_memberships m ON m.user_id = p.id AND m.company_id = company
        ) known
        CROSS JOIN LATERAL (
            SELECT DISTINCT part FROM regexp_split_to_table(
                translate(lower(known.name), 'áàâãäéèêëíìîïóòôõöúùûüçñ', 'aaaaaeeeeiiiiooooouuuucn'), '[^a-z0-9]+'
            ) AS part
            -- Palavras do ramo: sozinhas, não dizem de que loja se fala, e recusariam quase toda pergunta.
            WHERE length(part) > 2 AND part <> ALL (ARRAY['loja', 'lojas', 'pecas', 'peca', 'assistencia', 'tecnica',
                'eletro', 'eletrodomesticos', 'refrigeracao', 'lavadoras', 'maquinas', 'comercio', 'servicos', 'ltda',
                'matriz', 'filial', 'unidade', 'empresa', 'casa', 'das', 'dos'])
        ) parts
        GROUP BY known.kind, known.id
        -- Duas palavras de um nome dizem de quem se fala. Uma só, comum, não: "Silva" ou "Refrigeração".
        HAVING count(*) FILTER (WHERE parts.part = ANY (p_words)) >= least(2, count(*))
    ) THEN RETURN 'private'; END IF;
    moment := clock_timestamp();  -- depois de esperar a vez
    SELECT count(*) FILTER (WHERE w.user_id = person), count(*) INTO mine, day
        FROM public.web_searches w WHERE w.company_id = company AND w.created_at > moment - interval '1 day';
    IF mine >= rule.person_day_limit THEN RETURN 'person_day'; END IF;
    IF day >= rule.company_day_limit THEN RETURN 'company_day'; END IF;
    INSERT INTO public.web_searches (id, company_id, user_id, origin, state, cached, pages, cost, created_at)
        VALUES (p_id, company, person, p_origin, 'started', false, 0, 0, moment);
    RETURN NULL;
END $$
""",
    "settle_web_search(uuid, text, text, boolean, boolean, integer, bigint)": """
CREATE FUNCTION settle_web_search(p_id uuid, p_state text, p_engine text, p_simulated boolean, p_cached boolean,
    p_pages integer, p_cost bigint) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
    UPDATE public.web_searches w SET state = p_state, engine = p_engine, simulated = p_simulated, cached = p_cached,
            pages = p_pages, cost = p_cost, ended_at = clock_timestamp()
        WHERE w.id = p_id AND w.company_id = public.actor_company() AND w.user_id = public.actor_person()
          AND w.state = 'started';
    RETURN FOUND;
END $$
""",
}


def _previous(number: str):
    return context.script.get_revision(number).module


def _known() -> str:
    before = _previous("0065")
    return f"{before._known()}, {before._AUDITED}"


def upgrade() -> None:
    moment, checks = _previous("0023")._moment, _previous("0052")._checks
    op.create_table(
        "web_settings",
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("mode", sa.String(20), nullable=False),
        sa.Column("roles", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("person_day_limit", sa.Integer(), nullable=False),
        sa.Column("company_day_limit", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        moment("changed_at", nullable=False),
        *checks(
            "web_settings",
            mode_known="mode::text IN ('off', 'manual', 'automatic')",
            roles_known=f"cardinality(roles) >= 1 AND cardinality(roles) <= 4 AND roles <@ {_ROLES}",
            limits_in_order="person_day_limit > 0 AND company_day_limit >= person_day_limit"
            " AND company_day_limit <= 5000",
            version_positive="version > 0",
        ),
        sa.ForeignKeyConstraint(
            ["company_id"], ["companies.id"], name=op.f("fk_web_settings_company_id_companies"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("company_id", name=op.f("pk_web_settings")),
    )
    op.create_table(
        "web_searches",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("origin", sa.String(20), nullable=False),
        sa.Column("state", sa.String(20), nullable=False),
        sa.Column("engine", sa.String(40), nullable=True),
        sa.Column("simulated", sa.Boolean(), nullable=True),
        sa.Column("cached", sa.Boolean(), nullable=False),
        sa.Column("pages", sa.Integer(), nullable=False),
        sa.Column("cost", sa.BigInteger(), nullable=False),
        moment("created_at", nullable=False),
        moment("ended_at", nullable=True),
        *checks(
            "web_searches",
            origin_known="origin::text IN ('manual', 'automatic')",
            state_known="state::text IN ('started', 'found', 'empty', 'failed')",
            ended_when_over="(state = 'started') = (ended_at IS NULL)",
            numbers_not_negative="pages >= 0 AND cost >= 0",
        ),
        sa.ForeignKeyConstraint(
            ["company_id", "user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            name="fk_web_searches_user_id",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_web_searches")),
    )
    op.create_index("ix_web_searches_period", "web_searches", ["company_id", "created_at"])

    _previous("0028")._allow(f"{_known()}, {_AUDITED}")
    for statement in _FUNCTIONS.values():
        op.execute(statement)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {', '.join(_FUNCTIONS)} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {', '.join(_FUNCTIONS)} TO {_API}")
    for table, more in (("web_settings", ""), ("web_searches", " AND (SELECT actor_role()) = 'owner'")):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY for_people ON {table} FOR SELECT TO {_API}"
            f" USING (company_id = (SELECT actor_company()){more})"
        )
        op.execute(f"GRANT SELECT ON {table} TO {_API}")


def downgrade() -> None:
    # A trilha já usada impede a volta: é para antes do primeiro uso.
    op.execute(f"DROP FUNCTION {', '.join(_FUNCTIONS)}")
    op.drop_table("web_searches")
    op.drop_table("web_settings")
    _previous("0028")._allow(_known())
