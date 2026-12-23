"""Sessões guardadas no banco e trilha da conta, alcançadas só por funções.

Revisão: 0010
Anterior: 0009

A tabela guarda fatos, e não a etapa em que a pessoa está: `session_step` a calcula a cada leitura. Uma
coluna "pronta" poderia continuar assim depois de um desligamento. Diagramas em docs/SESSIONS.md.

Ordem das travas, a mesma do aceite de convites: pessoa, vínculos, empresas e, por último, sessões.
"""

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

_API = "bling_ai_api"
_ACTIONS = "'session.opened', 'session.company_chosen', 'session.closed', 'session.all_closed', 'session.revoked'"

# --- funções internas, que nenhum papel da aplicação pode chamar --------------------------------

_RECORD = """
CREATE FUNCTION record_account_event(p_user uuid, p_action text, p_outcome text, p_session uuid, p_correlation uuid)
RETURNS void LANGUAGE sql SET search_path = '' AS $$
    INSERT INTO public.account_events (user_id, action, outcome, session_id, correlation_id)
    VALUES (p_user, p_action, p_outcome, p_session, p_correlation)
$$
"""

# A única regra sobre o que uma sessão permite. 'idle' só circula entre as funções: a inatividade
# venceu, mas o encerramento ainda não foi gravado. As etapas de e-mail e de segundo fator entram aqui.
_STEP = """
CREATE FUNCTION session_step(p_session public.sessions, p_idle integer, p_seller_idle integer) RETURNS text
LANGUAGE plpgsql SET search_path = '' AS $$
DECLARE
    moment timestamptz := clock_timestamp();
    current_role_name text;
BEGIN
    IF p_session.id IS NULL THEN
        RETURN 'none';
    ELSIF p_session.ended_at IS NOT NULL THEN
        RETURN CASE p_session.end_reason WHEN 'idle' THEN 'expired' ELSE 'ended' END;
    ELSIF p_session.expires_at <= moment THEN
        RETURN 'expired';
    ELSIF NOT EXISTS (SELECT FROM public.users u WHERE u.id = p_session.user_id AND u.deactivated_at IS NULL) THEN
        RETURN 'ended';
    END IF;
    IF p_session.company_id IS NOT NULL THEN
        -- O gatilho já encerra estas sessões. Conferir de novo cobre o dia em que ele falhar.
        SELECT m.role INTO current_role_name FROM public.company_memberships m
            JOIN public.companies c ON c.id = m.company_id
            WHERE m.company_id = p_session.company_id AND m.user_id = p_session.user_id
              AND m.deactivated_at IS NULL AND c.deactivated_at IS NULL;
        IF current_role_name IS NULL THEN
            RETURN 'ended';
        END IF;
    END IF;
    -- 60 minutos é o teto, mesmo que quem chama peça mais ou não informe nada.
    IF p_session.last_activity_at + interval '1 minute'
        * least(CASE current_role_name WHEN 'seller' THEN p_seller_idle ELSE p_idle END, 60) <= moment THEN
        RETURN 'idle';
    END IF;
    RETURN CASE WHEN p_session.company_id IS NULL THEN 'company' ELSE 'ready' END;
END $$
"""

