"""Sair vale mesmo durante uma troca de código, e uma sessão vencida não é registrada como saída.

Revisão: 0011
Anterior: 0010

Na 0010, quem saía com o código que outra aba tinha acabado de trocar não encerrava nada, e a sessão
continuava aberta. Agora a sessão guarda os últimos códigos trocados, que por dois minutos servem só
para sair. Eles não entram em `read_session` nem em `choose_company`.

As outras correções: sair de uma sessão vencida dizia que ela estava aberta; sair de todas contava as
paradas; o prazo não era conferido depois de esperar uma trava; e duas requisições simultâneas gravavam
a mesma atividade. Motivos e alternativas em docs/SESSIONS.md.
"""

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects import postgresql

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

_API = "bling_ai_api"
# Bem mais que o tempo de uma requisição em andamento, e pouco para quem tiver copiado um código antigo.
_IN_FLIGHT = "interval '2 minutes'"

# --- funções internas ---------------------------------------------------------------------------

# Separada de session_step para valer também depois de um desligamento, quando a etapa já é 'ended'.
_IS_IDLE = """
CREATE FUNCTION session_is_idle(p_session public.sessions, p_idle integer, p_seller_idle integer) RETURNS boolean
LANGUAGE plpgsql SET search_path = '' AS $$
DECLARE
    current_role_name text;
BEGIN
    SELECT m.role INTO current_role_name FROM public.company_memberships m
        WHERE m.company_id = p_session.company_id AND m.user_id = p_session.user_id;
    -- 60 minutos é o teto, mesmo que quem chama peça mais ou não informe nada.
    RETURN p_session.last_activity_at + interval '1 minute'
        * least(CASE current_role_name WHEN 'seller' THEN p_seller_idle ELSE p_idle END, 60) <= clock_timestamp();
END $$
"""

_STEP = """
CREATE OR REPLACE FUNCTION session_step(p_session public.sessions, p_idle integer, p_seller_idle integer) RETURNS text
LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
    IF p_session.id IS NULL THEN
        RETURN 'none';
    ELSIF p_session.ended_at IS NOT NULL THEN
        RETURN CASE p_session.end_reason WHEN 'idle' THEN 'expired' ELSE 'ended' END;
    ELSIF p_session.expires_at <= clock_timestamp() THEN
        RETURN 'expired';
    ELSIF NOT EXISTS (SELECT FROM public.users u WHERE u.id = p_session.user_id AND u.deactivated_at IS NULL) THEN
        RETURN 'ended';
    -- O gatilho já encerra estas sessões. Conferir de novo cobre o dia em que ele falhar.
    ELSIF p_session.company_id IS NOT NULL AND NOT EXISTS (
        SELECT FROM public.company_memberships m JOIN public.companies c ON c.id = m.company_id
        WHERE m.company_id = p_session.company_id AND m.user_id = p_session.user_id
          AND m.deactivated_at IS NULL AND c.deactivated_at IS NULL) THEN
        RETURN 'ended';
    ELSIF public.session_is_idle(p_session, p_idle, p_seller_idle) THEN
        RETURN 'idle';
    END IF;
    RETURN CASE WHEN p_session.company_id IS NULL THEN 'company' ELSE 'ready' END;
END $$
"""

# O único lugar que aceita um código já trocado, e só devolve a sessão a encerrar.
_TO_LEAVE = f"""
CREATE FUNCTION session_to_leave(p_token bytea) RETURNS uuid LANGUAGE sql SET search_path = '' AS $$
    SELECT s.id FROM public.sessions s WHERE s.token_hash = p_token
    UNION ALL
    SELECT s.id FROM public.sessions s
        WHERE s.retired_token_hashes @> ARRAY[p_token] AND s.rotated_at > clock_timestamp() - {_IN_FLIGHT}
    LIMIT 1
$$
"""  # noqa: S608 (só constantes daqui)

# Com pessoa e empresa, inclui as sessões sem empresa: elas também são de antes da mudança.
_CHOSEN = """
    s.ended_at IS NULL AND s.expires_at > clock_timestamp()
    AND (p_user IS NOT NULL OR p_company IS NOT NULL)
    AND (p_user IS NULL OR s.user_id = p_user)
    AND (p_company IS NULL OR s.company_id = p_company OR (p_user IS NOT NULL AND s.company_id IS NULL))
"""
# Uma sessão parada além do limite já estava vencida: é fechada como 'idle', sem contar e sem registro.
_END = f"""
CREATE FUNCTION end_sessions(p_user uuid, p_company uuid, p_reason text, p_idle integer, p_seller_idle integer,
                             p_correlation uuid) RETURNS integer
LANGUAGE plpgsql SET search_path = '' AS $$
DECLARE
    total integer;
BEGIN
    -- Sempre na mesma ordem: dois encerramentos das mesmas sessões não se travam.
    PERFORM FROM public.sessions s WHERE {_CHOSEN} ORDER BY s.id FOR UPDATE;
    WITH closed AS (
        UPDATE public.sessions s SET ended_at = clock_timestamp(),
            end_reason = CASE WHEN public.session_is_idle(s, p_idle, p_seller_idle) THEN 'idle' ELSE p_reason END
        WHERE {_CHOSEN} RETURNING s.id, s.user_id, s.end_reason
    ), recorded AS (
        INSERT INTO public.account_events (user_id, action, outcome, session_id, correlation_id)
        SELECT c.user_id, 'session.revoked', 'succeeded', c.id, p_correlation FROM closed c
        WHERE c.end_reason = 'access_changed'
    )
    SELECT count(*) INTO total FROM closed c WHERE c.end_reason <> 'idle';
    RETURN total;
END $$
"""  # noqa: S608 (só constantes daqui)

