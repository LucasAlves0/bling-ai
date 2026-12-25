"""Fotos e documentos de uma conversa. Desenho em docs/ATTACHMENTS.md.

Revisão: 0045
Anterior: 0044

- `attachments`: o que a pessoa enviou, em que situação está e por que foi recusado. Só ela vê, como a conversa.
- `attachment_contents`: os bytes, separados para nenhuma listagem os ler por engano. O banco só os entrega depois da
  análise (`approved`): antes disso, nem a API consegue abri-los.
- `add_attachment` é a única entrada. Ela confere a conversa, o tamanho, a assinatura do formato e os limites da
  pessoa e da empresa, com a empresa travada: dois envios juntos não passam do limite.
- Apagar a conversa ou o anexo apaga os bytes na mesma transação.
"""

import sqlalchemy as sa
from alembic import op

revision = "0045"
down_revision = "0044"
branch_labels = None
depends_on = None

_API = "bling_ai_api"
_TABLES = ("attachments", "attachment_contents")
_NOW = sa.text("now()")

# Os mesmos números de app/attachments/files.py; um teste compara os dois.
_MAX_BYTES = 10 * 1024 * 1024
_ADD = f"""
CREATE FUNCTION add_attachment(
    p_key uuid, p_conversation uuid, p_name text, p_kind text, p_content bytea, OUT outcome text, OUT attachment uuid
)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    v_company uuid := public.actor_company();
    v_person uuid := public.actor_person();
    v_size integer := octet_length(p_content);
    v_sum text := encode(sha256(p_content), 'hex');
    v_known public.attachments%ROWTYPE;
    v_used bigint;
BEGIN
    IF v_person IS NULL THEN
        RAISE EXCEPTION 'Sem acesso à empresa.' USING ERRCODE = 'insufficient_privilege';
    END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended('attachments:' || v_company, 0));
    PERFORM FROM public.conversations c
        WHERE c.id = p_conversation AND c.company_id = v_company AND c.user_id = v_person FOR SHARE;
    IF NOT FOUND THEN outcome := 'not_found'; RETURN; END IF;
    SELECT * INTO v_known FROM public.attachments a
        WHERE a.company_id = v_company AND a.user_id = v_person AND a.request_key = p_key;
    IF FOUND THEN
        attachment := v_known.id;
        outcome := CASE WHEN v_known.sha256 = v_sum AND v_known.conversation_id = p_conversation
            THEN 'known' ELSE 'key_reused' END;
        RETURN;
    END IF;
    IF v_size IS NULL OR v_size NOT BETWEEN 1 AND {_MAX_BYTES} THEN outcome := 'size'; RETURN; END IF;
    IF NOT COALESCE(CASE p_kind
        WHEN 'jpeg' THEN substring(p_content FOR 3) = '\\xffd8ff'::bytea
        WHEN 'png' THEN substring(p_content FOR 8) = '\\x89504e470d0a1a0a'::bytea
        WHEN 'pdf' THEN substring(p_content FOR 5) = '\\x255044462d'::bytea
    END, false) THEN outcome := 'kind'; RETURN; END IF;
    IF (SELECT count(*) FROM public.attachments a
        WHERE a.conversation_id = p_conversation AND a.question_id IS NULL) >= 5 THEN outcome := 'many'; RETURN; END IF;
    IF (SELECT count(*) FROM public.attachments a WHERE a.company_id = v_company AND a.user_id = v_person
        AND a.created_at > clock_timestamp() - interval '10 minutes') >= 20 THEN outcome := 'rate'; RETURN; END IF;
    SELECT coalesce(sum(a.size), 0) INTO v_used FROM public.attachments a
        WHERE a.company_id = v_company AND a.user_id = v_person;
    IF v_used + v_size > {100 * 1024 * 1024} THEN outcome := 'person_quota'; RETURN; END IF;
    SELECT coalesce(sum(a.size), 0) INTO v_used FROM public.attachments a WHERE a.company_id = v_company;
    IF v_used + v_size > {1024 * 1024 * 1024} THEN outcome := 'company_quota'; RETURN; END IF;
    INSERT INTO public.attachments
        (company_id, user_id, conversation_id, request_key, name, kind, size, sha256, state, created_at)
        VALUES (v_company, v_person, p_conversation, p_key, p_name, p_kind, v_size, v_sum, 'quarantine',
            clock_timestamp())
        RETURNING id INTO attachment;
    INSERT INTO public.attachment_contents (attachment_id, company_id, user_id, content)
        VALUES (attachment, v_company, v_person, p_content);
    outcome := 'added';
END $$
"""  # noqa: S608 (só os números acima)