# Com pessoa e empresa, inclui as sessões que ainda não escolheram empresa: elas também são de antes da
# mudança, e poderiam escolher aquela empresa depois de uma recontratação.
_CHOSEN = """
    s.ended_at IS NULL AND s.expires_at > clock_timestamp()
    AND (p_user IS NOT NULL OR p_company IS NOT NULL)
    AND (p_user IS NULL OR s.user_id = p_user)
    AND (p_company IS NULL OR s.company_id = p_company OR (p_user IS NOT NULL AND s.company_id IS NULL))
"""
_END = f"""
CREATE FUNCTION end_sessions(p_user uuid, p_company uuid, p_reason text, p_correlation uuid) RETURNS integer
LANGUAGE plpgsql SET search_path = '' AS $$
DECLARE
    total integer;
BEGIN
    -- Sempre na mesma ordem: dois encerramentos das mesmas sessões não se travam.
    PERFORM FROM public.sessions s WHERE {_CHOSEN} ORDER BY s.id FOR UPDATE;
    WITH closed AS (
        UPDATE public.sessions s SET ended_at = clock_timestamp(), end_reason = p_reason WHERE {_CHOSEN}
        RETURNING s.id, s.user_id
    ), recorded AS (
        INSERT INTO public.account_events (user_id, action, outcome, session_id, correlation_id)
        SELECT c.user_id, 'session.revoked', 'succeeded', c.id, p_correlation FROM closed c
        WHERE p_reason = 'access_changed'
    )
    SELECT count(*) INTO total FROM closed;
    RETURN total;
END $$
"""  # noqa: S608 (só constantes daqui)

# SECURITY DEFINER: quem muda um vínculo não tem nenhuma permissão nas sessões. Roda na transação da
# mudança: ou as duas coisas ficam gravadas, ou nenhuma.
_REVOKE = """
CREATE FUNCTION revoke_sessions() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    correlation uuid := coalesce(nullif(current_setting('app.correlation_id', true), '')::uuid, gen_random_uuid());
BEGIN
    IF TG_TABLE_NAME = 'users' THEN
        PERFORM public.end_sessions(OLD.id, NULL, 'access_changed', correlation);
    ELSIF TG_TABLE_NAME = 'companies' THEN
        PERFORM public.end_sessions(NULL, OLD.id, 'access_changed', correlation);
    ELSE
        PERFORM public.end_sessions(OLD.user_id, OLD.company_id, 'access_changed', correlation);
    END IF;
    RETURN NULL;
END $$
"""

_SWITCHED = "(OLD.deactivated_at IS NULL) <> (NEW.deactivated_at IS NULL)"
# Gatilhos da mesma tabela disparam em ordem alfabética. Estes vêm depois de keep_an_owner, que trava a
# empresa: assim, as sessões continuam sendo a última trava.
_TRIGGERS = {
    "users": f"""CREATE TRIGGER revoke_sessions AFTER UPDATE OF deactivated_at ON users FOR EACH ROW
        WHEN ({_SWITCHED}) EXECUTE FUNCTION revoke_sessions()""",
    "companies": f"""CREATE TRIGGER revoke_sessions AFTER UPDATE OF deactivated_at ON companies FOR EACH ROW
        WHEN ({_SWITCHED}) EXECUTE FUNCTION revoke_sessions()""",
    "company_memberships": f"""CREATE TRIGGER revoke_sessions AFTER UPDATE OF role, deactivated_at
        ON company_memberships FOR EACH ROW
        WHEN (OLD.role <> NEW.role OR {_SWITCHED}) EXECUTE FUNCTION revoke_sessions()""",
}

# --- funções que a API pode chamar --------------------------------------------------------------

