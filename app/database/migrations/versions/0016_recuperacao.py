"""Recuperar e trocar a senha, suspender o que recebeu recusas demais e observar a origem dos pedidos.

Revisão: 0016
Anterior: 0015

Recuperar exige duas provas de quem tem o segundo fator: o link no e-mail comprovado e um código. O teto de
cem recusas passa a valer aqui, porque só agora existe uma saída para quem ficar sem a senha ou sem o
aplicativo. Desenho em docs/ACCOUNT_SECURITY.md.
"""

import sqlalchemy as sa
from alembic import context, op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None

_API = "bling_ai_api"
_NOTICES = "'password_changed', 'password_locked', 'factor_locked'"
_ACTIONS = "'password.changed', 'password.reset', 'password.suspended', 'factor.suspended'"
_LIMIT = 100

# --- regras, sem acesso para a API --------------------------------------------------------------

# Só com o e-mail comprovado: sem ele não há recuperação, e a senha sozinha não passa da etapa do e-mail.
_SUSPEND = """
CREATE FUNCTION suspend_password(p_user uuid, p_correlation uuid) RETURNS uuid
LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
    UPDATE public.user_credentials c SET suspended_at = clock_timestamp()
        WHERE c.user_id = p_user AND c.suspended_at IS NULL AND EXISTS (
            SELECT FROM public.users u
            WHERE u.id = p_user AND u.email_verified_at IS NOT NULL AND u.deactivated_at IS NULL);
    IF NOT FOUND THEN
        RETURN NULL;
    END IF;
    PERFORM public.record_account_event(p_user, 'password.suspended', 'succeeded', NULL, p_correlation);
    RETURN public.queue_notice(p_user, 'password_locked');
END $$
"""

# Sem código de emergência, suspender o aplicativo trancaria a pessoa para sempre. Quem errou cem vezes ali já
# sabia a senha, então é ela que deixa de valer: o titular a redefine com o link e o aplicativo.
_LIMIT_FACTOR = f"""
CREATE FUNCTION limit_factor(p_user uuid, p_correlation uuid, OUT limit_reached boolean, OUT message uuid)
LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
    limit_reached := EXISTS (SELECT FROM public.totp_factors f WHERE f.user_id = p_user
                             AND f.activated_at IS NOT NULL AND f.consecutive_refusals >= {_LIMIT});
    IF NOT limit_reached THEN
        RETURN;
    ELSIF NOT EXISTS (SELECT FROM public.recovery_codes r WHERE r.user_id = p_user AND r.used_at IS NULL) THEN
        message := public.suspend_password(p_user, p_correlation);
        RETURN;
    END IF;
    UPDATE public.totp_factors f SET suspended_at = clock_timestamp()
        WHERE f.user_id = p_user AND f.activated_at IS NOT NULL AND f.suspended_at IS NULL;
    IF FOUND THEN
        PERFORM public.record_account_event(p_user, 'factor.suspended', 'succeeded', NULL, p_correlation);
        message := public.queue_notice(p_user, 'factor_locked');
    END IF;
END $$
"""  # noqa: S608 (só constantes daqui)

_RELEASE = """
CREATE FUNCTION release_attempt(p_purpose text, p_email text, p_started_at timestamptz) RETURNS void
LANGUAGE sql SET search_path = '' AS $$
    UPDATE public.password_attempts a SET reserved_at = array_remove(a.reserved_at, p_started_at)
        WHERE a.purpose = p_purpose AND a.email_hash = sha256(convert_to(p_email, 'UTF8'))
$$
"""

# Um link antigo não vale para uma conta bloqueada nem para um endereço que já mudou.
_RESET_STATE = """
CREATE FUNCTION reset_state(p_message public.outgoing_emails) RETURNS text
LANGUAGE sql STABLE SET search_path = '' AS $$
    SELECT CASE
        WHEN p_message.id IS NULL OR NOT EXISTS (
            SELECT FROM public.users u WHERE u.id = p_message.user_id AND u.email = p_message.email
            AND u.deactivated_at IS NULL AND u.email_verified_at IS NOT NULL) THEN 'invalid'
        WHEN p_message.closed_at IS NOT NULL OR p_message.expires_at <= clock_timestamp() THEN 'expired'
        ELSE 'pending' END
$$
"""

