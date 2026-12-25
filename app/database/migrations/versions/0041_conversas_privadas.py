"""Conversas privadas, perguntas e o estado de cada resposta. Desenho em docs/ASSISTANT.md.

Revisão: 0041
Anterior: 0040

- `conversations`, `chat_questions` e `chat_answers`: cada linha é de uma pessoa, em uma empresa. As duas entram em
  toda chave, e o banco só mostra as da própria pessoa. Nenhum perfil lê as dos outros, nem o proprietário.
- Uma resposta que terminou não muda mais: só a avaliação da pessoa pode ser escrita depois.
- Só uma resposta por conversa pode estar sendo gerada. O índice decide, e não quem chegou primeiro no código.
- Apagar uma conversa apaga as perguntas e as respostas na mesma transação. Não há lixeira.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0041"
down_revision = "0040"
branch_labels = None
depends_on = None

_API = "bling_ai_api"
_TABLES = ("conversations", "chat_questions", "chat_answers")
_NOW = sa.text("now()")
_STATES = "'running', 'done', 'stopped', 'failed', 'interrupted'"

# Quem está agindo, só se ainda tiver acesso à empresa.
_PERSON = """
CREATE FUNCTION actor_person() RETURNS uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT CASE WHEN public.actor_company() IS NOT NULL
        THEN nullif(current_setting('app.user_id', true), '')::uuid END
$$
"""

# Sem acentos nem maiúsculas: quem procura "maquina" acha "Máquina".
_FOLD = r"""
CREATE FUNCTION chat_fold(p_text text) RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE SET search_path = '' AS $$
    SELECT regexp_replace(lower(normalize(p_text, NFKD)), '[\u0300-\u036f]', '', 'g')
$$
"""

_FINAL = """
CREATE FUNCTION chat_answer_is_final() RETURNS trigger
LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
    IF OLD.state <> 'running' AND to_jsonb(NEW) - 'rating' IS DISTINCT FROM to_jsonb(OLD) - 'rating' THEN
        RAISE EXCEPTION 'Uma resposta que terminou não muda.' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$
