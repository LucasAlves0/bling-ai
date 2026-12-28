"""Quanto a empresa aceita gastar com IA e o que cada chamada custou. Desenho em docs/ASSISTANT.md.

Revisão: 0044
Anterior: 0043

- Os limites ficam ao lado da aprovação dos modelos. **Sem os cinco, o assistente não liga**, nem pelo banco.
- `ai_usage` tem uma linha por chamada, nunca com texto. A reserva entra antes da chamada, pelo pior caso, e só depois
  vira o custo estimado. Uma chamada sem fim conhecido continua valendo a reserva inteira.
- Quem soma e decide é `reserve_ai_usage`, com a linha da empresa travada: 50 pedidos juntos são somados um por um.
- Os valores são bilionésimos de dólar, inteiros. Só o proprietário lê o consumo.
"""

import sqlalchemy as sa
from alembic import context, op

revision = "0044"
down_revision = "0043"
branch_labels = None
depends_on = None

_API, _WORKER = "bling_ai_api", "bling_ai_worker"
_LIMITS = ("question_limit", "person_day_limit", "company_day_limit", "company_month_limit", "person_minute_calls")
_SAVE = "save_assistant_settings(integer, boolean, boolean, text[], bigint, bigint, bigint, bigint, smallint)"
_RESERVE = "reserve_ai_usage(uuid, text, uuid, text, text, text, boolean, bigint, integer)"
_SETTLE = "settle_ai_usage(uuid, text, bigint, integer, integer, integer)"
_EXPIRE = "expire_ai_usage()"

# O motivo da recusa, ou NULL se a chamada pode ser feita. O mesmo identificador nunca reserva duas vezes.
_RESERVES = """
CREATE FUNCTION reserve_ai_usage(p_id uuid, p_feature text, p_origin uuid, p_provider text, p_model text,
    p_price text, p_simulated boolean, p_amount bigint, p_seconds integer)
RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    company uuid := public.actor_company();
    person uuid := public.actor_person();
    rule public.assistant_settings%ROWTYPE;
    asked bigint; mine bigint; day bigint; month bigint; calls bigint;
    moment timestamptz;
BEGIN
    IF person IS NULL OR p_amount IS NULL OR p_amount <= 0 OR p_seconds IS NULL
            OR p_seconds NOT BETWEEN 1 AND 600 THEN
        RAISE EXCEPTION 'Reserva inválida.' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    SELECT * INTO rule FROM public.assistant_settings s WHERE s.company_id = company FOR UPDATE;
    IF NOT FOUND OR NOT rule.enabled OR p_model <> ALL (rule.models) THEN
        RETURN 'off';
    END IF;
    moment := clock_timestamp();  -- depois de esperar a vez
    SELECT coalesce(sum(u.counted) FILTER (WHERE u.origin_id = p_origin), 0),
           coalesce(sum(u.counted) FILTER (WHERE u.user_id = person AND u.created_at > moment - interval '1 day'), 0),
           coalesce(sum(u.counted) FILTER (WHERE u.created_at > moment - interval '1 day'), 0),
           coalesce(sum(u.counted), 0),
           count(*) FILTER (WHERE u.user_id = person AND u.created_at > moment - interval '1 minute')
        INTO asked, mine, day, month, calls
        FROM public.ai_usage u WHERE u.company_id = company AND u.created_at > moment - interval '30 days';
    IF calls >= rule.person_minute_calls THEN RETURN 'rate'; END IF;
    IF asked + p_amount > rule.question_limit THEN RETURN 'question'; END IF;
    IF mine + p_amount > rule.person_day_limit THEN RETURN 'person_day'; END IF;
    IF day + p_amount > rule.company_day_limit THEN RETURN 'company_day'; END IF;
    IF month + p_amount > rule.company_month_limit THEN RETURN 'company_month'; END IF;
    INSERT INTO public.ai_usage (id, company_id, user_id, feature, origin_id, provider, model, price_version,
            simulated, state, reserved, created_at, expires_at)
        VALUES (p_id, company, person, p_feature, p_origin, p_provider, p_model, p_price,
            p_simulated, 'reserved', p_amount, moment, moment + make_interval(secs => p_seconds));
    RETURN NULL;
END $$
"""

# Repetir não muda nada: só o que está reservado, ou sem fim conhecido, ainda pode ser acertado.
_SETTLES = """
CREATE FUNCTION settle_ai_usage(p_id uuid, p_state text, p_cost bigint, p_input integer, p_output integer,
    p_cached integer)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
    UPDATE public.ai_usage u SET state = p_state, cost = p_cost, input_tokens = p_input, output_tokens = p_output,
            cached_tokens = p_cached, ended_at = clock_timestamp()
        WHERE u.id = p_id AND u.company_id = public.actor_company() AND u.user_id = public.actor_person()
          AND (u.state = 'reserved' OR u.state = 'unknown' AND p_state = 'settled');
    RETURN FOUND;
END $$
"""

_EXPIRES = """
CREATE FUNCTION expire_ai_usage() RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE v_lost integer;
BEGIN
    UPDATE public.ai_usage u SET state = 'unknown', ended_at = clock_timestamp()
        WHERE u.state = 'reserved' AND u.expires_at < clock_timestamp();
    GET DIAGNOSTICS v_lost = ROW_COUNT;
    RETURN v_lost;
END $$
"""


_PARAMETERS = """p_models text[],
    p_question bigint, p_person_day bigint, p_day bigint, p_month bigint, p_minute smallint)"""