# O gatilho não conhece os limites configurados na aplicação: sem eles, vale o teto de 60 minutos.
_REVOKE = """
CREATE OR REPLACE FUNCTION revoke_sessions() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    correlation uuid := coalesce(nullif(current_setting('app.correlation_id', true), '')::uuid, gen_random_uuid());
BEGIN
    IF TG_TABLE_NAME = 'users' THEN
        PERFORM public.end_sessions(OLD.id, NULL, 'access_changed', NULL, NULL, correlation);
    ELSIF TG_TABLE_NAME = 'companies' THEN
        PERFORM public.end_sessions(NULL, OLD.id, 'access_changed', NULL, NULL, correlation);
    ELSE
        PERFORM public.end_sessions(OLD.user_id, OLD.company_id, 'access_changed', NULL, NULL, correlation);
    END IF;
    RETURN NULL;
END $$
"""

# --- funções que a API pode chamar --------------------------------------------------------------

# Como na 0010, com duas diferenças: a atividade só é gravada se ninguém a gravou desde a leitura, e a
# etapa é calculada de novo depois da gravação, que pode ter esperado uma trava.
_READ = """
CREATE OR REPLACE FUNCTION read_session(p_token bytea, p_activity boolean, p_idle integer, p_seller_idle integer)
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
        UPDATE public.sessions s SET last_activity_at = least(moment, s.expires_at)
            WHERE s.id = known.id AND s.ended_at IS NULL AND s.token_hash = p_token
              AND s.last_activity_at = known.last_activity_at
            RETURNING * INTO known;
        overtaken := NOT FOUND;
        step := public.session_step(known, p_idle, p_seller_idle);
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

# Como na 0010, guardando o código que sai. Uma troca logo depois de outra mantém os anteriores, porque a
# saída pode ter partido antes das duas. No máximo cinco, para o campo não crescer sem limite.
_CHOOSE = f"""
CREATE OR REPLACE FUNCTION choose_company(p_token bytea, p_new_token bytea, p_company uuid, p_idle integer,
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
    UPDATE public.sessions s SET company_id = p_company, token_hash = p_new_token, rotated_at = clock_timestamp(),
        retired_token_hashes = CASE WHEN s.rotated_at > clock_timestamp() - {_IN_FLIGHT}
            THEN s.retired_token_hashes[greatest(cardinality(s.retired_token_hashes) - 3, 1):] || s.token_hash
            ELSE ARRAY[s.token_hash] END,
        last_activity_at = greatest(s.last_activity_at, least(clock_timestamp(), s.expires_at))
        WHERE s.id = known.id RETURNING * INTO known;
    PERFORM public.record_account_event(
        known.user_id, 'session.company_chosen', 'succeeded', known.id, p_correlation);
    RETURN public.session_step(known, p_idle, p_seller_idle);
END $$
"""  # noqa: S608 (só constantes daqui)

# Encontra a sessão antes de esperar a trava, e depois segue o identificador: uma troca de código no meio
# não a esconde. Só uma sessão que ainda valia vira 'closed' e entra na trilha.
_CLOSE = """
CREATE FUNCTION close_session(p_token bytea, p_idle integer, p_seller_idle integer, p_correlation uuid) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    leaving uuid := public.session_to_leave(p_token);
    known public.sessions;
    found_step text;
BEGIN
    SELECT * INTO known FROM public.sessions s WHERE s.id = leaving FOR UPDATE;
    found_step := public.session_step(known, p_idle, p_seller_idle);
    IF found_step IN ('none', 'expired') OR known.ended_at IS NOT NULL THEN
        RETURN found_step;
    END IF;
    -- 'ended' aqui é um acesso que acabou sem o gatilho encerrar a sessão.
    UPDATE public.sessions s SET ended_at = clock_timestamp(), end_reason =
        CASE found_step WHEN 'idle' THEN 'idle' WHEN 'ended' THEN 'access_changed' ELSE 'signed_out' END
        WHERE s.id = known.id;
    IF found_step IN ('idle', 'ended') THEN
        RETURN CASE found_step WHEN 'idle' THEN 'expired' ELSE 'ended' END;
    END IF;
    PERFORM public.record_account_event(known.user_id, 'session.closed', 'succeeded', known.id, p_correlation);
    RETURN 'closed';
END $$
"""

# Só quem tem uma sessão aberta encerra as da própria conta. A pessoa é travada antes: um login em
# andamento termina primeiro e também é encerrado, ou começa depois.
_CLOSE_ALL = """
CREATE FUNCTION close_all_sessions(p_token bytea, p_idle integer, p_seller_idle integer, p_correlation uuid,
                                   OUT step text, OUT total integer)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    leaving uuid := public.session_to_leave(p_token);
    known public.sessions;
BEGIN
    PERFORM FROM public.users u WHERE u.id = (SELECT s.user_id FROM public.sessions s WHERE s.id = leaving)
        FOR NO KEY UPDATE;
    SELECT * INTO known FROM public.sessions s WHERE s.id = leaving;
    step := public.session_step(known, p_idle, p_seller_idle);
    total := 0;
    IF step NOT IN ('company', 'ready') THEN
        step := CASE step WHEN 'idle' THEN 'expired' ELSE step END;
        RETURN;
    END IF;
    total := public.end_sessions(known.user_id, NULL, 'all_signed_out', p_idle, p_seller_idle, p_correlation);
    PERFORM public.record_account_event(known.user_id, 'session.all_closed', 'succeeded', known.id, p_correlation);
END $$
"""

_REPLACED = _STEP, _REVOKE, _READ, _CHOOSE
_OLD_SIGNATURES = "end_sessions(uuid, uuid, text, uuid)", "close_session(bytea, uuid)"
_INTERNAL = {
    "session_is_idle(sessions, integer, integer)": _IS_IDLE,
    "session_to_leave(bytea)": _TO_LEAVE,
    "end_sessions(uuid, uuid, text, integer, integer, uuid)": _END,
}
_CALLABLE = {
    "close_session(bytea, integer, integer, uuid)": _CLOSE,
    "close_all_sessions(bytea, integer, integer, uuid)": _CLOSE_ALL,
}


def _create(functions: dict[str, str], *, callable_by_api: bool) -> None:
    for statement in functions.values():
        op.execute(statement)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {', '.join(functions)} FROM PUBLIC")
    if callable_by_api:
        op.execute(f"GRANT EXECUTE ON FUNCTION {', '.join(functions)} TO {_API}")


def upgrade() -> None:
    op.add_column(
        "sessions",
        sa.Column(
            "retired_token_hashes",
            postgresql.ARRAY(sa.LargeBinary()),
            server_default=sa.text("'{}'::bytea[]"),
            nullable=False,
        ),
    )
    op.add_column("sessions", sa.Column("rotated_at", sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint(
        op.f("ck_sessions_few_retired_tokens"), "sessions", "cardinality(retired_token_hashes) <= 5"
    )
    op.create_check_constraint(
        op.f("ck_sessions_rotated_with_retired"),
        "sessions",
        "(rotated_at IS NULL) = (cardinality(retired_token_hashes) = 0)",
    )
    op.create_index("ix_sessions_retired_tokens", "sessions", ["retired_token_hashes"], postgresql_using="gin")
    op.execute(f"DROP FUNCTION {', '.join(_OLD_SIGNATURES)}, close_all_sessions(bytea, integer, integer, uuid)")
    _create(_INTERNAL, callable_by_api=False)
    for statement in _REPLACED:
        op.execute(statement)
    _create(_CALLABLE, callable_by_api=True)


def downgrade() -> None:
    previous = context.script.get_revision(down_revision).module
    op.execute(f"DROP FUNCTION {', '.join((*_CALLABLE, 'end_sessions(uuid, uuid, text, integer, integer, uuid)'))}")
    for statement in (previous._STEP, previous._REVOKE, previous._READ, previous._CHOOSE):
        op.execute(statement.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION"))
    op.execute("DROP FUNCTION session_to_leave(bytea), session_is_idle(sessions, integer, integer)")
    internal = {name: previous._INTERNAL[name] for name in previous._INTERNAL if name.startswith("end_sessions")}
    allowed = {name: previous._CALLABLE[name] for name in previous._CALLABLE if name.startswith("close_")}
    _create(internal, callable_by_api=False)
    _create(allowed, callable_by_api=True)
    op.drop_index("ix_sessions_retired_tokens", "sessions")
    op.drop_constraint(op.f("ck_sessions_rotated_with_retired"), "sessions", type_="check")
    op.drop_constraint(op.f("ck_sessions_few_retired_tokens"), "sessions", type_="check")
    op.drop_column("sessions", "rotated_at")
    op.drop_column("sessions", "retired_token_hashes")
