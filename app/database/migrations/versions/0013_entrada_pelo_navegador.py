"""Entrada pelo navegador: tentativas de senha, troca de sessão e conferência pela conexão com o Bling.

Revisão: 0013
Anterior: 0012

Tentativas: começar uma conferência passa a ser diferente de errar. A reserva limita os pedidos
simultâneos e vence sozinha; só uma recusa comprovada aumenta a espera e a contagem da credencial. Antes,
uma queda do banco no meio do login contava como senha errada.

Entrar encerra, na mesma transação, a sessão que aquele navegador já tinha. A sessão lida diz também o
perfil, e a conexão com o Bling confere pelo identificador a sessão que a começou, porque o retorno chega
sem o cookie. Motivos e limites em docs/AUTHENTICATION.md.
"""

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects import postgresql

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None

_API = "bling_ai_api"
# Muito acima do cálculo da senha, e curto para uma queda não atrapalhar a pessoa.
_RESERVED = "interval '30 seconds'"

# --- tentativas, sem acesso para a API ----------------------------------------------------------

# Até a terceira recusa, algumas conferências podem correr juntas; depois, uma por vez. As em andamento
# contam como se fossem falhar: sem isso, mil pedidos simultâneos seriam mil palpites sem espera.
_RESERVE = f"""
CREATE FUNCTION reserve_password(p_purpose text, p_email text, OUT wait_seconds integer, OUT started_at timestamptz)
LANGUAGE plpgsql SET search_path = '' AS $$
DECLARE
    subject bytea := sha256(convert_to(p_email, 'UTF8'));
    moment timestamptz := clock_timestamp();
    known public.password_attempts;
    running timestamptz[];
BEGIN
    -- Existe para qualquer e-mail: a resposta não pode dizer se há uma conta. Recusas de mais de um dia
    -- não contam. O conflito também trava a linha.
    INSERT INTO public.password_attempts AS a (purpose, email_hash, failures, last_attempt_at)
        VALUES (p_purpose, subject, 0, moment)
        ON CONFLICT (purpose, email_hash) DO UPDATE SET failures =
            CASE WHEN a.last_attempt_at < moment - interval '24 hours' THEN 0 ELSE a.failures END
        RETURNING * INTO known;
    moment := clock_timestamp();
    running := ARRAY(SELECT r FROM unnest(known.reserved_at) AS r WHERE r > moment - {_RESERVED} ORDER BY r);
    IF known.blocked_until > moment THEN
        wait_seconds := ceil(extract(epoch FROM known.blocked_until - moment));
    ELSIF cardinality(running) > 0 AND known.failures + cardinality(running) >= 3 THEN
        wait_seconds := 2;  -- outra conferência está terminando
    ELSE
        wait_seconds := 0;
        started_at := moment;
        UPDATE public.password_attempts a SET reserved_at = running || moment, last_attempt_at = moment
            WHERE a.purpose = p_purpose AND a.email_hash = subject;
    END IF;
    -- Limpeza sem agendador, e sem esperar ninguém: duas entradas ao mesmo tempo não se travam.
    DELETE FROM public.password_attempts a WHERE (a.purpose, a.email_hash) IN (
        SELECT o.purpose, o.email_hash FROM public.password_attempts o
        WHERE o.last_attempt_at < moment - interval '24 hours' AND (o.purpose, o.email_hash) <> (p_purpose, subject)
        LIMIT 100 FOR UPDATE SKIP LOCKED);
END $$
"""  # noqa: S608 (só constantes daqui)

_CLEAR = """
CREATE FUNCTION clear_password_refusals(p_user uuid, p_email text) RETURNS void
LANGUAGE sql SET search_path = '' AS $$
    DELETE FROM public.password_attempts a
        WHERE a.purpose IN ('sign_in', 'reauthentication') AND a.email_hash = sha256(convert_to(p_email, 'UTF8'));
    UPDATE public.user_credentials c SET consecutive_refusals = 0
        WHERE c.user_id = p_user AND c.consecutive_refusals > 0
$$
"""

# --- tentativas, chamadas pela API --------------------------------------------------------------

