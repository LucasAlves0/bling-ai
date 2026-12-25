"""As regras "quem leva X pode precisar de Y". Desenho em docs/OFFERS.md.

Revisão: 0032
Anterior: 0031

- `offer_rules` é a regra; `offer_rule_versions`, cada versão dela. Uma versão publicada não muda mais: editar cria um
  rascunho, e publicar encerra a anterior. Uma sugestão antiga sempre diz por qual versão nasceu.
- Um produto é um código do Bling, e vale só na conexão em que foi escolhido, como uma loja (0023).
- `revision` recusa quem edita, publica ou pausa a partir de uma tela antiga.
- Só publica quem tem a curadoria, e só com a compatibilidade confirmada e a evidência escrita. O banco confere.
"""

import sqlalchemy as sa
from alembic import context, op

revision = "0032"
down_revision = "0031"
branch_labels = None
depends_on = None

_API, _WORKER = "bling_ai_api", "bling_ai_worker"
_AUDITED = (
    "'offer_rule.saved', 'offer_rule.published', 'offer_rule.paused', 'offer_rule.resumed', 'offer_rule.archived'"
)
_NO_UNIT = "'00000000-0000-0000-0000-000000000000'::uuid"

_CURATES = """
CREATE FUNCTION actor_curates() RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT coalesce(public.actor_role() = 'owner' OR EXISTS (
        SELECT FROM public.company_memberships m WHERE m.company_id = public.actor_company()
          AND m.user_id = nullif(current_setting('app.user_id', true), '')::uuid
          AND m.can_curate AND m.deactivated_at IS NULL), false)
$$
"""

# Quem chama já passou por `lock_for_change`: as mudanças de uma empresa acontecem uma por vez.
_TAKE = """
CREATE FUNCTION take_offer_rule(p_rule uuid, p_revision integer) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
    IF NOT public.actor_curates() THEN
        RAISE EXCEPTION 'Pessoa fora do alcance.' USING ERRCODE = 'insufficient_privilege';
    END IF;
    UPDATE public.offer_rules r SET revision = r.revision + 1
        WHERE r.id = p_rule AND r.company_id = public.actor_company() AND r.archived_at IS NULL
          AND r.revision = p_revision;
    RETURN FOUND;
END $$
"""

_SAVE = """
CREATE FUNCTION save_offer_draft(p_rule uuid, p_revision integer, p_generation integer, p_content jsonb) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    company uuid := public.actor_company();
    person uuid := nullif(current_setting('app.user_id', true), '')::uuid;
    moment timestamptz := clock_timestamp();
    rule uuid := p_rule;
    connection public.bling_connections;
BEGIN
    IF NOT public.actor_curates() THEN
        RAISE EXCEPTION 'Pessoa fora do alcance.' USING ERRCODE = 'insufficient_privilege';
    END IF;
    SELECT * INTO connection FROM public.bling_connections c WHERE c.company_id = company
        AND c.connector = p_content ->> 'conector' AND c.status = 'active' AND c.generation = p_generation FOR SHARE;
    IF NOT FOUND THEN
        RETURN NULL;
    END IF;
    IF rule IS NULL THEN
        INSERT INTO public.offer_rules (company_id, created_by, created_at) VALUES (company, person, moment)
            RETURNING id INTO rule;
    ELSIF NOT public.take_offer_rule(rule, p_revision) THEN
        RETURN NULL;
    END IF;
    DELETE FROM public.offer_rule_versions v WHERE v.company_id = company AND v.rule_id = rule
        AND v.published_at IS NULL;
    INSERT INTO public.offer_rule_versions (company_id, rule_id, number, connector, generation, account_id, title,
            trigger_product, trigger_code, trigger_name, offer_product, offer_code, offer_name, unit_id,
            compatibility, evidence, note, min_stock, priority, starts_at, ends_at, created_by, created_at)
        SELECT company, rule, coalesce((SELECT max(v.number) FROM public.offer_rule_versions v
                WHERE v.company_id = company AND v.rule_id = rule), 0) + 1,
            connection.connector, connection.generation, connection.account_id, n.titulo, n.produto_x, n.codigo_x,
            n.nome_x, n.produto_y, n.codigo_y, n.nome_y, n.unidade, n.compatibilidade, n.evidencia, n.observacao,
            n.estoque_minimo, n.prioridade, n.inicio, n.fim, person, moment
        FROM jsonb_to_record(p_content) AS n (titulo text, produto_x text, codigo_x text, nome_x text, produto_y text,
            codigo_y text, nome_y text, unidade uuid, compatibilidade text, evidencia text, observacao text,
            estoque_minimo numeric, prioridade integer, inicio timestamptz, fim timestamptz);
    RETURN rule;
END $$
"""