# O que é comum a trocar e a redefinir. O cadastro pendente some: pode ter sido começado por outra pessoa.
_STORE = """
CREATE FUNCTION store_password(p_user uuid, p_email text, p_new_hash text) RETURNS uuid
LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
    UPDATE public.user_credentials c SET password_hash = p_new_hash, suspended_at = NULL,
        changed_at = clock_timestamp(), updated_at = now() WHERE c.user_id = p_user;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Esta conta não tem uma senha para trocar.' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    PERFORM public.clear_password_refusals(p_user, p_email);
    DELETE FROM public.totp_factors f WHERE f.user_id = p_user AND f.activated_at IS NULL;
    UPDATE public.outgoing_emails e SET closed_at = clock_timestamp(), close_reason = 'cancelled'
        WHERE e.user_id = p_user AND e.kind = 'reset' AND e.closed_at IS NULL;
    RETURN public.queue_notice(p_user, 'password_changed');
END $$
"""

# --- API: recuperar a senha ---------------------------------------------------------------------

# Devolve NULL para tudo o que não gera mensagem. Quem chama responde igual nos dois casos.
_REQUEST = """
CREATE FUNCTION request_password_reset(p_email text) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    person uuid;
    created uuid;
    recent integer;
    latest timestamptz;
    yesterday timestamptz := clock_timestamp() - interval '24 hours';
BEGIN
    SELECT u.id INTO person FROM public.users u JOIN public.user_credentials c ON c.user_id = u.id
        WHERE u.email = p_email AND u.deactivated_at IS NULL AND u.email_verified_at IS NOT NULL;
    IF person IS NULL THEN
        RETURN NULL;
    END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended('outgoing_emails.reset.' || person, 0));
    SELECT count(*), max(e.created_at) INTO recent, latest FROM public.outgoing_emails e
        WHERE e.user_id = person AND e.kind = 'reset' AND e.created_at > yesterday;
    IF recent >= 10 OR latest > clock_timestamp() - interval '1 minute' THEN
        RETURN NULL;
    END IF;
    UPDATE public.outgoing_emails e SET closed_at = clock_timestamp(), close_reason = 'replaced'
        WHERE e.closed_at IS NULL AND e.kind = 'reset' AND e.user_id = person;
    INSERT INTO public.outgoing_emails (kind, user_id, email, expires_at)
        VALUES ('reset', person, p_email, clock_timestamp() + interval '1 hour') RETURNING id INTO created;
    RETURN created;
END $$
"""

_VIEW = """
CREATE FUNCTION view_password_reset(p_code bytea, OUT state text, OUT email text, OUT has_factor boolean)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    message public.outgoing_emails := public.email_of_code(p_code, 'reset');
BEGIN
    state := public.reset_state(message);
    IF state = 'pending' THEN
        email := message.email;
        has_factor := EXISTS (
            SELECT FROM public.totp_factors f WHERE f.user_id = message.user_id AND f.activated_at IS NOT NULL);
    END IF;
END $$
"""

# `p_typed` é 'app', 'recovery' ou NULL. Só reserva uma tentativa se houver um código para conferir.
_BEGIN = """
CREATE FUNCTION begin_password_reset(p_code bytea, p_typed text, OUT state text, OUT email text, OUT name text,
                                     OUT wait_seconds integer, OUT started_at timestamptz, OUT person uuid,
                                     OUT factor uuid, OUT secret bytea, OUT key_version smallint)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    message public.outgoing_emails := public.email_of_code(p_code, 'reset');
    known public.totp_factors;
BEGIN
    wait_seconds := 0;
    state := public.reset_state(message);
    IF state <> 'pending' THEN
        RETURN;
    END IF;
    SELECT u.id, u.email, u.name INTO person, email, name FROM public.users u WHERE u.id = message.user_id;
    SELECT * INTO known FROM public.totp_factors f WHERE f.user_id = person AND f.activated_at IS NOT NULL;
    IF known.id IS NULL THEN
        RETURN;
    ELSIF p_typed IS NULL THEN
        state := 'factor_required';
    ELSIF p_typed = 'app' AND known.suspended_at IS NOT NULL THEN
        state := 'factor_suspended';
    ELSE
        SELECT r.wait_seconds, r.started_at INTO wait_seconds, started_at
            FROM public.reserve_password('second_factor', email) AS r;
        IF wait_seconds = 0 THEN
            factor := known.id;
            secret := known.secret;
            key_version := known.key_version;
        END IF;
    END IF;
END $$
"""

