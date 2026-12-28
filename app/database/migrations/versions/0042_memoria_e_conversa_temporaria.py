"""Memória que a pessoa controla, conversa temporária e o prazo de guarda. Desenho em docs/ASSISTANT.md.

Revisão: 0042
Anterior: 0041

- `chat_memory`: se a pessoa ligou a memória, nesta empresa. Sem linha, desligada.
- `chat_memories`: o que ela mandou guardar. Só ela lê, e nada entra aqui sem um gesto dela.
- `chat_temporary_runs`: a resposta de uma conversa temporária, só enquanto é escrita. Nenhum texto: serve para o
  limite, o prazo e a parada, e some no fim.
- `expire_conversations`: apaga conversas paradas há mais de N dias. O worker executa, sem poder ler nenhuma.
"""

import sqlalchemy as sa
from alembic import op

revision = "0042"
down_revision = "0041"
branch_labels = None
depends_on = None

_API, _WORKER = "bling_ai_api", "bling_ai_worker"
_TABLES = ("chat_memory", "chat_memories", "chat_temporary_runs")
_NOW = sa.text("now()")

# Em lotes: uma empresa com muitas conversas não segura as outras. Repetir não apaga nada a mais.
_EXPIRE = """
CREATE FUNCTION expire_conversations(p_days integer, p_batch integer) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE v_gone integer;
BEGIN
    IF p_days IS NULL OR p_days < 30 OR p_batch IS NULL OR p_batch NOT BETWEEN 1 AND 1000 THEN
        RAISE EXCEPTION 'Prazo fora do permitido.' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    WITH old AS (
        SELECT c.id FROM public.conversations c
         WHERE c.last_at < pg_catalog.now() - pg_catalog.make_interval(days => p_days)
         ORDER BY c.last_at LIMIT p_batch FOR UPDATE SKIP LOCKED
    )
    DELETE FROM public.conversations c USING old WHERE c.id = old.id;
    GET DIAGNOSTICS v_gone = ROW_COUNT;
    RETURN v_gone;
END $$
"""


def _member(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["company_id", "user_id"],
        ["company_memberships.company_id", "company_memberships.user_id"],
        name=op.f(f"fk_{table}_user_id"),
        ondelete="CASCADE",
    )


def _owner() -> tuple[sa.Column, sa.Column]:
    return sa.Column("company_id", sa.Uuid(), nullable=False), sa.Column("user_id", sa.Uuid(), nullable=False)


def upgrade() -> None:
    op.create_table(
        "chat_memory",
        *_owner(),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("changed_at", sa.DateTime(timezone=True), server_default=_NOW, nullable=False),
        _member("chat_memory"),
        sa.PrimaryKeyConstraint("company_id", "user_id", name=op.f("pk_chat_memory")),
    )
    op.create_table(
        "chat_memories",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        *_owner(),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("origin", sa.String(20), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=_NOW, nullable=False),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("length(body) BETWEEN 3 AND 200", name=op.f("ck_chat_memories_body_bounded")),
        sa.CheckConstraint("origin::text IN ('settings', 'conversation')", name=op.f("ck_chat_memories_origin_known")),
        sa.CheckConstraint(
            "conversation_id IS NULL OR origin = 'conversation'", name=op.f("ck_chat_memories_origin_matches")
        ),
        _member("chat_memories"),
        # Apagar a conversa não apaga o que a pessoa mandou lembrar: só o caminho até ela.
        sa.ForeignKeyConstraint(
            ["company_id", "user_id", "conversation_id"],
            ["conversations.company_id", "conversations.user_id", "conversations.id"],
            name=op.f("fk_chat_memories_conversations"),
            ondelete="SET NULL (conversation_id)",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_chat_memories")),
        sa.UniqueConstraint("company_id", "user_id", "body", name=op.f("uq_chat_memories_body")),
    )
    op.create_index("ix_chat_memories_conversation_id", "chat_memories", ["conversation_id"])
    op.create_table(
        "chat_temporary_runs",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        *_owner(),
        sa.Column("stopped", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("deadline_at", sa.DateTime(timezone=True), nullable=False),
        _member("chat_temporary_runs"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_chat_temporary_runs")),
    )
    op.create_index("ix_chat_temporary_runs_owner", "chat_temporary_runs", ["company_id", "user_id"])
    op.create_index("ix_conversations_last_at", "conversations", ["last_at"])
    own = "company_id = (SELECT actor_company()) AND user_id = (SELECT actor_person())"
    for table in _TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY own ON {table} FOR ALL TO {_API} USING ({own}) WITH CHECK ({own})")
        op.execute(f"GRANT SELECT, INSERT, DELETE ON {table} TO {_API}")
    op.execute(f"GRANT UPDATE (enabled, changed_at) ON chat_memory TO {_API}")
    op.execute(f"GRANT UPDATE (body, changed_at) ON chat_memories TO {_API}")
    op.execute(f"GRANT UPDATE (stopped) ON chat_temporary_runs TO {_API}")
    op.execute(_EXPIRE)
    op.execute("REVOKE ALL ON FUNCTION expire_conversations(integer, integer) FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION expire_conversations(integer, integer) TO {_WORKER}")


def downgrade() -> None:
    op.execute("DROP FUNCTION expire_conversations(integer, integer)")
    op.drop_index("ix_conversations_last_at", table_name="conversations")
    for table in reversed(_TABLES):
        op.drop_table(table)