# Exige o hash da senha que a aplicação conferiu: só o identificador de alguém não abre nada.
_OPEN = """
CREATE FUNCTION open_session(p_email text, p_verified_hash text, p_renewed_hash text, p_token bytea,
                             p_hours integer, p_correlation uuid) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    person uuid;
    available uuid[];
    chosen uuid;
    moment timestamptz;
    created uuid;
BEGIN
    -- Limpeza sem agendador: cada login leva até 100 sessões vencidas há mais de um dia.
    DELETE FROM public.sessions s WHERE s.id IN (
        SELECT o.id FROM public.sessions o WHERE o.expires_at < clock_timestamp() - interval '24 hours'
        LIMIT 100 FOR UPDATE SKIP LOCKED);

    -- Daqui em diante, ninguém bloqueia a pessoa nem muda os vínculos dela até a sessão existir. Quem
    -- mudar depois já encontra a sessão e a encerra.
    PERFORM FROM public.users u WHERE u.email = p_email FOR SHARE;
    SELECT u.id INTO person FROM public.users u JOIN public.user_credentials c ON c.user_id = u.id
        WHERE u.email = p_email AND u.deactivated_at IS NULL AND c.password_hash = p_verified_hash;
    IF person IS NULL THEN
        RETURN NULL;
    END IF;
    PERFORM FROM public.company_memberships m WHERE m.user_id = person ORDER BY m.company_id FOR SHARE;
    PERFORM FROM public.companies c WHERE c.id IN (
        SELECT m.company_id FROM public.company_memberships m WHERE m.user_id = person) ORDER BY c.id FOR SHARE;
    available := ARRAY(
        SELECT m.company_id FROM public.company_memberships m JOIN public.companies c ON c.id = m.company_id
        WHERE m.user_id = person AND m.deactivated_at IS NULL AND c.deactivated_at IS NULL);
    -- Com uma só empresa, não há o que escolher.
    chosen := CASE WHEN cardinality(available) = 1 THEN available[1] END;

    moment := clock_timestamp();
    INSERT INTO public.sessions (token_hash, user_id, company_id, created_at, expires_at, last_activity_at,
                                 password_confirmed_at)
        VALUES (p_token, person, chosen, moment, moment + p_hours * interval '1 hour', moment, moment)
        RETURNING id INTO created;
    PERFORM public.clear_attempts('sign_in', p_email);
    -- A mesma senha, com o custo de cálculo atual.
    UPDATE public.user_credentials c SET password_hash = p_renewed_hash, updated_at = now()
        WHERE c.user_id = person AND c.password_hash = p_verified_hash AND p_renewed_hash IS NOT NULL;
    PERFORM public.record_account_event(person, 'session.opened', 'succeeded', created, p_correlation);
    RETURN CASE WHEN chosen IS NULL THEN 'company' ELSE 'ready' END;
END $$
"""

# Chamada em cada requisição. Só grava ao vencer a inatividade ou uma vez por minuto de uso.
_READ = """
CREATE FUNCTION read_session(p_token bytea, p_activity boolean, p_idle integer, p_seller_idle integer)
RETURNS TABLE (step text, session_id uuid, user_id uuid, company_id uuid, expires_at timestamptz,
               confirmed_seconds integer)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
#variable_conflict use_column
DECLARE
    known public.sessions;
    moment timestamptz;
    overtaken boolean := false;
BEGIN
    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_token;
    step := public.session_step(known, p_idle, p_seller_idle);
    moment := clock_timestamp();
    IF step = 'idle' THEN
        UPDATE public.sessions s SET ended_at = moment, end_reason = 'idle'
            WHERE s.id = known.id AND s.ended_at IS NULL AND s.last_activity_at = known.last_activity_at;
        overtaken := NOT FOUND;
        step := 'expired';
    ELSIF p_activity AND step IN ('company', 'ready') AND known.last_activity_at <= moment - interval '1 minute' THEN
        UPDATE public.sessions s
            SET last_activity_at = greatest(s.last_activity_at, least(moment, s.expires_at))
            WHERE s.id = known.id AND s.ended_at IS NULL AND s.token_hash = p_token;
        overtaken := NOT FOUND;
    END IF;
    IF overtaken THEN
        -- Outra requisição gravou antes: vale o que ela deixou, e não o que foi lido acima.
        RETURN QUERY SELECT * FROM public.read_session(p_token, p_activity, p_idle, p_seller_idle);
        RETURN;
    END IF;
    IF step IN ('company', 'ready') THEN
        session_id := known.id;
        user_id := known.user_id;
        company_id := known.company_id;
        expires_at := known.expires_at;
        confirmed_seconds := extract(epoch FROM moment - known.password_confirmed_at);
    END IF;
    RETURN NEXT;
END $$
"""