# Tudo ou nada. Não abre sessão: a pessoa entra com a senha nova, e o segundo fator continua o mesmo.
_FINISH = """
CREATE FUNCTION finish_password_reset(p_code bytea, p_new_hash text, p_factor uuid, p_counter bigint, p_recovery bytea,
                                      p_started_at timestamptz, p_idle integer, p_seller_idle integer,
                                      p_correlation uuid, OUT outcome text, OUT wait_seconds integer,
                                      OUT limit_reached boolean, OUT messages uuid[])
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    message public.outgoing_emails := public.email_of_code(p_code, 'reset');
    owner public.users;
    extra uuid;
BEGIN
    wait_seconds := 0;
    limit_reached := false;
    messages := '{}';
    SELECT * INTO owner FROM public.users u WHERE u.id = message.user_id FOR NO KEY UPDATE;
    PERFORM FROM public.sessions s WHERE s.user_id = owner.id AND s.ended_at IS NULL ORDER BY s.id FOR UPDATE;
    PERFORM FROM public.outgoing_emails e WHERE e.id = message.id FOR UPDATE;
    message := public.email_of_code(p_code, 'reset');
    outcome := public.reset_state(message);
    IF outcome <> 'pending' THEN
        RETURN;
    END IF;
    IF EXISTS (SELECT FROM public.totp_factors f WHERE f.user_id = owner.id AND f.activated_at IS NOT NULL) THEN
        IF p_started_at IS NULL THEN
            outcome := 'factor_required';  -- o fator foi ativado enquanto a pessoa preenchia a página
            RETURN;
        END IF;
        outcome := public.use_factor(owner.id, p_factor, p_counter, p_recovery);
        IF outcome = 'refused' THEN
            outcome := 'factor_refused';
            wait_seconds := public.count_refusal('second_factor', owner.email, p_started_at);
            PERFORM public.record_account_event(owner.id, 'password.reset', 'denied', NULL, p_correlation);
            SELECT l.limit_reached, l.message INTO limit_reached, extra
                FROM public.limit_factor(owner.id, p_correlation) AS l;
            messages := array_remove(ARRAY[extra], NULL);
            RETURN;
        ELSIF outcome <> 'proven' THEN
            outcome := 'factor_' || outcome;
            PERFORM public.release_attempt('second_factor', owner.email, p_started_at);
            RETURN;
        END IF;
        DELETE FROM public.password_attempts a
            WHERE a.purpose = 'second_factor' AND a.email_hash = sha256(convert_to(owner.email, 'UTF8'));
        IF p_counter IS NULL THEN
            PERFORM public.record_account_event(owner.id, 'factor.recovery_used', 'succeeded', NULL, p_correlation);
            messages := messages || public.queue_notice(owner.id, 'recovery_used');
        END IF;
    END IF;
    UPDATE public.outgoing_emails e SET closed_at = clock_timestamp(), close_reason = 'used' WHERE e.id = message.id;
    messages := messages || public.store_password(owner.id, owner.email, p_new_hash);
    PERFORM public.end_sessions(owner.id, NULL, 'access_changed', p_idle, p_seller_idle, p_correlation);
    PERFORM public.record_account_event(owner.id, 'password.reset', 'succeeded', NULL, p_correlation);
    outcome := 'changed';
END $$
"""

# --- API: trocar a senha, já dentro -------------------------------------------------------------

