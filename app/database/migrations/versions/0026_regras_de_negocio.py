"""Versões das regras de negócio de cada empresa. Desenho em docs/RULES.md.

Revisão: 0026
Anterior: 0025

Uma linha é um rascunho, a versão em vigor ou uma antiga. O estado não é guardado: sai das datas. Há no máximo um
rascunho e uma versão em vigor por empresa, e o número só é dado ao publicar. Depois disso, um gatilho recusa qualquer
mudança que não seja o fim da vigência: um total antigo continua podendo ser explicado pela regra que o produziu.

Sem nenhuma versão publicada vale a regra inicial, que está no código (app/business_rules/policy.py). A migração não
grava política comercial em nome de ninguém.
"""

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects import postgresql

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None

_API = "bling_ai_api"
_AUDITED = "'business_rules.saved', 'business_rules.published', 'business_rules.discarded'"

_KEEP = """
CREATE FUNCTION keep_published_rules() RETURNS trigger LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
    IF OLD.published_at IS NULL THEN
        RETURN CASE TG_OP WHEN 'DELETE' THEN OLD ELSE NEW END;
    ELSIF TG_OP = 'DELETE' OR OLD.ended_at IS NOT NULL OR NEW.ended_at IS NULL
          OR to_jsonb(OLD) - 'ended_at' <> to_jsonb(NEW) - 'ended_at' THEN
        RAISE EXCEPTION 'Uma regra publicada não muda.' USING ERRCODE = 'object_not_in_prerequisite_state';
    END IF;
    RETURN NEW;
END $$
"""

# `p_version` é a data do rascunho que a página mostrava, ou nulo se ela não mostrava nenhum.
_SAVE = """
CREATE FUNCTION save_business_rules(p_version timestamptz, p_content jsonb, p_source uuid,
                                    OUT outcome text, OUT rules uuid)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    company uuid := public.actor_company();
    person uuid := nullif(current_setting('app.user_id', true), '')::uuid;
    known public.business_rules;
BEGIN
    IF public.actor_role() IS DISTINCT FROM 'owner' THEN
        RAISE EXCEPTION 'Pessoa fora do alcance.' USING ERRCODE = 'insufficient_privilege';
    END IF;
    PERFORM FROM public.companies c WHERE c.id = company FOR NO KEY UPDATE;
    SELECT * INTO known FROM public.business_rules r
        WHERE r.company_id = company AND r.published_at IS NULL FOR UPDATE;
    rules := known.id;
    IF known.updated_at IS DISTINCT FROM p_version THEN
        outcome := 'changed';
        RETURN;
    ELSIF p_source IS NOT NULL AND NOT EXISTS (
        SELECT FROM public.business_rules r
        WHERE r.id = p_source AND r.company_id = company AND r.published_at IS NOT NULL) THEN
        outcome := 'unknown';
        RETURN;
    END IF;
    IF known.id IS NULL THEN
        INSERT INTO public.business_rules AS r (company_id, content, restored_from, edited_by, updated_at)
            VALUES (company, p_content, p_source, person, clock_timestamp()) RETURNING r.id INTO rules;
    ELSE
        UPDATE public.business_rules r SET content = p_content, restored_from = p_source, edited_by = person,
                updated_at = clock_timestamp() WHERE r.id = known.id;
    END IF;
    outcome := 'saved';
END $$
"""

_DISCARD = """
CREATE FUNCTION discard_business_rules(p_rules uuid, p_version timestamptz) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
    IF public.actor_role() IS DISTINCT FROM 'owner' THEN
        RAISE EXCEPTION 'Pessoa fora do alcance.' USING ERRCODE = 'insufficient_privilege';
    END IF;
    DELETE FROM public.business_rules r
        WHERE r.id = p_rules AND r.company_id = public.actor_company() AND r.published_at IS NULL
          AND r.updated_at = p_version;
    RETURN FOUND;
END $$
"""

# Quem publica viu este rascunho e esta versão em vigor. Se um dos dois mudou, a decisão foi sobre outra coisa.
_PUBLISH = """
CREATE FUNCTION publish_business_rules(p_rules uuid, p_version timestamptz, p_active uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    company uuid := public.actor_company();
    person uuid := nullif(current_setting('app.user_id', true), '')::uuid;
    moment timestamptz;
    known public.business_rules;
    active uuid;
BEGIN
    IF public.actor_role() IS DISTINCT FROM 'owner' THEN
        RAISE EXCEPTION 'Pessoa fora do alcance.' USING ERRCODE = 'insufficient_privilege';
    END IF;
    PERFORM FROM public.companies c WHERE c.id = company FOR NO KEY UPDATE;
    SELECT * INTO known FROM public.business_rules r
        WHERE r.id = p_rules AND r.company_id = company AND r.published_at IS NULL FOR UPDATE;
    SELECT r.id INTO active FROM public.business_rules r
        WHERE r.company_id = company AND r.published_at IS NOT NULL AND r.ended_at IS NULL FOR UPDATE;
    IF known.id IS NULL OR known.updated_at <> p_version OR active IS DISTINCT FROM p_active THEN
        RETURN false;
    END IF;
    moment := clock_timestamp();
    UPDATE public.business_rules r SET ended_at = moment WHERE r.id = active;
    UPDATE public.business_rules r SET published_by = person, published_at = moment, number = 1 + (
            SELECT coalesce(max(o.number), 0) FROM public.business_rules o WHERE o.company_id = company)
        WHERE r.id = known.id;
    RETURN true;
END $$
"""