# A única que recebe uma empresa vinda do navegador. Empresa alheia, desativada e inexistente têm a
# mesma resposta. O código muda na mesma linha: o antigo deixa de existir, e o prazo total não recomeça.
_CHOOSE = """
CREATE FUNCTION choose_company(p_token bytea, p_new_token bytea, p_company uuid, p_idle integer,
                               p_seller_idle integer, p_correlation uuid) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    known public.sessions;
    current_step text;
BEGIN
    IF p_new_token IS NULL OR p_new_token = p_token THEN
        RAISE EXCEPTION 'O código da sessão precisa mudar.' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_token;
    PERFORM FROM public.users u WHERE u.id = known.user_id FOR SHARE;
    PERFORM FROM public.company_memberships m
        WHERE m.company_id = p_company AND m.user_id = known.user_id FOR SHARE;
    PERFORM FROM public.companies c WHERE c.id = p_company FOR SHARE;
    -- Só agora a própria sessão. Se outra requisição trocou o código, ele não é mais encontrado.
    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_token FOR UPDATE;
    current_step := public.session_step(known, p_idle, p_seller_idle);
    IF current_step NOT IN ('company', 'ready') THEN
        RETURN CASE current_step WHEN 'idle' THEN 'expired' ELSE current_step END;
    END IF;
    IF NOT EXISTS (
        SELECT FROM public.company_memberships m JOIN public.companies c ON c.id = m.company_id
        WHERE m.company_id = p_company AND m.user_id = known.user_id
          AND m.deactivated_at IS NULL AND c.deactivated_at IS NULL) THEN
        PERFORM public.record_account_event(
            known.user_id, 'session.company_chosen', 'denied', known.id, p_correlation);
        RETURN 'refused';
    END IF;
    UPDATE public.sessions s SET company_id = p_company, token_hash = p_new_token,
        last_activity_at = greatest(s.last_activity_at, least(clock_timestamp(), s.expires_at))
        WHERE s.id = known.id RETURNING * INTO known;
    PERFORM public.record_account_event(
        known.user_id, 'session.company_chosen', 'succeeded', known.id, p_correlation);
    RETURN public.session_step(known, p_idle, p_seller_idle);
END $$
"""

_CLOSE = """
CREATE FUNCTION close_session(p_token bytea, p_correlation uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    known public.sessions;
BEGIN
    UPDATE public.sessions s SET ended_at = clock_timestamp(), end_reason = 'signed_out'
        WHERE s.token_hash = p_token AND s.ended_at IS NULL RETURNING * INTO known;
    IF NOT FOUND THEN
        RETURN false;
    END IF;
    PERFORM public.record_account_event(known.user_id, 'session.closed', 'succeeded', known.id, p_correlation);
    RETURN true;
END $$
"""

# Só quem tem uma sessão aberta encerra as da própria conta. A pessoa é travada antes: um login em
# andamento termina primeiro e também é encerrado, ou começa depois.
_CLOSE_ALL = """
CREATE FUNCTION close_all_sessions(p_token bytea, p_idle integer, p_seller_idle integer, p_correlation uuid)
RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    known public.sessions;
    total integer;
BEGIN
    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_token;
    PERFORM FROM public.users u WHERE u.id = known.user_id FOR NO KEY UPDATE;
    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_token;
    IF public.session_step(known, p_idle, p_seller_idle) NOT IN ('company', 'ready') THEN
        RETURN 0;
    END IF;
    total := public.end_sessions(known.user_id, NULL, 'all_signed_out', p_correlation);
    PERFORM public.record_account_event(known.user_id, 'session.all_closed', 'succeeded', known.id, p_correlation);
    RETURN total;
END $$
"""