_CHANGE = """
CREATE FUNCTION change_password(p_token bytea, p_new_token bytea, p_new_hash text, p_idle integer,
                                p_seller_idle integer, p_correlation uuid, OUT step text, OUT outcome text,
                                OUT message uuid)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    known public.sessions;
    owner public.users;
BEGIN
    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_token;
    SELECT * INTO owner FROM public.users u WHERE u.id = known.user_id FOR NO KEY UPDATE;
    PERFORM FROM public.sessions s WHERE s.user_id = owner.id AND s.ended_at IS NULL ORDER BY s.id FOR UPDATE;
    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_token;
    step := public.session_step(known, p_idle, p_seller_idle);
    IF step NOT IN ('company', 'ready') THEN
        step := CASE step WHEN 'idle' THEN 'expired' ELSE step END;
        RETURN;
    ELSIF NOT public.proof_is_recent(known) THEN
        outcome := 'stale';
        RETURN;
    END IF;
    message := public.store_password(owner.id, owner.email, p_new_hash);
    PERFORM public.end_sessions(owner.id, NULL, 'access_changed', p_idle, p_seller_idle, p_correlation, known.id);
    known := public.rotate_session(known.id, p_new_token);
    PERFORM public.record_account_event(owner.id, 'password.changed', 'succeeded', known.id, p_correlation);
    outcome := 'changed';
    step := public.session_step(known, p_idle, p_seller_idle);
END $$
"""

# --- API: a origem dos pedidos ------------------------------------------------------------------

# Conta quantas contas DIFERENTES foram recusadas a partir de uma origem em 15 minutos. Uma pessoa que erra a
# própria senha muitas vezes já espera pela conta dela, e não atrapalha os colegas da mesma rede.
_RESERVE_ORIGIN = """
CREATE FUNCTION reserve_origin(p_origin bytea, p_subject bytea, p_limit integer) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    moment timestamptz;
    long_gone timestamptz := clock_timestamp() - interval '24 hours';
    others integer;
    oldest timestamptz;
BEGIN
    IF p_limit IS NULL OR p_limit < 1 THEN
        RAISE EXCEPTION 'O limite começa em 1.' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended('origin.' || encode(p_origin, 'hex'), 0));
    moment := clock_timestamp();
    DELETE FROM public.origin_attempts o WHERE (o.origin_hash, o.subject_hash) IN (
        SELECT x.origin_hash, x.subject_hash FROM public.origin_attempts x
        WHERE x.last_at < long_gone LIMIT 100 FOR UPDATE SKIP LOCKED);
    -- Uma tentativa em andamento conta por 30 segundos: uma queda no meio não vira recusa.
    SELECT count(*), min(o.last_at + CASE WHEN o.refused THEN interval '15 minutes' ELSE interval '30 seconds' END)
        INTO others, oldest FROM public.origin_attempts o
        WHERE o.origin_hash = p_origin AND o.subject_hash <> p_subject
          AND o.last_at > moment - CASE WHEN o.refused THEN interval '15 minutes' ELSE interval '30 seconds' END;
    IF others >= p_limit THEN
        RETURN greatest(1, ceil(extract(epoch FROM oldest - moment)));
    END IF;
    INSERT INTO public.origin_attempts (origin_hash, subject_hash, last_at, refused)
        VALUES (p_origin, p_subject, moment, false)
        ON CONFLICT (origin_hash, subject_hash) DO UPDATE SET last_at = CASE
            WHEN public.origin_attempts.refused AND public.origin_attempts.last_at > moment - interval '15 minutes'
            THEN public.origin_attempts.last_at ELSE moment END,
            refused = public.origin_attempts.refused
                AND public.origin_attempts.last_at > moment - interval '15 minutes';
    RETURN 0;
END $$
"""

_SETTLE_ORIGIN = """
CREATE FUNCTION settle_origin(p_origin bytea, p_subject bytea, p_refused boolean) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
    IF p_refused THEN
        UPDATE public.origin_attempts o SET refused = true, last_at = clock_timestamp()
            WHERE o.origin_hash = p_origin AND o.subject_hash = p_subject;
    ELSE
        DELETE FROM public.origin_attempts o WHERE o.origin_hash = p_origin AND o.subject_hash = p_subject;
    END IF;
END $$
"""