_BEGIN_SIGN_IN = """
CREATE OR REPLACE FUNCTION begin_sign_in(p_email text)
RETURNS TABLE (wait_seconds integer, password_hash text, started_at timestamptz)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
    SELECT r.wait_seconds, r.started_at INTO wait_seconds, started_at
        FROM public.reserve_password('sign_in', p_email) AS r;
    IF wait_seconds = 0 THEN
        SELECT c.password_hash INTO password_hash FROM public.user_credentials c
            JOIN public.users u ON u.id = c.user_id WHERE u.email = p_email AND u.deactivated_at IS NULL;
    END IF;
    RETURN NEXT;
END $$
"""

# A pessoa sai da sessão, e não do que o navegador informar. Contagem separada da do login: quem erra de
# propósito na página de entrada não impede quem já está dentro de confirmar a própria senha.
_BEGIN_REAUTHENTICATION = """
CREATE FUNCTION begin_reauthentication(p_token bytea, p_idle integer, p_seller_idle integer, OUT step text,
                                       OUT wait_seconds integer, OUT email text, OUT password_hash text,
                                       OUT started_at timestamptz)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    known public.sessions;
BEGIN
    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_token;
    step := public.session_step(known, p_idle, p_seller_idle);
    IF step NOT IN ('company', 'ready') THEN
        step := CASE step WHEN 'idle' THEN 'expired' ELSE step END;
        RETURN;
    END IF;
    SELECT u.email INTO email FROM public.users u WHERE u.id = known.user_id;
    SELECT r.wait_seconds, r.started_at INTO wait_seconds, started_at
        FROM public.reserve_password('reauthentication', email) AS r;
    IF wait_seconds = 0 THEN
        SELECT c.password_hash INTO password_hash FROM public.user_credentials c WHERE c.user_id = known.user_id;
    END IF;
END $$
"""

# Só depois daqui a resposta pode dizer que a senha está errada. Se o banco cair antes, a pessoa recebe um
# erro temporário, e nada foi contado contra ela.
_REFUSE = """
CREATE FUNCTION refuse_password(p_purpose text, p_email text, p_started_at timestamptz, p_correlation uuid,
                                OUT wait_seconds integer, OUT limit_reached boolean)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    subject bytea := sha256(convert_to(p_email, 'UTF8'));
    moment timestamptz;
    total integer;
    person uuid;
    refusals integer;
BEGIN
    IF p_purpose NOT IN ('sign_in', 'reauthentication') THEN
        RAISE EXCEPTION 'Uso desconhecido da senha.' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    INSERT INTO public.password_attempts AS a (purpose, email_hash, failures, last_attempt_at)
        VALUES (p_purpose, subject, 1, clock_timestamp())
        ON CONFLICT (purpose, email_hash) DO UPDATE SET failures = a.failures + 1 RETURNING a.failures INTO total;
    moment := clock_timestamp();
    wait_seconds := CASE WHEN total >= 3 THEN least(900, 15 * power(2, least(total, 12) - 3)) ELSE 0 END;
    UPDATE public.password_attempts a SET last_attempt_at = moment,
        reserved_at = array_remove(a.reserved_at, p_started_at),
        blocked_until = CASE WHEN wait_seconds > 0 THEN moment + wait_seconds * interval '1 second' END
        WHERE a.purpose = p_purpose AND a.email_hash = subject;

    -- A contagem da credencial não vence com o tempo. Ainda não desativa nada: sem recuperação de senha,
    -- um proprietário único ficaria trancado para fora.
    SELECT u.id INTO person FROM public.users u WHERE u.email = p_email;
    UPDATE public.user_credentials c SET consecutive_refusals = c.consecutive_refusals + 1
        WHERE c.user_id = person RETURNING c.consecutive_refusals INTO refusals;
    IF person IS NOT NULL THEN
        PERFORM public.record_account_event(person, 'session.opened', 'denied', NULL, p_correlation);
    END IF;
    limit_reached := coalesce(refusals >= 100, false);
END $$
"""

_FINISH_SIGN_IN = """
CREATE OR REPLACE FUNCTION finish_sign_in(p_email text, p_verified_hash text, p_renewed_hash text) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    person uuid;
BEGIN
    SELECT u.id INTO person FROM public.users u JOIN public.user_credentials c ON c.user_id = u.id
        WHERE u.email = p_email AND u.deactivated_at IS NULL AND c.password_hash = p_verified_hash;
    IF person IS NOT NULL THEN
        PERFORM public.clear_password_refusals(person, p_email);
        -- A mesma senha, com o custo de cálculo atual.
        UPDATE public.user_credentials c SET password_hash = p_renewed_hash, updated_at = now()
            WHERE c.user_id = person AND c.password_hash = p_verified_hash AND p_renewed_hash IS NOT NULL;
    END IF;
    RETURN person;
END $$
"""