def _owned() -> tuple[sa.Column, sa.Column]:
    return sa.Column("company_id", sa.Uuid(), nullable=False), sa.Column("user_id", sa.Uuid(), nullable=False)


def upgrade() -> None:
    op.create_table(
        "attachments",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        *_owned(),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("question_id", sa.Uuid(), nullable=True),
        sa.Column("request_key", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("state", sa.String(20), nullable=False),
        sa.Column("reason", sa.String(40), nullable=True),
        sa.Column("width", sa.Integer(), nullable=True),
        sa.Column("height", sa.Integer(), nullable=True),
        sa.Column("pages", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=_NOW, nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("btrim(name) <> ''", name=op.f("ck_attachments_name_filled")),
        sa.CheckConstraint("kind::text IN ('jpeg', 'png', 'pdf')", name=op.f("ck_attachments_kind_known")),
        sa.CheckConstraint(
            "state::text IN ('quarantine', 'processing', 'ready', 'rejected')", name=op.f("ck_attachments_state_known")
        ),
        sa.CheckConstraint("(state = 'rejected') = (reason IS NOT NULL)", name=op.f("ck_attachments_reason_said")),
        sa.CheckConstraint(
            "(ended_at IS NOT NULL) = (state::text IN ('ready', 'rejected'))",
            name=op.f("ck_attachments_ended_when_over"),
        ),
        sa.CheckConstraint("question_id IS NULL OR state = 'ready'", name=op.f("ck_attachments_only_ready_is_asked")),
        sa.CheckConstraint(f"size BETWEEN 1 AND {_MAX_BYTES}", name=op.f("ck_attachments_size_bounded")),
        sa.CheckConstraint("width > 0 AND height > 0", name=op.f("ck_attachments_dimensions_positive")),
        sa.CheckConstraint("pages > 0", name=op.f("ck_attachments_pages_positive")),
        sa.ForeignKeyConstraint(
            ["company_id", "user_id", "conversation_id"],
            ["conversations.company_id", "conversations.user_id", "conversations.id"],
            name=op.f("fk_attachments_conversations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["company_id", "user_id", "question_id"],
            ["chat_questions.company_id", "chat_questions.user_id", "chat_questions.id"],
            name=op.f("fk_attachments_chat_questions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_attachments")),
        sa.UniqueConstraint("company_id", "user_id", "id", name=op.f("uq_attachments_owner")),
        sa.UniqueConstraint("company_id", "user_id", "request_key", name=op.f("uq_attachments_request")),
    )
    op.create_index("ix_attachments_conversation", "attachments", ["conversation_id"])
    op.create_index("ix_attachments_question", "attachments", ["question_id"])
    op.create_table(
        "attachment_contents",
        sa.Column("attachment_id", sa.Uuid(), nullable=False),
        *_owned(),
        sa.Column("approved", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("content", sa.LargeBinary(), nullable=False),
        sa.ForeignKeyConstraint(
            ["company_id", "user_id", "attachment_id"],
            ["attachments.company_id", "attachments.user_id", "attachments.id"],
            name=op.f("fk_attachment_contents_attachments"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("attachment_id", name=op.f("pk_attachment_contents")),
    )
    # Imagens e PDFs já vêm comprimidos: tentar de novo só gasta processador.
    op.execute("ALTER TABLE attachment_contents ALTER COLUMN content SET STORAGE EXTERNAL")
    own = "company_id = (SELECT actor_company()) AND user_id = (SELECT actor_person())"
    for table in _TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY own ON attachments FOR ALL TO {_API} USING ({own}) WITH CHECK ({own})")
    op.execute(
        f"CREATE POLICY own_after_approval ON attachment_contents FOR SELECT TO {_API} USING (approved AND {own})"
    )
    op.execute(f"GRANT SELECT, DELETE, UPDATE (question_id) ON attachments TO {_API}")
    op.execute(f"GRANT SELECT ON attachment_contents TO {_API}")
    op.execute(_ADD)
    name = "add_attachment(uuid, uuid, text, text, bytea)"
    op.execute(f"REVOKE ALL ON FUNCTION {name} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {name} TO {_API}")


def downgrade() -> None:
    op.execute("DROP FUNCTION add_attachment(uuid, uuid, text, text, bytea)")
    for table in reversed(_TABLES):
        op.drop_table(table)