_LIMITS = "integer, integer"
_INTERNAL = {
    "suspend_password(uuid, uuid)": _SUSPEND,
    "limit_factor(uuid, uuid)": _LIMIT_FACTOR,
    "release_attempt(text, text, timestamptz)": _RELEASE,
    "reset_state(outgoing_emails)": _RESET_STATE,
    "store_password(uuid, text, text)": _STORE,
}
_FOR_API = {
    "request_password_reset(text)": _REQUEST,
    "view_password_reset(bytea)": _VIEW,
    "begin_password_reset(bytea, text)": _BEGIN,
    f"finish_password_reset(bytea, text, uuid, bigint, bytea, timestamptz, {_LIMITS}, uuid)": _FINISH,
    f"change_password(bytea, bytea, text, {_LIMITS}, uuid)": _CHANGE,
    "reserve_origin(bytea, bytea, integer)": _RESERVE_ORIGIN,
    "settle_origin(bytea, bytea, boolean)": _SETTLE_ORIGIN,
}


def _previous(number: str):
    return context.script.get_revision(number).module


def _changed(statement: str, *changes: tuple[str, str]) -> str:
    """Como na 0014: um trecho que não exista mais, ou que apareça duas vezes, para a migração."""
    for old, new in changes:
        if statement.count(old) != 1:
            raise RuntimeError("A função anterior mudou: confira a migração 0016.")
        statement = statement.replace(old, new)
    return statement


def _again(statement: str) -> str:
    return statement.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION")


def _check(name: str, table: str, condition: str) -> None:
    op.drop_constraint(op.f(name), table, type_="check")
    op.create_check_constraint(op.f(name), table, condition)


def _allow(kinds: str, actions: str) -> None:
    _check("ck_outgoing_emails_kind_known", "outgoing_emails", f"kind::text IN ({kinds})")
    _check("ck_account_events_action_known", "account_events", f"action::text IN ({actions})")


def _replaced() -> list[str]:
    """Funções que continuam com os mesmos argumentos e a mesma resposta."""
    factor, email, entrance = _previous("0015"), _previous("0014"), _previous("0013")
    step, _, reauthenticate, _ = factor._sessions()
    begin, finish = factor._acceptance()
    _, _, open_session = email._sessions()
    usable = " AND c.suspended_at IS NULL"
    return [
        _again(_changed(factor._CARRIES, ("'invitation', 'verify'", "'invitation', 'verify', 'reset'"))),
        # Um estranho pode pedir recuperações para o endereço de alguém: elas não gastam a cota dos convites.
        _again(
            _changed(
                email._QUEUE,
                (
                    "e.email = p_email AND e.created_at > yesterday",
                    "e.email = p_email AND e.created_at > yesterday AND e.kind::text IN ('invitation', 'verify')",
                ),
            )
        ),
        _again(
            _changed(
                factor._PREPARE,
                (
                    "    END IF;\n    IF NOT valid THEN",
                    "    ELSIF valid AND message.kind = 'reset' THEN\n"
                    "        valid := public.reset_state(message) = 'pending';\n"
                    "    END IF;\n    IF NOT valid THEN",
                ),
            )
        ),
        # Uma senha suspensa é tratada como a de quem não tem conta: a mesma conta, a mesma resposta.
        _changed(entrance._BEGIN_SIGN_IN, ("u.deactivated_at IS NULL;", f"u.deactivated_at IS NULL{usable};")),
        _changed(reauthenticate, ("WHERE c.user_id = known.user_id;", f"WHERE c.user_id = known.user_id{usable};")),
        _again(
            _changed(
                open_session, ("c.password_hash = p_verified_hash;", f"c.password_hash = p_verified_hash{usable};")
            )
        ),
        _again(
            _changed(
                begin,
                (
                    "WHERE u.email = inv.email;\n            started_at",
                    f"WHERE u.email = inv.email{usable};\n            started_at",
                ),
            )
        ),
        _again(
            _changed(
                finish,
                (
                    "        identified := coalesce(stored = p_verified_hash AND person.deactivated_at IS NULL, "
                    "false);\n",
                    "        identified := person.deactivated_at IS NULL AND EXISTS (\n"
                    "            SELECT FROM public.user_credentials c WHERE c.user_id = person.id\n"
                    "            AND c.password_hash = p_verified_hash AND c.suspended_at IS NULL);\n"
                    "        -- Conta para o teto da conta. A suspensão acontece na próxima recusa ao entrar.\n"
                    "        IF NOT identified THEN\n"
                    "            UPDATE public.user_credentials c SET consecutive_refusals = "
                    "c.consecutive_refusals + 1\n"
                    "                WHERE c.user_id = person.id;\n"
                    "        END IF;\n",
                ),
            )
        ),
        # Depois de suspenso, o aplicativo não prova mais nada. Um código de emergência leva ao recadastro.
        _again(
            _changed(
                factor._USE,
                (
                    "    ELSIF p_counter IS NOT NULL AND known.id = p_factor THEN\n",
                    "    ELSIF p_counter IS NOT NULL AND known.suspended_at IS NOT NULL THEN\n"
                    "        RETURN 'suspended';\n"
                    "    ELSIF p_counter IS NOT NULL AND known.id = p_factor THEN\n",
                ),
            )
        ),
        # Uma sessão que já tinha o fator continua: quem erra cem vezes não derruba quem está trabalhando.
        _again(
            _changed(
                step,
                (
                    "            RETURN 'second_factor';\n        END IF;\n",
                    "            RETURN 'second_factor';\n"
                    "        ELSIF EXISTS (SELECT FROM public.totp_factors f WHERE f.user_id = p_session.user_id\n"
                    "                      AND f.suspended_at <= p_session.factor_confirmed_at) THEN\n"
                    "            RETURN 'enrollment';\n"
                    "        END IF;\n",
                ),
            )
        ),
    ]