_FOR_API = {
    "save_business_rules(timestamptz, jsonb, uuid)": _SAVE,
    "discard_business_rules(uuid, timestamptz)": _DISCARD,
    "publish_business_rules(uuid, timestamptz, uuid)": _PUBLISH,
}


def _previous(number: str):
    return context.script.get_revision(number).module


def _known() -> str:
    links = _previous("0023")
    return f"{links._known()}, {links._AUDITED}"


def _allow(actions: str) -> None:
    _previous("0016")._check("ck_audit_events_action_known", "audit_events", f"action::text IN ({actions})")


def upgrade() -> None:
    member = _previous("0023")._member_key
    op.create_table(
        "business_rules",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=True),
        sa.Column("content", postgresql.JSONB(), nullable=False),
        sa.Column("restored_from", sa.Uuid(), nullable=True),
        sa.Column("edited_by", sa.Uuid(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("published_by", sa.Uuid(), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "num_nonnulls(number, published_by, published_at) IN (0, 3)", name=op.f("ck_business_rules_published_whole")
        ),
        sa.CheckConstraint("number > 0", name=op.f("ck_business_rules_number_positive")),
        sa.CheckConstraint("ended_at >= published_at", name=op.f("ck_business_rules_ended_after")),
        sa.CheckConstraint(
            "ended_at IS NULL OR published_at IS NOT NULL", name=op.f("ck_business_rules_only_published_ends")
        ),
        sa.CheckConstraint(
            "jsonb_typeof(content) = 'object' AND octet_length(content::text) <= 20000",
            name=op.f("ck_business_rules_content_bounded"),
        ),
        sa.ForeignKeyConstraint(
            ["company_id"], ["companies.id"], name=op.f("fk_business_rules_companies"), ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["company_id", "restored_from"],
            ["business_rules.company_id", "business_rules.id"],
            name=op.f("fk_business_rules_restored_from"),
            ondelete="RESTRICT",
        ),
        member("business_rules", "edited_by", "edited_by"),
        member("business_rules", "published_by", "published_by"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_business_rules")),
        sa.UniqueConstraint("company_id", "id", name=op.f("uq_business_rules_company_id_id")),
        sa.UniqueConstraint("company_id", "number", name=op.f("uq_business_rules_company_id_number")),
    )
    for name, condition in (
        ("uq_business_rules_draft", "published_at IS NULL"),
        ("uq_business_rules_active", "published_at IS NOT NULL AND ended_at IS NULL"),
    ):
        op.create_index(name, "business_rules", ["company_id"], unique=True, postgresql_where=sa.text(condition))
    _allow(f"{_known()}, {_AUDITED}")
    for statement in (_KEEP, *_FOR_API.values()):
        op.execute(statement)
    op.execute(f"REVOKE EXECUTE ON FUNCTION keep_published_rules(), {', '.join(_FOR_API)} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {', '.join(_FOR_API)} TO {_API}")
    op.execute(
        "CREATE TRIGGER keep_published_rules BEFORE UPDATE OR DELETE ON business_rules "
        "FOR EACH ROW EXECUTE FUNCTION keep_published_rules()"
    )
    # Quem consulta um total precisa saber por qual regra. O rascunho é só de quem administra a empresa.
    op.execute("ALTER TABLE business_rules ENABLE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY within_reach ON business_rules FOR SELECT TO {_API} USING "
        "(company_id = (SELECT actor_company()) AND "
        "(published_at IS NOT NULL OR (SELECT actor_role()) IN ('owner', 'admin')))"
    )
    op.execute(f"GRANT SELECT ON business_rules TO {_API}")


def downgrade() -> None:
    # Uma regra publicada explica totais já mostrados: sem ela, a volta perderia a política da empresa.
    op.execute("LOCK TABLE business_rules IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT FROM business_rules)")):
        raise RuntimeError("Há regras de negócio gravadas. Voltar apagaria a política da empresa.")
    op.drop_table("business_rules")
    op.execute(f"DROP FUNCTION keep_published_rules(), {', '.join(_FOR_API)}")
    _allow(_known())
