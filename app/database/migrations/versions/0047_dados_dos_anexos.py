"""O que foi lido em cada anexo e o que a pessoa confirmou. Desenho em docs/ATTACHMENTS.md.

Revisão: 0047
Anterior: 0046

- Uma linha por campo, com o trecho e a página de onde ele saiu. O texto inteiro do arquivo não é guardado.
- O worker grava a leitura na mesma transação que aprova o arquivo, e só com o código atual da análise.
- A API só escreve a confirmação. O que foi lido não muda: dá para ver o que a pessoa corrigiu.
- Apagar o arquivo apaga tudo o que saiu dele.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0047"
down_revision = "0046"
branch_labels = None
depends_on = None

_API, _WORKER = "bling_ai_api", "bling_ai_worker"
_RECORD = "record_attachment_fields(uuid, uuid, jsonb)"
_RECORDS = """
CREATE FUNCTION record_attachment_fields(p_id uuid, p_lease uuid, p_fields jsonb)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    v_file public.attachments%ROWTYPE;
BEGIN
    SELECT * INTO v_file FROM public.attachments a
        WHERE a.id = p_id AND a.state = 'processing' AND a.lease = p_lease FOR UPDATE;
    IF NOT FOUND THEN RETURN false; END IF;
    DELETE FROM public.attachment_fields f WHERE f.attachment_id = p_id;
    INSERT INTO public.attachment_fields
            (company_id, user_id, attachment_id, field, certainty, value, snippet, page, method, candidates)
        SELECT v_file.company_id, v_file.user_id, p_id, f.field, f.certainty, f.value, f.snippet, f.page, f.method,
                f.candidates
            FROM jsonb_to_recordset(p_fields) AS f(field text, certainty text, value text, snippet text, page smallint,
                method text, candidates text[]);
    RETURN true;
END $$
"""


def upgrade() -> None:
    op.create_table(
        "attachment_fields",
        sa.Column("attachment_id", sa.Uuid(), nullable=False),
        sa.Column("field", sa.String(20), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("certainty", sa.String(20), nullable=False),
        sa.Column("value", sa.String(60), nullable=True),
        sa.Column("snippet", sa.String(160), nullable=True),
        sa.Column("page", sa.SmallInteger(), nullable=True),
        sa.Column("method", sa.String(20), nullable=False),
        sa.Column("candidates", postgresql.ARRAY(sa.String(60)), server_default="{}", nullable=False),
        sa.Column("confirmed", sa.String(60), nullable=True),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "field::text IN ('marca', 'codigo', 'modelo', 'revisao', 'tensao')",
            name=op.f("ck_attachment_fields_field_known"),
        ),
        sa.CheckConstraint(
            "certainty::text IN ('lido', 'incerto', 'conflito', 'ausente')",
            name=op.f("ck_attachment_fields_certainty_known"),
        ),
        sa.CheckConstraint(
            "method::text IN ('texto', 'imagem', 'simulado', 'nenhum')", name=op.f("ck_attachment_fields_method_known")
        ),
        sa.CheckConstraint(
            "(value IS NOT NULL) = (certainty::text IN ('lido', 'incerto'))",
            name=op.f("ck_attachment_fields_value_when_one"),
        ),
        sa.CheckConstraint(
            "(cardinality(candidates) BETWEEN 2 AND 5) = (certainty = 'conflito')",
            name=op.f("ck_attachment_fields_candidates_in_conflict"),
        ),
        sa.CheckConstraint("btrim(confirmed) <> ''", name=op.f("ck_attachment_fields_confirmed_filled")),
        sa.CheckConstraint(
            "confirmed IS NULL OR confirmed_at IS NOT NULL", name=op.f("ck_attachment_fields_confirmed_when")
        ),
        sa.ForeignKeyConstraint(
            ["company_id", "user_id", "attachment_id"],
            ["attachments.company_id", "attachments.user_id", "attachments.id"],
            name=op.f("fk_attachment_fields_attachments"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("attachment_id", "field", name=op.f("pk_attachment_fields")),
    )
    own = "company_id = (SELECT actor_company()) AND user_id = (SELECT actor_person())"
    op.execute("ALTER TABLE attachment_fields ENABLE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY own ON attachment_fields FOR ALL TO {_API} USING ({own}) WITH CHECK ({own})")
    op.execute(f"GRANT SELECT, UPDATE (confirmed, confirmed_at) ON attachment_fields TO {_API}")
    op.execute(_RECORDS)
    op.execute(f"REVOKE ALL ON FUNCTION {_RECORD} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {_RECORD} TO {_WORKER}")


def downgrade() -> None:
    op.execute(f"DROP FUNCTION {_RECORD}")
    op.drop_table("attachment_fields")