_OLD_REFUSE = "refuse_password(text, text, timestamptz, uuid)"
_OLD_BEGIN = f"begin_factor_check(bytea, {_LIMITS})"
_NEW_BEGIN = f"begin_factor_check(bytea, text, {_LIMITS})"
_OLD_FINISH = f"finish_factor_check(bytea, bytea, uuid, bigint, bytea, timestamptz, {_LIMITS}, uuid)"
_NEW_FINISH = f"finish_factor_check(bytea, bytea, uuid, bigint, bytea, boolean, timestamptz, {_LIMITS}, uuid)"


def _swapped() -> list[tuple[str, str, str]]:
    """(assinatura anterior, função nova, assinatura nova), para as que mudam de argumentos ou de resposta."""
    factor = _previous("0015")
    return [
        (
            _OLD_REFUSE,
            _changed(
                factor._REFUSE,
                (
                    "OUT limit_reached boolean)",
                    "OUT limit_reached boolean,\n                                           OUT message uuid)",
                ),
                (
                    "    -- A contagem da credencial não vence com o tempo. Ainda não desativa nada: sem "
                    "recuperação de senha,\n"
                    "    -- um proprietário único ficaria trancado para fora.\n",
                    "    -- A contagem da credencial não vence com o tempo: esperar não devolve palpites.\n",
                ),
                (
                    "    limit_reached := coalesce(refusals >= 100, false);\n",
                    f"    limit_reached := coalesce(refusals >= {_LIMIT}, false);\n"
                    "    IF limit_reached THEN\n"
                    "        message := public.suspend_password(person, p_correlation);\n"
                    "    END IF;\n",
                ),
            ),
            _OLD_REFUSE,
        ),
        (
            _OLD_BEGIN,
            _changed(
                factor._BEGIN,
                ("begin_factor_check(p_token bytea,", "begin_factor_check(p_token bytea, p_typed text,"),
                (
                    "OUT key_version smallint)",
                    "OUT key_version smallint,\n                                   OUT suspended boolean)",
                ),
                (
                    "    SELECT u.email INTO address FROM public.users u WHERE u.id = known.user_id;\n",
                    "    suspended := p_typed = 'app' AND EXISTS (\n"
                    "        SELECT FROM public.totp_factors f WHERE f.user_id = known.user_id AND "
                    "f.suspended_at IS NOT NULL);\n"
                    "    IF suspended THEN\n"
                    "        wait_seconds := 0;\n"
                    "        RETURN;\n"
                    "    END IF;\n"
                    "    SELECT u.email INTO address FROM public.users u WHERE u.id = known.user_id;\n",
                ),
            ),
            _NEW_BEGIN,
        ),
        (
            _OLD_FINISH,
            _changed(
                factor._FINISH,
                ("p_recovery bytea, p_started_at", "p_recovery bytea, p_lost boolean, p_started_at"),
                ("    owner public.users;\n", "    owner public.users;\n    moment timestamptz;\n"),
                (
                    "        SELECT f.consecutive_refusals >= 100 INTO limit_reached FROM public.totp_factors f\n"
                    "            WHERE f.user_id = owner.id AND f.activated_at IS NOT NULL;\n",
                    "        SELECT l.limit_reached, l.message INTO limit_reached, message\n"
                    "            FROM public.limit_factor(owner.id, p_correlation) AS l;\n",
                ),
                (
                    "    ELSIF outcome = 'reused' THEN\n"
                    "        UPDATE public.password_attempts a SET reserved_at = array_remove(a.reserved_at, "
                    "p_started_at)\n"
                    "            WHERE a.purpose = 'second_factor' AND a.email_hash = "
                    "sha256(convert_to(owner.email, 'UTF8'));\n",
                    "    ELSIF outcome <> 'proven' THEN\n"
                    "        PERFORM public.release_attempt('second_factor', owner.email, p_started_at);\n",
                ),
                (
                    "    UPDATE public.sessions s SET factor_confirmed_at = clock_timestamp() WHERE s.id = known.id;\n",
                    "    moment := clock_timestamp();\n"
                    "    UPDATE public.sessions s SET factor_confirmed_at = moment WHERE s.id = known.id;\n"
                    "    -- O celular perdido pode estar com uma sessão aberta: as outras terminam já, e não só "
                    "no recadastro.\n"
                    "    IF p_lost AND p_counter IS NULL THEN\n"
                    "        UPDATE public.totp_factors f SET suspended_at = moment\n"
                    "            WHERE f.user_id = owner.id AND f.activated_at IS NOT NULL;\n"
                    "        PERFORM public.end_sessions(owner.id, NULL, 'access_changed', p_idle, "
                    "p_seller_idle, p_correlation,\n"
                    "                                    known.id);\n"
                    "        PERFORM public.record_account_event(owner.id, 'factor.suspended', 'succeeded', "
                    "known.id, p_correlation);\n"
                    "    END IF;\n",
                ),
                # As sessões da pessoa, na ordem de sempre: a perda do aparelho pode encerrar as outras.
                (
                    "FOR NO KEY UPDATE;\n    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = "
                    "p_token FOR UPDATE;\n",
                    "FOR NO KEY UPDATE;\n"
                    "    PERFORM FROM public.sessions s WHERE s.ended_at IS NULL AND s.user_id = owner.id\n"
                    "        AND (p_lost OR s.token_hash = p_token) ORDER BY s.id FOR UPDATE;\n"
                    "    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_token;\n",
                ),
            ),
            _NEW_FINISH,
        ),
    ]