# --- sessões ------------------------------------------------------------------------------------

# Como na 0012, com três entradas a mais: o código que o navegador já tinha, que deixa de valer junto; se
# ele ainda precisa valer; e a empresa em que a pessoa estava ou quer entrar ao confirmar a senha de novo.
#
# A exigência é da confirmação da senha. Quem saiu, em qualquer aparelho, enquanto ela era conferida não
# pode ganhar uma sessão nova no lugar da que encerrou.
_OPEN = """
CREATE FUNCTION open_session(p_email text, p_verified_hash text, p_renewed_hash text, p_confirmed_at timestamptz,
                             p_token bytea, p_previous bytea, p_renewing boolean, p_company uuid, p_hours integer,
                             p_idle integer, p_seller_idle integer, p_correlation uuid) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    person uuid;
    available uuid[];
    wanted uuid := p_company;
    chosen public.company_memberships;
    created uuid;
    left_step text;
    -- Em uma variável: comparar com clock_timestamp() direto impede o banco de usar o índice, e cada login
    -- leria a tabela inteira.
    long_gone timestamptz := clock_timestamp() - interval '24 hours';
BEGIN
    -- Limpeza sem agendador: cada login leva até 100 sessões vencidas há mais de um dia.
    DELETE FROM public.sessions s WHERE s.id IN (
        SELECT o.id FROM public.sessions o WHERE o.expires_at < long_gone LIMIT 100 FOR UPDATE SKIP LOCKED);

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
    -- Com uma só empresa, não há o que escolher, a não ser que o vínculo tenha mudado durante o login.
    IF wanted IS NULL AND cardinality(available) = 1 THEN
        wanted := available[1];
    END IF;
    SELECT * INTO chosen FROM public.company_memberships m
        WHERE m.company_id = wanted AND m.user_id = person AND m.company_id = ANY (available)
          AND m.access_since < p_confirmed_at;

    -- A anterior pode ser de outra pessoa que usou o mesmo navegador. Tudo ou nada: se algo falhar daqui em
    -- diante, ela continua como estava.
    IF p_previous IS NOT NULL THEN
        left_step := public.close_session(p_previous, p_idle, p_seller_idle, p_correlation);
    END IF;
    IF p_renewing AND left_step IS DISTINCT FROM 'closed' THEN
        RETURN coalesce(left_step, 'none');
    END IF;
    INSERT INTO public.sessions (token_hash, user_id, company_id, created_at, expires_at, last_activity_at,
                                 password_confirmed_at, idle_minutes)
        VALUES (p_token, person, chosen.company_id, p_confirmed_at, p_confirmed_at + p_hours * interval '1 hour',
                clock_timestamp(), p_confirmed_at,
                least(CASE chosen.role WHEN 'seller' THEN p_seller_idle ELSE p_idle END, 60))
        RETURNING id INTO created;
    PERFORM public.clear_password_refusals(person, p_email);
    -- A mesma senha, com o custo de cálculo atual.
    UPDATE public.user_credentials c SET password_hash = p_renewed_hash, updated_at = now()
        WHERE c.user_id = person AND c.password_hash = p_verified_hash AND p_renewed_hash IS NOT NULL;
    PERFORM public.record_account_event(person, 'session.opened', 'succeeded', created, p_correlation);
    RETURN CASE WHEN chosen.company_id IS NULL THEN 'company' ELSE 'ready' END;
END $$
"""

# Como na 0011, e também o perfil: quem confere a rota não precisa de outra consulta.
_READ = """
CREATE FUNCTION read_session(p_token bytea, p_activity boolean, p_idle integer, p_seller_idle integer)
RETURNS TABLE (step text, session_id uuid, user_id uuid, company_id uuid, role text, expires_at timestamptz,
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
        SELECT m.role INTO role FROM public.company_memberships m
            WHERE m.company_id = known.company_id AND m.user_id = known.user_id;
    END IF;
    RETURN NEXT;
END $$
"""

