"""Desligar o assistente, ou retirar um modelo, vale para o que já estava em andamento, mesmo que ele volte (D11-01).

Revisão: 0055
Anterior: 0054

Uma pergunta que esperava o modelo só via a situação de agora. Desligado e religado nesse meio tempo, o assistente
parecia nunca ter parado, e a pergunta antiga seguia.

`switch_epoch` conta quantas vezes ele foi desligado, e `model_epochs`, quantas vezes cada modelo foi retirado. Cada
pergunta guarda os números do começo. Quem conta é um gatilho, para nenhum caminho gravar sem contar.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0055"
down_revision = "0054"
branch_labels = None
depends_on = None

_COUNTS = """
CREATE FUNCTION count_assistant_withdrawals() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
    -- Os números só andam para a frente, qualquer que seja o valor que alguém tente gravar.
    NEW.switch_epoch := OLD.switch_epoch + CASE WHEN OLD.enabled AND NOT NEW.enabled THEN 1 ELSE 0 END;
    SELECT OLD.model_epochs || coalesce(jsonb_object_agg(gone, coalesce((OLD.model_epochs ->> gone)::integer, 0) + 1),
            '{}'::jsonb)
        INTO NEW.model_epochs
        FROM (SELECT unnest(OLD.models) EXCEPT SELECT unnest(NEW.models)) AS withdrawn(gone);
    RETURN NEW;
END $$
"""


def upgrade() -> None:
    op.add_column("assistant_settings", sa.Column("switch_epoch", sa.Integer(), server_default="0", nullable=False))
    op.add_column(
        "assistant_settings",
        sa.Column("model_epochs", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
    )
    op.execute(_COUNTS)
    op.execute("REVOKE EXECUTE ON FUNCTION count_assistant_withdrawals() FROM PUBLIC")
    op.execute(
        "CREATE TRIGGER count_withdrawals BEFORE UPDATE ON assistant_settings"
        " FOR EACH ROW EXECUTE FUNCTION count_assistant_withdrawals()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER count_withdrawals ON assistant_settings")
    op.execute("DROP FUNCTION count_assistant_withdrawals()")
    for name in ("model_epochs", "switch_epoch"):
        op.drop_column("assistant_settings", name)