def _swap(old: str, statement: str, new: str) -> None:
    op.execute(f"DROP FUNCTION {old}")
    op.execute(statement.replace("CREATE OR REPLACE FUNCTION", "CREATE FUNCTION"))
    op.execute(f"REVOKE EXECUTE ON FUNCTION {new} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {new} TO {_API}")


def _kinds() -> str:
    factor = _previous("0015")
    return f"{factor._LINKS}, {factor._NOTICES}"


def _actions() -> str:
    return f"{_previous('0014')._ACTIONS}, {_previous('0015')._ACTIONS}"


def upgrade() -> None:
    op.execute("LOCK TABLE users, sessions, password_attempts, outgoing_emails IN ACCESS EXCLUSIVE MODE")
    moment = sa.DateTime(timezone=True)
    op.add_column("user_credentials", sa.Column("suspended_at", moment, nullable=True))
    # Só uma troca de verdade o muda. `updated_at` também muda quando o custo do cálculo aumenta.
    op.add_column("user_credentials", sa.Column("changed_at", moment, nullable=True))
    op.execute("UPDATE user_credentials SET changed_at = created_at")
    op.alter_column("user_credentials", "changed_at", nullable=False, server_default=sa.text("clock_timestamp()"))
    op.add_column("totp_factors", sa.Column("suspended_at", moment, nullable=True))
    op.create_check_constraint(
        op.f("ck_totp_factors_only_active_suspended"),
        "totp_factors",
        "suspended_at IS NULL OR activated_at IS NOT NULL",
    )
    op.create_table(
        "origin_attempts",
        sa.Column("origin_hash", sa.LargeBinary(), nullable=False),
        sa.Column("subject_hash", sa.LargeBinary(), nullable=False),
        sa.Column("last_at", moment, nullable=False),
        sa.Column("refused", sa.Boolean(), nullable=False),
        sa.CheckConstraint("octet_length(origin_hash) = 32", name=op.f("ck_origin_attempts_origin_is_hashed")),
        sa.CheckConstraint("octet_length(subject_hash) = 32", name=op.f("ck_origin_attempts_subject_is_hashed")),
        sa.PrimaryKeyConstraint("origin_hash", "subject_hash", name=op.f("pk_origin_attempts")),
    )
    op.create_index(op.f("ix_origin_attempts_last_at"), "origin_attempts", ["last_at"])
    op.execute("ALTER TABLE origin_attempts ENABLE ROW LEVEL SECURITY")
    _allow(f"{_kinds()}, 'reset', {_NOTICES}", f"{_actions()}, {_ACTIONS}")

    for functions, role in ((_INTERNAL, None), (_FOR_API, _API)):
        for statement in functions.values():
            op.execute(statement)
        op.execute(f"REVOKE EXECUTE ON FUNCTION {', '.join(functions)} FROM PUBLIC")
        if role:
            op.execute(f"GRANT EXECUTE ON FUNCTION {', '.join(functions)} TO {role}")
    for old, statement, new in _swapped():
        _swap(old, statement, new)
    for statement in _replaced():
        op.execute(statement)