_PUBLISH = """
CREATE FUNCTION publish_offer_rule(p_rule uuid, p_revision integer, p_draft uuid) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    company uuid := public.actor_company();
    person uuid := nullif(current_setting('app.user_id', true), '')::uuid;
    moment timestamptz := clock_timestamp();
    draft public.offer_rule_versions;
BEGIN
    IF NOT public.take_offer_rule(p_rule, p_revision) THEN
        RETURN 'changed';
    END IF;
    SELECT * INTO draft FROM public.offer_rule_versions v WHERE v.company_id = company AND v.rule_id = p_rule
        AND v.id = p_draft AND v.published_at IS NULL FOR UPDATE;
    IF NOT FOUND THEN
        RETURN 'changed';
    ELSIF draft.compatibility <> 'confirmed' THEN
        RETURN 'not_confirmed';
    ELSIF draft.ends_at <= moment THEN
        RETURN 'over';
    ELSIF NOT public.bling_link_holds(company, draft.connector, draft.generation, draft.account_id) THEN
        RETURN 'old_connection';
    ELSIF draft.unit_id IS NOT NULL AND NOT EXISTS (SELECT FROM public.units u WHERE u.company_id = company
            AND u.id = draft.unit_id AND u.deactivated_at IS NULL) THEN
        RETURN 'closed_unit';
    END IF;
    UPDATE public.offer_rule_versions v SET ended_at = moment WHERE v.company_id = company AND v.rule_id = p_rule
        AND v.published_at IS NOT NULL AND v.ended_at IS NULL;
    UPDATE public.offer_rule_versions v SET published_at = moment, published_by = person WHERE v.id = draft.id;
    RETURN 'published';
END $$
"""

# Pausar vale na hora: quem for avisar confere a regra de novo imediatamente antes.
_PAUSE = """
CREATE FUNCTION pause_offer_rule(p_rule uuid, p_revision integer, p_paused boolean) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
    IF NOT public.take_offer_rule(p_rule, p_revision) THEN
        RETURN false;
    END IF;
    UPDATE public.offer_rules r SET paused_at = CASE WHEN p_paused THEN clock_timestamp() END WHERE r.id = p_rule;
    RETURN true;
END $$
"""

_ARCHIVE = """
CREATE FUNCTION archive_offer_rule(p_rule uuid, p_revision integer) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    moment timestamptz := clock_timestamp();
BEGIN
    IF NOT public.take_offer_rule(p_rule, p_revision) THEN
        RETURN false;
    END IF;
    DELETE FROM public.offer_rule_versions v WHERE v.rule_id = p_rule AND v.published_at IS NULL;
    UPDATE public.offer_rule_versions v SET ended_at = moment WHERE v.rule_id = p_rule AND v.ended_at IS NULL;
    UPDATE public.offer_rules r SET archived_at = moment WHERE r.id = p_rule;
    RETURN true;
END $$
"""

# Vale também para a dona das tabelas: nenhuma função reescreve o que já foi publicado.
_KEEP = """
CREATE FUNCTION keep_offer_versions() RETURNS trigger LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
    IF OLD.published_at IS NOT NULL AND (TG_OP = 'DELETE' OR OLD.ended_at IS NOT NULL
            OR to_jsonb(NEW) - 'ended_at' IS DISTINCT FROM to_jsonb(OLD) - 'ended_at') THEN
        RAISE EXCEPTION 'Uma versão publicada não muda.' USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN CASE TG_OP WHEN 'DELETE' THEN OLD ELSE NEW END;
END $$
"""

_INTERNAL = {"take_offer_rule(uuid, integer)": _TAKE, "keep_offer_versions()": _KEEP}
_FOR_API = {
    "actor_curates()": _CURATES,
    "save_offer_draft(uuid, integer, integer, jsonb)": _SAVE,
    "publish_offer_rule(uuid, integer, uuid)": _PUBLISH,
    "pause_offer_rule(uuid, integer, boolean)": _PAUSE,
    "archive_offer_rule(uuid, integer)": _ARCHIVE,
}
_TABLES = "offer_rules", "offer_rule_versions"


def _previous(number: str):
    return context.script.get_revision(number).module


def _known() -> str:
    operations = _previous("0030")
    return f"{operations._known()}, {operations._AUDITED}"