"""


def _id() -> sa.Column:
    return sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False)


def _owned(parent: str | None = None, column: str | None = None) -> tuple:
    """A pessoa e a empresa, e a linha de cima sempre com as duas: o banco recusa um cruzamento."""
    columns = (sa.Column("company_id", sa.Uuid(), nullable=False), sa.Column("user_id", sa.Uuid(), nullable=False))
    if parent is None:
        return columns
    return (*columns, sa.Column(column, sa.Uuid(), nullable=False))


def _under(table: str, parent: str, column: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["company_id", "user_id", column],
        [f"{parent}.company_id", f"{parent}.user_id", f"{parent}.id"],
        name=op.f(f"fk_{table}_{parent}"),
        ondelete="CASCADE",
    )


def upgrade() -> None:
    op.create_table(
        "conversations",
        _id(),
        *_owned(),
        sa.Column("request_key", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(80), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=_NOW, nullable=False),
        sa.Column("last_at", sa.DateTime(timezone=True), server_default=_NOW, nullable=False),
        sa.Column("pinned_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("btrim(title) <> ''", name=op.f("ck_conversations_title_filled")),
        sa.CheckConstraint(
            "pinned_at IS NULL OR archived_at IS NULL", name=op.f("ck_conversations_pinned_or_archived")
        ),
        sa.ForeignKeyConstraint(
            ["company_id", "user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            name=op.f("fk_conversations_user_id"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_conversations")),
        sa.UniqueConstraint("company_id", "user_id", "id", name=op.f("uq_conversations_owner")),
        sa.UniqueConstraint("company_id", "user_id", "request_key", name=op.f("uq_conversations_request")),
    )
    op.create_index("ix_conversations_recent", "conversations", ["company_id", "user_id", "last_at", "id"])
    op.create_table(
        "chat_questions",
        _id(),
        *_owned("conversations", "conversation_id"),
        sa.Column("request_key", sa.Uuid(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("asked_at", sa.DateTime(timezone=True), server_default=_NOW, nullable=False),
        sa.CheckConstraint("length(body) BETWEEN 1 AND 1000", name=op.f("ck_chat_questions_body_bounded")),
        sa.CheckConstraint("number > 0", name=op.f("ck_chat_questions_number_positive")),
        _under("chat_questions", "conversations", "conversation_id"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_chat_questions")),
        sa.UniqueConstraint("company_id", "user_id", "id", name=op.f("uq_chat_questions_owner")),
        sa.UniqueConstraint("conversation_id", "number", name=op.f("uq_chat_questions_number")),
        sa.UniqueConstraint("conversation_id", "request_key", name=op.f("uq_chat_questions_request")),
    )
    op.create_table(
        "chat_answers",
        _id(),
        *_owned("chat_questions", "question_id"),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("attempt", sa.SmallInteger(), nullable=False),
        sa.Column("state", sa.String(20), nullable=False),
        sa.Column("kind", sa.String(20), nullable=True),
        sa.Column("body", sa.Text(), nullable=True),
        sa.Column("detail", postgresql.JSONB(), nullable=True),
        sa.Column("needs", sa.String(40), nullable=True),
        sa.Column("units", postgresql.ARRAY(sa.Uuid()), nullable=True),
        sa.Column("failure", sa.String(40), nullable=True),
        sa.Column("rating", sa.SmallInteger(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deadline_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(f"state::text IN ({_STATES})", name=op.f("ck_chat_answers_state_known")),
        sa.CheckConstraint("(state = 'done') = (body IS NOT NULL)", name=op.f("ck_chat_answers_only_whole_is_kept")),
        sa.CheckConstraint("(state = 'done') = (kind IS NOT NULL)", name=op.f("ck_chat_answers_kind_when_done")),
        sa.CheckConstraint("(state = 'running') = (ended_at IS NULL)", name=op.f("ck_chat_answers_ended_when_over")),
        sa.CheckConstraint("(state = 'failed') = (failure IS NOT NULL)", name=op.f("ck_chat_answers_failure_said")),
        sa.CheckConstraint("units IS NULL OR needs IS NOT NULL", name=op.f("ck_chat_answers_units_need_permission")),
        sa.CheckConstraint("length(body) <= 20000", name=op.f("ck_chat_answers_body_bounded")),
        sa.CheckConstraint(
            "jsonb_typeof(detail) = 'object' AND octet_length(detail::text) <= 8000",
            name=op.f("ck_chat_answers_detail_bounded"),
        ),
        sa.CheckConstraint("rating IN (-1, 1)", name=op.f("ck_chat_answers_rating_known")),
        sa.CheckConstraint("attempt > 0", name=op.f("ck_chat_answers_attempt_positive")),
        _under("chat_answers", "chat_questions", "question_id"),
        _under("chat_answers", "conversations", "conversation_id"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_chat_answers")),
        sa.UniqueConstraint("question_id", "attempt", name=op.f("uq_chat_answers_attempt")),
    )
    op.create_index(
        "uq_chat_answers_running",
        "chat_answers",
        ["conversation_id"],
        unique=True,
        postgresql_where=sa.text("state = 'running'"),
    )
    for function, name in ((_PERSON, "actor_person()"), (_FOLD, "chat_fold(text)"), (_FINAL, "chat_answer_is_final()")):
        op.execute(function)
        op.execute(f"REVOKE ALL ON FUNCTION {name} FROM PUBLIC")
        if "RETURNS trigger" not in function:
            op.execute(f"GRANT EXECUTE ON FUNCTION {name} TO {_API}")
    op.execute(
        "CREATE TRIGGER answer_is_final BEFORE UPDATE ON chat_answers"
        " FOR EACH ROW EXECUTE FUNCTION chat_answer_is_final()"
    )
    own = "company_id = (SELECT actor_company()) AND user_id = (SELECT actor_person())"
    for table in _TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY own ON {table} FOR ALL TO {_API} USING ({own}) WITH CHECK ({own})")
        op.execute(f"GRANT SELECT, INSERT ON {table} TO {_API}")
    op.execute(f"GRANT DELETE, UPDATE (title, last_at, pinned_at, archived_at) ON conversations TO {_API}")
    changes = "state, kind, body, detail, needs, units, failure, rating, ended_at"
    op.execute(f"GRANT UPDATE ({changes}) ON chat_answers TO {_API}")


def downgrade() -> None:
    for table in reversed(_TABLES):
        op.drop_table(table)
    for name in ("chat_answer_is_final()", "chat_fold(text)", "actor_person()"):
        op.execute(f"DROP FUNCTION {name}")