def downgrade() -> None:
    # Voltar devolveria o valor a uma senha ou a um aplicativo que alguém tentou adivinhar cem vezes.
    suspended = (
        "SELECT EXISTS (SELECT FROM user_credentials WHERE suspended_at IS NOT NULL) "
        "OR EXISTS (SELECT FROM totp_factors WHERE suspended_at IS NOT NULL)"
    )
    if op.get_bind().scalar(sa.text(suspended)):
        raise RuntimeError("Há senhas ou aplicativos suspensos, que esta volta liberaria. Restaure um backup anterior.")
    op.execute("LOCK TABLE users, sessions, password_attempts, outgoing_emails IN ACCESS EXCLUSIVE MODE")
    factor, email, entrance = _previous("0015"), _previous("0014"), _previous("0013")
    for new, statement, old in (
        (_OLD_REFUSE, factor._REFUSE, _OLD_REFUSE),
        (_NEW_BEGIN, factor._BEGIN, _OLD_BEGIN),
        (_NEW_FINISH, factor._FINISH, _OLD_FINISH),
    ):
        _swap(new, statement, old)
    step, _, reauthenticate, _ = factor._sessions()
    begin, finish = factor._acceptance()
    counted = "e.email = p_email AND e.created_at > yesterday"
    for statement in (
        factor._CARRIES,
        _changed(email._QUEUE, (counted, f"{counted} AND public.carries_link(e.kind)")),
        factor._PREPARE,
        entrance._BEGIN_SIGN_IN,
        reauthenticate,
        email._sessions()[2],
        begin,
        finish,
        factor._USE,
        step,
    ):
        op.execute(_again(statement))
    op.execute(f"DROP FUNCTION {', '.join([*_FOR_API, *_INTERNAL])}")

    op.execute("ALTER TABLE account_events DISABLE TRIGGER append_only")
    op.execute(f"DELETE FROM account_events WHERE action::text IN ({_ACTIONS})")  # noqa: S608
    op.execute("ALTER TABLE account_events ENABLE TRIGGER append_only")
    op.execute(f"DELETE FROM outgoing_emails WHERE kind::text IN ('reset', {_NOTICES})")  # noqa: S608
    _allow(_kinds(), _actions())
    op.drop_table("origin_attempts")
    op.drop_constraint(op.f("ck_totp_factors_only_active_suspended"), "totp_factors", type_="check")
    op.drop_column("totp_factors", "suspended_at")
    op.drop_column("user_credentials", "changed_at")
    op.drop_column("user_credentials", "suspended_at")
