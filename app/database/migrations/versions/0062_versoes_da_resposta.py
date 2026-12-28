"""Qual versão de uma resposta a pessoa escolheu ver (Issue 197).

Revisão: 0062
Anterior: 0061

Só acrescenta. As versões já existem: são as tentativas de `chat_answers`, que não mudam depois de prontas. A escolha
fica na pergunta. Nula, vale a última que terminou.
"""

import sqlalchemy as sa
from alembic import op

revision = "0062"
down_revision = "0061"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("chat_questions", sa.Column("shown_attempt", sa.SmallInteger(), nullable=True))
    op.create_check_constraint(op.f("ck_chat_questions_shown_positive"), "chat_questions", "shown_attempt > 0")
    op.execute("GRANT UPDATE (shown_attempt) ON chat_questions TO bling_ai_api")


def downgrade() -> None:
    op.execute("REVOKE UPDATE (shown_attempt) ON chat_questions FROM bling_ai_api")
    op.drop_constraint(op.f("ck_chat_questions_shown_positive"), "chat_questions")
    op.drop_column("chat_questions", "shown_attempt")
