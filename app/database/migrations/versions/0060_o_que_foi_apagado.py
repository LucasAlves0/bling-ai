"""O que foi apagado, para um backup antigo não trazer de volta (Issue 146, DT-27).

Revisão: 0060
Anterior: 0059

`erasures` guarda o mínimo: o tipo, o identificador sorteado do que foi apagado e quando. Nenhum texto, pessoa ou
empresa. Quem escreve são gatilhos, na mesma transação da exclusão: vale igual para a que a pessoa pede, para a do prazo
e para a de uma empresa ou conta. A API e o worker não leem nem alteram a tabela; ela serve a `ops/quarantine.py`.

- Corrigir uma lembrança também apaga o texto anterior: o backup antigo traria a versão que a pessoa retirou.
- Os arquivos ficam de fora: nenhum backup os copia.
- A linha `journal` identifica o diário. Um backup de antes dele tem outro, e então não se sabe o que faltaria apagar.
"""

import sqlalchemy as sa
from alembic import context, op

revision = "0060"
down_revision = "0059"
branch_labels = None
depends_on = None

# Em uma exclusão, NEW é nulo, e vale o relógio. Em uma correção, vale a data dela, que fica também na lembrança.
_NOTE = """
CREATE FUNCTION note_erasure() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
    INSERT INTO public.erasures (kind, target, erased_at) VALUES (TG_ARGV[0], OLD.id,
            coalesce((pg_catalog.to_jsonb(NEW) ->> 'changed_at')::timestamptz, pg_catalog.clock_timestamp()))
        ON CONFLICT (kind, target) DO UPDATE SET erased_at = greatest(public.erasures.erased_at, excluded.erased_at);
    RETURN NULL;
END $$
"""


def upgrade() -> None:
    op.create_table(
        "erasures",
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("target", sa.Uuid(), nullable=False),
        context.script.get_revision("0023").module._moment("erased_at", nullable=False),
        sa.CheckConstraint("kind::text IN ('journal', 'conversation', 'memory')", name=op.f("ck_erasures_kind_known")),
        sa.PrimaryKeyConstraint("kind", "target", name=op.f("pk_erasures")),
    )
    op.execute("ALTER TABLE erasures ENABLE ROW LEVEL SECURITY")
    op.execute("INSERT INTO erasures VALUES ('journal', gen_random_uuid(), clock_timestamp())")
    op.execute(_NOTE)
    op.execute("REVOKE EXECUTE ON FUNCTION note_erasure() FROM PUBLIC")
    for table, kind in (("conversations", "conversation"), ("chat_memories", "memory")):
        op.execute(
            f"CREATE TRIGGER note_erasure AFTER DELETE ON {table} FOR EACH ROW EXECUTE FUNCTION note_erasure('{kind}')"
        )
    op.execute(
        "CREATE TRIGGER note_correction AFTER UPDATE OF body ON chat_memories "
        "FOR EACH ROW WHEN (OLD.body IS DISTINCT FROM NEW.body) EXECUTE FUNCTION note_erasure('memory')"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER note_correction ON chat_memories")
    for table in ("chat_memories", "conversations"):
        op.execute(f"DROP TRIGGER note_erasure ON {table}")
    op.execute("DROP FUNCTION note_erasure()")
    op.drop_table("erasures")