def upgrade() -> None:
    links, code = _previous("0023"), _previous("0028")._code
    moment = links._moment
    text = lambda name, size, nullable=True: sa.Column(name, sa.String(length=size), nullable=nullable)  # noqa: E731
    op.create_table(
        "offer_rules",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("revision", sa.Integer(), server_default=sa.text("1"), nullable=False),
        moment("paused_at", nullable=True),
        moment("archived_at", nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        moment("created_at", nullable=False),
        links._member_key("offer_rules", "created_by", "created_by"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_offer_rules")),
        sa.UniqueConstraint("company_id", "id", name=op.f("uq_offer_rules_company_id_id")),
    )
    op.create_table(
        "offer_rule_versions",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("rule_id", sa.Uuid(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("connector", sa.String(length=20), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("account_id", sa.String(length=200), nullable=True),
        text("title", 80, nullable=False),
        code("trigger_product", nullable=False),
        text("trigger_code", 64),
        text("trigger_name", 200, nullable=False),
        code("offer_product", nullable=False),
        text("offer_code", 64),
        text("offer_name", 200, nullable=False),
        sa.Column("unit_id", sa.Uuid(), nullable=True),
        text("compatibility", 20, nullable=False),
        text("evidence", 500),
        text("note", 500),
        sa.Column("min_stock", sa.Numeric(14, 4), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False),
        moment("starts_at", nullable=True),
        moment("ends_at", nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        moment("created_at", nullable=False),
        sa.Column("published_by", sa.Uuid(), nullable=True),
        moment("published_at", nullable=True),
        moment("ended_at", nullable=True),
        *(
            sa.CheckConstraint(condition, name=op.f(f"ck_offer_rule_versions_{name}"))
            for name, condition in {
                "different_products": "trigger_product <> offer_product",
                "compatibility_known": "compatibility::text IN ('unknown', 'confirmed', 'incompatible')",
                "published_whole": "(published_at IS NULL) = (published_by IS NULL)",
                "published_with_evidence": "published_at IS NULL OR (compatibility::text = 'confirmed' "
                "AND btrim(coalesce(evidence, '')) <> '')",
                "ended_after_published": "ended_at IS NULL OR published_at IS NOT NULL",
                "period_in_order": "ends_at > starts_at",
                "title_filled": "btrim(title) <> ''",
                "stock_positive": "min_stock > 0",
                "priority_bounded": "priority BETWEEN 1 AND 100",
            }.items()
        ),
        sa.ForeignKeyConstraint(
            ["company_id", "rule_id"],
            ["offer_rules.company_id", "offer_rules.id"],
            name=op.f("fk_offer_rule_versions_offer_rules"),
            ondelete="RESTRICT",
        ),
        _previous("0028")._connection_key("offer_rule_versions"),
        links._unit_key("offer_rule_versions"),
        links._member_key("offer_rule_versions", "created_by", "created_by"),
        links._member_key("offer_rule_versions", "published_by", "published_by"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_offer_rule_versions")),
        sa.UniqueConstraint("company_id", "id", name=op.f("uq_offer_rule_versions_company_id_id")),
        sa.UniqueConstraint(
            "company_id", "rule_id", "number", name=op.f("uq_offer_rule_versions_company_id_rule_id_number")
        ),
    )
    current = "published_at IS NOT NULL AND ended_at IS NULL"
    for name, columns, condition in (
        ("uq_offer_rule_versions_draft", ["company_id", "rule_id"], "published_at IS NULL"),
        ("uq_offer_rule_versions_current", ["company_id", "rule_id"], current),
        (
            "uq_offer_rule_versions_pair",
            [
                "company_id",
                "connector",
                "generation",
                "trigger_product",
                "offer_product",
                sa.text(f"COALESCE(unit_id, {_NO_UNIT})"),
            ],
            current,
        ),
    ):
        op.create_index(name, "offer_rule_versions", columns, unique=True, postgresql_where=sa.text(condition))
    _previous("0028")._allow(f"{_known()}, {_AUDITED}")
    for statement in (*_INTERNAL.values(), *_FOR_API.values()):
        op.execute(statement)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {', '.join((*_INTERNAL, *_FOR_API))} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {', '.join(_FOR_API)} TO {_API}")
    op.execute(
        "CREATE TRIGGER keep_offer_versions BEFORE UPDATE OR DELETE ON offer_rule_versions FOR EACH ROW "
        "EXECUTE FUNCTION keep_offer_versions()"
    )
    for table in _TABLES:
        own = "company_id = (SELECT actor_company())"
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY for_curators ON {table} FOR SELECT TO {_API} USING ({own} AND (SELECT actor_curates()))"
        )
        op.execute(f"CREATE POLICY for_the_service ON {table} FOR SELECT TO {_WORKER} USING ({own})")
        op.execute(f"GRANT SELECT ON {table} TO {_API}, {_WORKER}")


def downgrade() -> None:
    for table in reversed(_TABLES):
        op.drop_table(table)
    op.execute(f"DROP FUNCTION {', '.join((*_FOR_API, *_INTERNAL))}")
    _previous("0028")._allow(_known())