_VALUES = """p_models, 1, clock_timestamp(),
            p_question, p_person_day, p_day, p_month, p_minute WHERE"""
_CHANGES = """changed_at = clock_timestamp(),
                question_limit = p_question, person_day_limit = p_person_day, company_day_limit = p_day,
                company_month_limit = p_month, person_minute_calls = p_minute
"""


def _saves() -> str:
    text = context.script.get_revision("0043").module._SAVE
    for old, new in (
        ("p_models text[])", _PARAMETERS),
        ("version, changed_at)", f"version, changed_at,\n            {', '.join(_LIMITS)})"),
        ("p_models, 1, clock_timestamp() WHERE", _VALUES),
        ("changed_at = clock_timestamp()\n", _CHANGES),
    ):
        if text.count(old) != 1:
            raise RuntimeError("A função publicada não é a esperada.")
        text = text.replace(old, new)
    return text


def upgrade() -> None:
    before = context.script.get_revision("0043").module
    op.execute("UPDATE assistant_settings SET enabled = false")  # sem limites, ninguém fica ligado
    for name in _LIMITS:
        kind = sa.SmallInteger() if name == "person_minute_calls" else sa.BigInteger()
        op.add_column("assistant_settings", sa.Column(name, kind, nullable=True))
    for name, rule in {
        "limits_together": f"num_nulls({', '.join(_LIMITS)}) IN (0, 5)",
        "limits_in_order": "question_limit > 0 AND person_day_limit >= question_limit"
        " AND company_day_limit >= person_day_limit AND company_month_limit >= company_day_limit"
        " AND person_minute_calls BETWEEN 1 AND 60",
        "on_needs_limits": "NOT enabled OR company_month_limit IS NOT NULL",
    }.items():
        op.create_check_constraint(op.f(f"ck_assistant_settings_{name}"), "assistant_settings", rule)
    op.execute(f"DROP FUNCTION {before._NAME}")
    op.execute(_saves())

    counted = "CASE state WHEN 'settled' THEN cost WHEN 'released' THEN 0 ELSE reserved END"
    op.create_table(
        "ai_usage",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("feature", sa.String(20), nullable=False),
        # A resposta que pediu a chamada. Sem chave estrangeira: apagar uma conversa não apaga o que ela gastou.
        sa.Column("origin_id", sa.Uuid(), nullable=False),
        sa.Column("provider", sa.String(40), nullable=False),
        sa.Column("model", sa.String(60), nullable=False),
        sa.Column("price_version", sa.String(40), nullable=False),
        sa.Column("simulated", sa.Boolean(), nullable=False),
        sa.Column("state", sa.String(20), nullable=False),
        sa.Column("reserved", sa.BigInteger(), nullable=False),
        sa.Column("cost", sa.BigInteger(), nullable=True),
        sa.Column("counted", sa.BigInteger(), sa.Computed(counted, persisted=True), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("cached_tokens", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "feature::text IN ('conversation', 'temporary', 'question')", name=op.f("ck_ai_usage_feature_known")
        ),
        sa.CheckConstraint(
            "state::text IN ('reserved', 'settled', 'released', 'unknown')", name=op.f("ck_ai_usage_state_known")
        ),
        sa.CheckConstraint("reserved > 0", name=op.f("ck_ai_usage_reserved_positive")),
        sa.CheckConstraint("(state = 'settled') = (cost IS NOT NULL)", name=op.f("ck_ai_usage_cost_when_settled")),
        sa.CheckConstraint("cost >= 0", name=op.f("ck_ai_usage_cost_not_negative")),
        sa.CheckConstraint("(state = 'reserved') = (ended_at IS NULL)", name=op.f("ck_ai_usage_ended_when_over")),
        sa.CheckConstraint(
            "input_tokens >= 0 AND output_tokens >= 0 AND cached_tokens >= 0",
            name=op.f("ck_ai_usage_tokens_not_negative"),
        ),
        sa.ForeignKeyConstraint(
            ["company_id", "user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            name=op.f("fk_ai_usage_user_id"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ai_usage")),
    )
    op.create_index("ix_ai_usage_period", "ai_usage", ["company_id", "created_at"])
    op.create_index("ix_ai_usage_open", "ai_usage", ["expires_at"], postgresql_where=sa.text("state = 'reserved'"))
    for function in (_RESERVES, _SETTLES, _EXPIRES):
        op.execute(function)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {_SAVE}, {_RESERVE}, {_SETTLE}, {_EXPIRE} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {_SAVE}, {_RESERVE}, {_SETTLE} TO {_API}")
    op.execute(f"GRANT EXECUTE ON FUNCTION {_EXPIRE} TO {_WORKER}")
    op.execute("ALTER TABLE ai_usage ENABLE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY for_the_owner ON ai_usage FOR SELECT TO {_API}"
        " USING (company_id = (SELECT actor_company()) AND (SELECT actor_role()) = 'owner')"
    )
    op.execute(f"GRANT SELECT ON ai_usage TO {_API}")


def downgrade() -> None:
    before = context.script.get_revision("0043").module
    op.execute(f"DROP FUNCTION {_SAVE}, {_RESERVE}, {_SETTLE}, {_EXPIRE}")
    op.drop_table("ai_usage")
    for name in ("on_needs_limits", "limits_in_order", "limits_together"):
        op.drop_constraint(op.f(f"ck_assistant_settings_{name}"), "assistant_settings", type_="check")
    for name in _LIMITS:
        op.drop_column("assistant_settings", name)
    op.execute(before._SAVE)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {before._NAME} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {before._NAME} TO {_API}")
