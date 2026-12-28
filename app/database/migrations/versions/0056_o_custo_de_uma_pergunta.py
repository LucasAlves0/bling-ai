"""O limite por pergunta soma as tentativas dela, e um uso que não fecha com a reserva fica à vista (D11-02 e D11-03).

Revisão: 0056
Anterior: 0055

- `origin_id` era a resposta, e cada tentativa é outra resposta: o limite por pergunta recomeçava do zero. Agora é a
  **pergunta**, e `attempt_id` diz de qual tentativa foi a chamada. O `id` continua sendo o de cada chamada.
- `mismatch` marca o que não fecha: uma estimativa acima da reserva, que é guardada inteira, ou uma contagem impossível,
  que não vale e deixa a reserva no lugar.
- Acertar passa pela mesma trava de reservar. Uma reserva nunca soma um gasto que está mudando.
"""

import sqlalchemy as sa
from alembic import context, op

revision = "0056"
down_revision = "0055"
branch_labels = None
depends_on = None

_API = "bling_ai_api"
_RESERVE = "reserve_ai_usage(uuid, text, uuid, uuid, text, text, text, boolean, bigint, integer)"
_SETTLE = "settle_ai_usage(uuid, text, bigint, integer, integer, integer, boolean)"

# Sem o prazo de 30 dias: tentar de novo uma pergunta antiga não devolve o limite dela.
_ASKED = """
    SELECT coalesce(sum(u.counted), 0) INTO asked FROM public.ai_usage u
        WHERE u.company_id = company AND u.user_id = person AND u.origin_id = p_origin;
"""

_SETTLES = """
CREATE FUNCTION settle_ai_usage(p_id uuid, p_state text, p_cost bigint, p_input integer, p_output integer,
    p_cached integer, p_inconsistent boolean)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE company uuid := public.actor_company();
BEGIN
    -- A trava de `reserve_ai_usage`. Quem reserva em seguida já soma o que foi gasto de verdade.
    PERFORM 1 FROM public.assistant_settings s WHERE s.company_id = company FOR UPDATE;
    UPDATE public.ai_usage u SET state = p_state, cost = p_cost, input_tokens = p_input, output_tokens = p_output,
            cached_tokens = p_cached, ended_at = clock_timestamp(),
            mismatch = CASE WHEN p_inconsistent THEN 'inconsistent' WHEN p_cost > u.reserved THEN 'over_reserve' END
        WHERE u.id = p_id AND u.company_id = company AND u.user_id = public.actor_person()
          AND (u.state = 'reserved' OR u.state = 'unknown' AND p_state = 'settled');
    RETURN FOUND;
END $$
"""


def _reserves() -> str:
    text = context.script.get_revision("0044").module._RESERVES
    for old, new in (
        ("p_origin uuid, p_provider", "p_origin uuid, p_attempt uuid, p_provider"),
        ("SELECT coalesce(sum(u.counted) FILTER (WHERE u.origin_id = p_origin), 0),\n           ", "SELECT "),
        ("INTO asked, mine, day", "INTO mine, day"),
        ("    IF calls >= rule", f"{_ASKED.lstrip(chr(10))}    IF calls >= rule"),
        ("feature, origin_id, provider", "feature, origin_id, attempt_id, provider"),
        ("p_feature, p_origin, p_provider", "p_feature, p_origin, p_attempt, p_provider"),
    ):
        if text.count(old) != 1:
            raise RuntimeError("A função publicada não é a esperada.")
        text = text.replace(old, new)
    return text


def upgrade() -> None:
    before = context.script.get_revision("0044").module
    op.add_column("ai_usage", sa.Column("attempt_id", sa.Uuid(), nullable=True))
    op.add_column("ai_usage", sa.Column("mismatch", sa.String(20), nullable=True))
    # O que já existe aponta para a resposta. A pergunta dela só é conhecida enquanto a conversa existir.
    op.execute("UPDATE ai_usage SET attempt_id = origin_id")
    op.execute(
        "UPDATE ai_usage u SET origin_id = a.question_id FROM chat_answers a"
        " WHERE a.id = u.attempt_id AND a.company_id = u.company_id AND a.user_id = u.user_id"
    )
    op.alter_column("ai_usage", "attempt_id", nullable=False)
    op.create_check_constraint(
        op.f("ck_ai_usage_mismatch_known"),
        "ai_usage",
        "mismatch::text IN ('over_reserve', 'inconsistent')",
    )
    op.create_index("ix_ai_usage_question", "ai_usage", ["company_id", "origin_id"])
    op.execute(f"DROP FUNCTION {before._RESERVE}, {before._SETTLE}")
    for function in (_reserves(), _SETTLES):
        op.execute(function)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {_RESERVE}, {_SETTLE} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {_RESERVE}, {_SETTLE} TO {_API}")


def downgrade() -> None:
    before = context.script.get_revision("0044").module
    op.execute(f"DROP FUNCTION {_RESERVE}, {_SETTLE}")
    op.drop_index("ix_ai_usage_question", "ai_usage")
    op.drop_constraint(op.f("ck_ai_usage_mismatch_known"), "ai_usage", type_="check")
    op.execute("UPDATE ai_usage SET origin_id = attempt_id")
    op.drop_column("ai_usage", "mismatch")
    op.drop_column("ai_usage", "attempt_id")
    for function in (before._RESERVES, before._SETTLES):
        op.execute(function)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {before._RESERVE}, {before._SETTLE} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {before._RESERVE}, {before._SETTLE} TO {_API}")