_INTERNAL = {
    "record_account_event(uuid, text, text, uuid, uuid)": _RECORD,
    "session_step(sessions, integer, integer)": _STEP,
    "end_sessions(uuid, uuid, text, uuid)": _END,
    "revoke_sessions()": _REVOKE,
}
_CALLABLE = {
    "open_session(text, text, text, bytea, integer, uuid)": _OPEN,
    "read_session(bytea, boolean, integer, integer)": _READ,
    "choose_company(bytea, bytea, uuid, integer, integer, uuid)": _CHOOSE,
    "close_session(bytea, uuid)": _CLOSE,
    "close_all_sessions(bytea, integer, integer, uuid)": _CLOSE_ALL,
}


def _create_tables() -> None:
    op.create_table(
        "sessions",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("token_hash", sa.LargeBinary(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_activity_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("password_confirmed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("end_reason", sa.String(length=20), nullable=True),
        sa.CheckConstraint("octet_length(token_hash) = 32", name=op.f("ck_sessions_token_is_hashed")),
        sa.CheckConstraint(
            "expires_at > created_at AND expires_at <= created_at + interval '12 hours'",
            name=op.f("ck_sessions_expires_soon"),
        ),
        sa.CheckConstraint(
            "last_activity_at >= created_at AND last_activity_at <= expires_at",
            name=op.f("ck_sessions_activity_within_lifetime"),
        ),
        sa.CheckConstraint("password_confirmed_at >= created_at", name=op.f("ck_sessions_confirmed_after_opening")),
        sa.CheckConstraint("(ended_at IS NULL) = (end_reason IS NULL)", name=op.f("ck_sessions_ended_with_reason")),
        sa.CheckConstraint(
            "end_reason::text IN ('signed_out', 'all_signed_out', 'access_changed', 'idle')",
            name=op.f("ck_sessions_end_reason_known"),
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_sessions_users"), ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["company_id", "user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            name=op.f("fk_sessions_company_memberships"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sessions")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_sessions_token_hash")),
    )
    op.create_index("ix_sessions_open_by_user", "sessions", ["user_id"], postgresql_where=sa.text("ended_at IS NULL"))
    op.create_index(op.f("ix_sessions_expires_at"), "sessions", ["expires_at"])
    op.create_table(
        "account_events",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("action", sa.String(length=40), nullable=False),
        sa.Column("outcome", sa.String(length=16), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=True),
        sa.Column("correlation_id", sa.Uuid(), nullable=False),
        sa.Column("recorded_by", sa.String(length=63), server_default=sa.text("session_user"), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(f"action::text IN ({_ACTIONS})", name=op.f("ck_account_events_action_known")),
        sa.CheckConstraint(
            "outcome::text IN ('succeeded', 'denied', 'failed')", name=op.f("ck_account_events_outcome_known")
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_account_events_users"), ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_account_events")),
    )
    op.create_index(op.f("ix_account_events_user_id_occurred_at"), "account_events", ["user_id", "occurred_at"])


def upgrade() -> None:
    _create_tables()
    op.execute(
        "CREATE TRIGGER append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON account_events "
        "FOR EACH STATEMENT EXECUTE FUNCTION refuse_change()"
    )
    # Sem nenhuma regra de propósito: se um dia alguém conceder leitura à API, ela verá zero linhas.
    for table in ("sessions", "account_events"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    for statement in (*_INTERNAL.values(), *_CALLABLE.values(), *_TRIGGERS.values()):
        op.execute(statement)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {', '.join((*_INTERNAL, *_CALLABLE))} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {', '.join(_CALLABLE)} TO {_API}")


def downgrade() -> None:
    op.execute("LOCK TABLE sessions, account_events IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT FROM account_events)")):
        raise RuntimeError("Há registros na trilha da conta: a reversão os apagaria. Veja docs/DATABASE.md.")
    for table in _TRIGGERS:
        op.execute(f"DROP TRIGGER revoke_sessions ON {table}")
    op.execute(f"DROP FUNCTION {', '.join((*_CALLABLE, *_INTERNAL))}")
    op.drop_table("account_events")
    op.drop_table("sessions")
