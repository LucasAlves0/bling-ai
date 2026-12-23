"""Fila de tarefas e registro das tarefas concluídas.

Revisão: 0002
Anterior: 0001
"""

from pathlib import Path

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

# Cópia do schema.sql do Procrastinate 3.12.0 (licença MIT). Uma migração publicada não pode mudar,
# e o arquivo do pacote muda a cada versão. Ao atualizar a biblioteca, crie uma nova revisão com os
# arquivos de procrastinate/sql/migrations; um teste acusa quando isso for necessário.
_SCHEMA = Path(__file__).parents[1] / "sql" / "procrastinate_3.12.0.sql"


def upgrade() -> None:
    op.create_table(
        "task_results",
        sa.Column("task", sa.String(length=128), nullable=False),
        sa.Column("key", sa.String(length=200), nullable=False),
        sa.Column(
            "result", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("task", "key", name=op.f("pk_task_results")),
    )
    # Em um esquema próprio, a fila não se mistura às tabelas do projeto nem à geração de migrações.
    op.execute("CREATE SCHEMA fila")
    op.execute("SET LOCAL search_path TO fila")
    # Pela conexão do psycopg: são vários comandos, com % literais que o SQLAlchemy interpretaria.
    op.get_bind().connection.driver_connection.execute(_SCHEMA.read_text(encoding="utf-8"))
    op.execute("SET LOCAL search_path TO public")


def downgrade() -> None:
    # As chaves de task_results impedem repetir um efeito, e uma tarefa com falha ainda pode ser
    # corrigida: apagar qualquer uma perde informação. O bloqueio vem antes da pergunta.
    op.execute("LOCK TABLE task_results, fila.procrastinate_jobs IN ACCESS EXCLUSIVE MODE")
    used = "SELECT EXISTS (SELECT FROM task_results) OR EXISTS (SELECT FROM fila.procrastinate_jobs)"
    if op.get_bind().scalar(sa.text(used)):
        raise RuntimeError("Há tarefas ou resultados no banco: a reversão os apagaria. Veja docs/DATABASE.md.")
    op.execute("DROP SCHEMA fila CASCADE")
    op.drop_table("task_results")