# O retorno do Bling não traz o cookie: a tentativa guardou o identificador, que não abre nada sozinho. A
# resposta é só sim ou não, e exige a mesma pessoa, na mesma empresa, ainda como proprietária.
_IS_OWNER = """
CREATE FUNCTION session_is_owner(p_session uuid, p_user uuid, p_company uuid, p_idle integer, p_seller_idle integer)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    known public.sessions;
BEGIN
    SELECT * INTO known FROM public.sessions s
        WHERE s.id = p_session AND s.user_id = p_user AND s.company_id = p_company;
    RETURN public.session_step(known, p_idle, p_seller_idle) = 'ready' AND EXISTS (
        SELECT FROM public.company_memberships m
        WHERE m.company_id = p_company AND m.user_id = p_user AND m.role = 'owner');
END $$
"""

_READ_CALL = "read_session(bytea, boolean, integer, integer)"
_OLD_OPEN = "open_session(text, text, text, timestamptz, bytea, integer, integer, integer, uuid)"
_NEW_OPEN = "open_session(text, text, text, timestamptz, bytea, bytea, boolean, uuid, integer, integer, integer, uuid)"
_NEW = {
    "begin_reauthentication(bytea, integer, integer)": _BEGIN_REAUTHENTICATION,
    "refuse_password(text, text, timestamptz, uuid)": _REFUSE,
    "session_is_owner(uuid, uuid, uuid, integer, integer)": _IS_OWNER,
}
_INTERNAL = {"reserve_password(text, text)": _RESERVE, "clear_password_refusals(uuid, text)": _CLEAR}
_PURPOSES = "ck_password_attempts_purpose_known"


def _replace(old: str, statement: str, new: str) -> None:
    """A resposta ou os argumentos mudam, então não basta CREATE OR REPLACE."""
    op.execute(f"DROP FUNCTION {old}")
    op.execute(statement)
    _only_for_the_api(new)


def _only_for_the_api(signature: str) -> None:
    op.execute(f"REVOKE EXECUTE ON FUNCTION {signature} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {signature} TO {_API}")


def _allow_purposes(*names: str) -> None:
    op.drop_constraint(op.f(_PURPOSES), "password_attempts", type_="check")
    allowed = ", ".join(f"'{name}'" for name in names)
    op.create_check_constraint(op.f(_PURPOSES), "password_attempts", f"purpose::text IN ({allowed})")


def upgrade() -> None:
    op.execute("LOCK TABLE password_attempts, user_credentials, sessions IN ACCESS EXCLUSIVE MODE")
    op.add_column(
        "password_attempts",
        sa.Column(
            "reserved_at",
            postgresql.ARRAY(sa.DateTime(timezone=True)),
            server_default=sa.text("'{}'::timestamptz[]"),
            nullable=False,
        ),
    )
    _allow_purposes("invitation", "sign_in", "reauthentication")
    op.add_column(
        "user_credentials", sa.Column("consecutive_refusals", sa.Integer(), server_default="0", nullable=False)
    )
    op.create_check_constraint(
        op.f("ck_user_credentials_refusals_counted"), "user_credentials", "consecutive_refusals >= 0"
    )

    for signature, statement in _INTERNAL.items():
        op.execute(statement)
        op.execute(f"REVOKE EXECUTE ON FUNCTION {signature} FROM PUBLIC")
    for signature, statement in _NEW.items():
        op.execute(statement)
        _only_for_the_api(signature)
    op.execute(_BEGIN_SIGN_IN)
    op.execute(_FINISH_SIGN_IN)
    _replace(_OLD_OPEN, _OPEN, _NEW_OPEN)
    _replace(_READ_CALL, _READ, _READ_CALL)


def downgrade() -> None:
    def previous(number: str):
        return context.script.get_revision(number).module

    def again(statement: str) -> str:
        return statement.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION")

    op.execute("LOCK TABLE password_attempts, user_credentials, sessions IN ACCESS EXCLUSIVE MODE")
    _replace(_READ_CALL, previous("0010")._READ, _READ_CALL)
    op.execute(previous("0011")._READ)
    _replace(_NEW_OPEN, previous("0012")._OPEN, _OLD_OPEN)
    op.execute(again(previous("0008")._FINISH_SIGN_IN))
    op.execute(again(previous("0012")._BEGIN_SIGN_IN))
    op.execute(f"DROP FUNCTION {', '.join([*_NEW, *_INTERNAL])}")

    op.drop_constraint(op.f("ck_user_credentials_refusals_counted"), "user_credentials", type_="check")
    op.drop_column("user_credentials", "consecutive_refusals")
    op.execute("DELETE FROM password_attempts WHERE purpose = 'reauthentication'")
    _allow_purposes("invitation", "sign_in")
    op.drop_column("password_attempts", "reserved_at")
