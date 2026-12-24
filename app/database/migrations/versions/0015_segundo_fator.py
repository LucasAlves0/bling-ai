"""Segundo fator: código do aplicativo autenticador e códigos de emergência.

Revisão: 0015
Anterior: 0014

Proprietário, administrador e gerente passam a precisar dele; vendedores podem aderir. A sessão guarda só a
hora da prova, e `session_step` calcula o que falta: `second_factor` ou `enrollment`. O segredo chega aqui já
cifrado, com uma chave que o banco não conhece.

Também aqui: mensagens de aviso, sem link, para a pessoa saber quando a proteção da conta muda. Desenho em
docs/ACCOUNT_SECURITY.md.
"""

import sqlalchemy as sa
from alembic import context, op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None

_API, _WORKER = "bling_ai_api", "bling_ai_worker"
_LINKS = "'invitation', 'verify'"
_NOTICES = "'factor_enabled', 'factor_disabled', 'codes_renewed', 'recovery_used'"
_ACTIONS = (
    "'factor.enabled', 'factor.replaced', 'factor.disabled', 'factor.confirmed', 'factor.codes_renewed', "
    "'factor.recovery_used'"
)

# --- regras, sem acesso para a API --------------------------------------------------------------

# Sem empresa, vale qualquer vínculo da pessoa: é a regra de uma entrada nova. Em uma empresa, vale o perfil
# dela ali. Assim, quem é promovido em A continua usando a sessão que já tinha aberta em B.
_NEEDS = """
CREATE FUNCTION needs_factor(p_user uuid, p_company uuid) RETURNS boolean
LANGUAGE sql STABLE SET search_path = '' AS $$
    SELECT EXISTS (
        SELECT FROM public.company_memberships m JOIN public.companies c ON c.id = m.company_id
        WHERE m.user_id = p_user AND (p_company IS NULL OR m.company_id = p_company)
          AND m.deactivated_at IS NULL AND c.deactivated_at IS NULL
          AND m.role::text IN ('owner', 'admin', 'manager'))
$$
"""

_RECENT = """
CREATE FUNCTION proof_is_recent(p_session public.sessions) RETURNS boolean
LANGUAGE sql STABLE SET search_path = '' AS $$
    SELECT p_session.password_confirmed_at > clock_timestamp() - interval '10 minutes'
$$
"""

# O mesmo comando compara e grava o intervalo: em dois processos ao mesmo tempo, só um o encontra livre.
# 'reused' é um código certo, mas já usado: não conta como erro.
_USE = """
CREATE FUNCTION use_factor(p_user uuid, p_factor uuid, p_counter bigint, p_recovery bytea) RETURNS text
LANGUAGE plpgsql SET search_path = '' AS $$
DECLARE
    known public.totp_factors;
BEGIN
    SELECT * INTO known FROM public.totp_factors f
        WHERE f.user_id = p_user AND f.activated_at IS NOT NULL FOR UPDATE;
    IF known.id IS NULL THEN
        RETURN 'refused';
    ELSIF p_counter IS NOT NULL AND known.id = p_factor THEN
        UPDATE public.totp_factors f SET last_counter = p_counter, consecutive_refusals = 0
            WHERE f.id = known.id AND f.last_counter < p_counter;
        RETURN CASE WHEN FOUND THEN 'proven' ELSE 'reused' END;
    ELSIF p_recovery IS NOT NULL THEN
        UPDATE public.recovery_codes r SET used_at = clock_timestamp()
            WHERE r.user_id = p_user AND r.code_hash = p_recovery AND r.used_at IS NULL;
        IF FOUND THEN
            UPDATE public.totp_factors f SET consecutive_refusals = 0 WHERE f.id = known.id;
            RETURN 'proven';
        END IF;
    END IF;
    UPDATE public.totp_factors f SET consecutive_refusals = f.consecutive_refusals + 1 WHERE f.id = known.id;
    RETURN 'refused';
END $$
"""

_KEEP_CODES = """
CREATE FUNCTION replace_recovery_codes(p_user uuid, p_codes bytea[]) RETURNS void
LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
    IF cardinality(p_codes) IS DISTINCT FROM 10 THEN
        RAISE EXCEPTION 'São dez códigos de emergência.' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    DELETE FROM public.recovery_codes r WHERE r.user_id = p_user;
    INSERT INTO public.recovery_codes (user_id, code_hash) SELECT p_user, c FROM unnest(p_codes) AS c;
END $$
"""

# A primeira metade de `refuse_password`, na 0013, que agora serve também ao segundo fator.
_COUNT = """
CREATE FUNCTION count_refusal(p_purpose text, p_email text, p_started_at timestamptz) RETURNS integer
LANGUAGE plpgsql SET search_path = '' AS $$
DECLARE
    subject bytea := sha256(convert_to(p_email, 'UTF8'));
    moment timestamptz;
    total integer;
    seconds integer;
BEGIN
    INSERT INTO public.password_attempts AS a (purpose, email_hash, failures, last_attempt_at)
        VALUES (p_purpose, subject, 1, clock_timestamp())
        ON CONFLICT (purpose, email_hash) DO UPDATE SET failures = a.failures + 1 RETURNING a.failures INTO total;
    moment := clock_timestamp();
    seconds := CASE WHEN total >= 3 THEN least(900, 15 * power(2, least(total, 12) - 3)) ELSE 0 END;
    UPDATE public.password_attempts a SET last_attempt_at = moment,
        reserved_at = array_remove(a.reserved_at, p_started_at),
        blocked_until = CASE WHEN seconds > 0 THEN moment + seconds * interval '1 second' END
        WHERE a.purpose = p_purpose AND a.email_hash = subject;
    RETURN seconds;
END $$
"""

_REFUSE = """
CREATE OR REPLACE FUNCTION refuse_password(p_purpose text, p_email text, p_started_at timestamptz,
                                           p_correlation uuid, OUT wait_seconds integer, OUT limit_reached boolean)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    person uuid;
    refusals integer;
BEGIN
    IF p_purpose NOT IN ('sign_in', 'reauthentication') THEN
        RAISE EXCEPTION 'Uso desconhecido da senha.' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    wait_seconds := public.count_refusal(p_purpose, p_email, p_started_at);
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

# --- avisos -------------------------------------------------------------------------------------

_CARRIES = f"""
CREATE FUNCTION carries_link(p_kind text) RETURNS boolean LANGUAGE sql IMMUTABLE SET search_path = '' AS $$
    SELECT p_kind IN ({_LINKS})
$$
"""  # noqa: S608 (só constantes daqui)

# Fora do limite diário: quem pede muitos links não pode impedir a pessoa de saber o que mudou.
_NOTIFY = """
CREATE FUNCTION queue_notice(p_user uuid, p_kind text) RETURNS uuid
LANGUAGE plpgsql SET search_path = '' AS $$
DECLARE
    created uuid;
BEGIN
    UPDATE public.outgoing_emails e SET closed_at = clock_timestamp(), close_reason = 'replaced'
        WHERE e.closed_at IS NULL AND e.kind = p_kind AND e.user_id = p_user;
    INSERT INTO public.outgoing_emails (kind, user_id, email, expires_at)
        SELECT p_kind, u.id, u.email, clock_timestamp() + interval '7 days' FROM public.users u WHERE u.id = p_user
        RETURNING id INTO created;
    RETURN created;
END $$
"""

# Como na 0014, com os avisos: eles não têm link, valem para conta bloqueada e levam a hora do que aconteceu.
_PREPARE = """
CREATE FUNCTION prepare_email(p_id uuid, p_token_hash bytea)
RETURNS TABLE (state text, kind text, email text, person text, company text, expires_at timestamptz,
               requested_at timestamptz)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    message public.outgoing_emails;
    valid boolean;
BEGIN
    SELECT * INTO message FROM public.outgoing_emails e WHERE e.id = p_id FOR UPDATE;
    valid := message.id IS NOT NULL AND message.closed_at IS NULL AND message.expires_at > clock_timestamp();
    IF valid AND message.kind = 'invitation' THEN
        valid := public.invitation_state(message.invitation_id) = 'pending';
    ELSIF valid AND message.kind = 'verify' THEN
        valid := EXISTS (SELECT FROM public.users u WHERE u.id = message.user_id AND u.deactivated_at IS NULL
                         AND u.email = message.email AND u.email_verified_at IS NULL);
    END IF;
    IF NOT valid THEN
        state := 'skip';
        RETURN NEXT;
        RETURN;
    END IF;
    IF public.carries_link(message.kind) THEN
        UPDATE public.outgoing_emails e SET previous_token_hash = e.token_hash, token_hash = p_token_hash
            WHERE e.id = p_id;
    END IF;
    state := 'send';
    kind := message.kind;
    email := message.email;
    expires_at := message.expires_at;
    requested_at := message.created_at;
    SELECT u.name INTO person FROM public.users u WHERE u.id = message.user_id;
    SELECT c.name INTO company FROM public.invitations i JOIN public.companies c ON c.id = i.company_id
        WHERE i.id = message.invitation_id;
    RETURN NEXT;
END $$
"""

# Um aviso termina com o resultado do envio. Um link continua aberto até ser usado ou vencer.
_RECORD_DELIVERY = """
CREATE OR REPLACE FUNCTION record_delivery(p_id uuid, p_sent boolean) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = '' AS $$
    UPDATE public.outgoing_emails e SET delivery = CASE WHEN p_sent THEN 'sent' ELSE 'failed' END,
        delivered_at = clock_timestamp(),
        closed_at = CASE WHEN public.carries_link(e.kind) THEN e.closed_at
                         ELSE coalesce(e.closed_at, clock_timestamp()) END,
        close_reason = CASE WHEN public.carries_link(e.kind) THEN e.close_reason
                            ELSE coalesce(e.close_reason, 'used') END
        WHERE e.id = p_id AND e.delivery <> 'sent'
$$
"""

# --- API: apresentar o fator --------------------------------------------------------------------

# Devolve o segredo cifrado e a hora do banco, que decide qual código vale. A tentativa fica reservada.
_BEGIN = """
CREATE FUNCTION begin_factor_check(p_token bytea, p_idle integer, p_seller_idle integer, OUT step text,
                                   OUT wait_seconds integer, OUT started_at timestamptz, OUT person uuid,
                                   OUT factor uuid, OUT secret bytea, OUT key_version smallint)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    known public.sessions;
    address text;
BEGIN
    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_token;
    step := public.session_step(known, p_idle, p_seller_idle);
    IF step <> 'second_factor' THEN
        step := CASE step WHEN 'idle' THEN 'expired' ELSE step END;
        RETURN;
    END IF;
    SELECT u.email INTO address FROM public.users u WHERE u.id = known.user_id;
    SELECT r.wait_seconds, r.started_at INTO wait_seconds, started_at
        FROM public.reserve_password('second_factor', address) AS r;
    IF wait_seconds = 0 THEN
        SELECT f.user_id, f.id, f.secret, f.key_version INTO person, factor, secret, key_version
            FROM public.totp_factors f WHERE f.user_id = known.user_id AND f.activated_at IS NOT NULL;
    END IF;
END $$
"""

# O código da sessão muda, porque ela passa a poder mais. `message` é o aviso de que um código de
# emergência foi usado: quem chama o entrega à fila, na mesma transação.
_FINISH = """
CREATE FUNCTION finish_factor_check(p_token bytea, p_new_token bytea, p_factor uuid, p_counter bigint,
                                    p_recovery bytea, p_started_at timestamptz, p_idle integer, p_seller_idle integer,
                                    p_correlation uuid, OUT step text, OUT outcome text, OUT wait_seconds integer,
                                    OUT limit_reached boolean, OUT message uuid)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    known public.sessions;
    owner public.users;
BEGIN
    wait_seconds := 0;
    limit_reached := false;
    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_token;
    SELECT * INTO owner FROM public.users u WHERE u.id = known.user_id FOR NO KEY UPDATE;
    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_token FOR UPDATE;
    step := public.session_step(known, p_idle, p_seller_idle);
    IF step <> 'second_factor' THEN
        step := CASE step WHEN 'idle' THEN 'expired' ELSE step END;
        RETURN;
    END IF;
    outcome := public.use_factor(owner.id, p_factor, p_counter, p_recovery);
    IF outcome = 'refused' THEN
        wait_seconds := public.count_refusal('second_factor', owner.email, p_started_at);
        SELECT f.consecutive_refusals >= 100 INTO limit_reached FROM public.totp_factors f
            WHERE f.user_id = owner.id AND f.activated_at IS NOT NULL;
        PERFORM public.record_account_event(owner.id, 'factor.confirmed', 'denied', known.id, p_correlation);
        RETURN;
    ELSIF outcome = 'reused' THEN
        UPDATE public.password_attempts a SET reserved_at = array_remove(a.reserved_at, p_started_at)
            WHERE a.purpose = 'second_factor' AND a.email_hash = sha256(convert_to(owner.email, 'UTF8'));
        RETURN;
    END IF;
    DELETE FROM public.password_attempts a
        WHERE a.purpose = 'second_factor' AND a.email_hash = sha256(convert_to(owner.email, 'UTF8'));
    UPDATE public.sessions s SET factor_confirmed_at = clock_timestamp() WHERE s.id = known.id;
    known := public.rotate_session(known.id, p_new_token);
    PERFORM public.record_account_event(owner.id, 'factor.confirmed', 'succeeded', known.id, p_correlation);
    IF p_counter IS NULL THEN
        PERFORM public.record_account_event(owner.id, 'factor.recovery_used', 'succeeded', known.id, p_correlation);
        message := public.queue_notice(owner.id, 'recovery_used');
    END IF;
    step := public.session_step(known, p_idle, p_seller_idle);
END $$
"""

# --- API: cadastrar, trocar e remover -----------------------------------------------------------

# Só um cadastro pendente por pessoa. Começar de novo troca a chave: a anterior, que ninguém confirmou, some.
_START = """
CREATE FUNCTION start_factor(p_token bytea, p_user uuid, p_secret bytea, p_key_version integer, p_idle integer,
                             p_seller_idle integer, OUT step text, OUT outcome text, OUT email text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    known public.sessions;
BEGIN
    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_token;
    PERFORM FROM public.users u WHERE u.id = known.user_id FOR NO KEY UPDATE;
    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_token FOR UPDATE;
    step := public.session_step(known, p_idle, p_seller_idle);
    IF step NOT IN ('enrollment', 'ready') THEN
        step := CASE step WHEN 'idle' THEN 'expired' ELSE step END;
        RETURN;
    ELSIF known.user_id <> p_user THEN
        RAISE EXCEPTION 'O segredo foi cifrado para outra pessoa.' USING ERRCODE = 'invalid_parameter_value';
    ELSIF NOT public.proof_is_recent(known) THEN
        outcome := 'stale';
        RETURN;
    END IF;
    DELETE FROM public.totp_factors f WHERE f.user_id = p_user AND f.activated_at IS NULL;
    INSERT INTO public.totp_factors (user_id, secret, key_version) VALUES (p_user, p_secret, p_key_version);
    SELECT u.email INTO email FROM public.users u WHERE u.id = p_user;
    outcome := 'started';
END $$
"""

_PENDING = """
CREATE FUNCTION pending_factor(p_token bytea, p_idle integer, p_seller_idle integer, OUT step text,
                               OUT started_at timestamptz, OUT person uuid, OUT factor uuid, OUT secret bytea,
                               OUT key_version smallint)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    known public.sessions;
BEGIN
    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_token;
    step := public.session_step(known, p_idle, p_seller_idle);
    started_at := clock_timestamp();
    IF step NOT IN ('enrollment', 'ready') THEN
        step := CASE step WHEN 'idle' THEN 'expired' ELSE step END;
        RETURN;
    END IF;
    SELECT f.user_id, f.id, f.secret, f.key_version INTO person, factor, secret, key_version
        FROM public.totp_factors f
        WHERE f.user_id = known.user_id AND f.activated_at IS NULL
          AND f.created_at > started_at - interval '30 minutes';
END $$
"""

# Fator novo, códigos novos, e as outras sessões da pessoa terminam: elas não o apresentaram.
_ACTIVATE = """
CREATE FUNCTION activate_factor(p_token bytea, p_new_token bytea, p_factor uuid, p_counter bigint, p_codes bytea[],
                                p_idle integer, p_seller_idle integer, p_correlation uuid, OUT step text,
                                OUT outcome text, OUT message uuid)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    known public.sessions;
    replacing boolean;
BEGIN
    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_token;
    PERFORM FROM public.users u WHERE u.id = known.user_id FOR NO KEY UPDATE;
    PERFORM FROM public.sessions s WHERE s.user_id = known.user_id AND s.ended_at IS NULL ORDER BY s.id FOR UPDATE;
    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_token;
    step := public.session_step(known, p_idle, p_seller_idle);
    IF step NOT IN ('enrollment', 'ready') THEN
        step := CASE step WHEN 'idle' THEN 'expired' ELSE step END;
        RETURN;
    ELSIF NOT EXISTS (
        SELECT FROM public.totp_factors f WHERE f.id = p_factor AND f.user_id = known.user_id
        AND f.activated_at IS NULL AND f.created_at > clock_timestamp() - interval '30 minutes') THEN
        outcome := 'expired';
        RETURN;
    END IF;
    DELETE FROM public.totp_factors f WHERE f.user_id = known.user_id AND f.activated_at IS NOT NULL;
    replacing := FOUND;
    UPDATE public.totp_factors f SET activated_at = clock_timestamp(), last_counter = p_counter WHERE f.id = p_factor;
    PERFORM public.replace_recovery_codes(known.user_id, p_codes);
    PERFORM public.end_sessions(known.user_id, NULL, 'access_changed', p_idle, p_seller_idle, p_correlation, known.id);
    UPDATE public.sessions s SET factor_confirmed_at = clock_timestamp() WHERE s.id = known.id;
    known := public.rotate_session(known.id, p_new_token);
    outcome := CASE WHEN replacing THEN 'replaced' ELSE 'enabled' END;
    PERFORM public.record_account_event(known.user_id, 'factor.' || outcome, 'succeeded', known.id, p_correlation);
    message := public.queue_notice(known.user_id, 'factor_enabled');
    step := public.session_step(known, p_idle, p_seller_idle);
END $$
"""

_RENEW_CODES = """
CREATE FUNCTION renew_recovery_codes(p_token bytea, p_codes bytea[], p_idle integer, p_seller_idle integer,
                                     p_correlation uuid, OUT step text, OUT outcome text, OUT message uuid)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    known public.sessions;
BEGIN
    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_token;
    PERFORM FROM public.users u WHERE u.id = known.user_id FOR NO KEY UPDATE;
    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_token FOR UPDATE;
    step := public.session_step(known, p_idle, p_seller_idle);
    IF step <> 'ready' THEN
        step := CASE step WHEN 'idle' THEN 'expired' ELSE step END;
        RETURN;
    ELSIF NOT public.proof_is_recent(known) THEN
        outcome := 'stale';
        RETURN;
    END IF;
    UPDATE public.totp_factors f SET codes_saved_at = NULL
        WHERE f.user_id = known.user_id AND f.activated_at IS NOT NULL;
    IF NOT FOUND THEN
        outcome := 'none';
        RETURN;
    END IF;
    PERFORM public.replace_recovery_codes(known.user_id, p_codes);
    PERFORM public.record_account_event(known.user_id, 'factor.codes_renewed', 'succeeded', known.id, p_correlation);
    message := public.queue_notice(known.user_id, 'codes_renewed');
    outcome := 'renewed';
END $$
"""

# Quem precisa do fator em qualquer empresa não o remove, nem estando em outra: a pessoa e a senha são uma só.
_REMOVE = """
CREATE FUNCTION remove_factor(p_token bytea, p_new_token bytea, p_idle integer, p_seller_idle integer,
                              p_correlation uuid, OUT step text, OUT outcome text, OUT message uuid)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    known public.sessions;
BEGIN
    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_token;
    PERFORM FROM public.users u WHERE u.id = known.user_id FOR NO KEY UPDATE;
    PERFORM FROM public.company_memberships m WHERE m.user_id = known.user_id ORDER BY m.company_id FOR SHARE;
    PERFORM FROM public.sessions s WHERE s.user_id = known.user_id AND s.ended_at IS NULL ORDER BY s.id FOR UPDATE;
    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_token;
    step := public.session_step(known, p_idle, p_seller_idle);
    IF step <> 'ready' THEN
        step := CASE step WHEN 'idle' THEN 'expired' ELSE step END;
        RETURN;
    ELSIF public.needs_factor(known.user_id, NULL) THEN
        PERFORM public.record_account_event(known.user_id, 'factor.disabled', 'denied', known.id, p_correlation);
        outcome := 'required';
        RETURN;
    ELSIF NOT public.proof_is_recent(known) THEN
        outcome := 'stale';
        RETURN;
    END IF;
    DELETE FROM public.totp_factors f WHERE f.user_id = known.user_id;
    IF NOT FOUND THEN
        outcome := 'none';
        RETURN;
    END IF;
    DELETE FROM public.recovery_codes r WHERE r.user_id = known.user_id;
    PERFORM public.end_sessions(known.user_id, NULL, 'access_changed', p_idle, p_seller_idle, p_correlation, known.id);
    known := public.rotate_session(known.id, p_new_token);
    PERFORM public.record_account_event(known.user_id, 'factor.disabled', 'succeeded', known.id, p_correlation);
    message := public.queue_notice(known.user_id, 'factor_disabled');
    outcome := 'removed';
    step := public.session_step(known, p_idle, p_seller_idle);
END $$
"""

_SAVED = """
CREATE FUNCTION confirm_recovery_codes(p_token bytea, p_idle integer, p_seller_idle integer) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    known public.sessions;
    current_step text;
BEGIN
    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_token;
    current_step := public.session_step(known, p_idle, p_seller_idle);
    IF current_step IN ('company', 'ready') THEN
        UPDATE public.totp_factors f SET codes_saved_at = clock_timestamp()
            WHERE f.user_id = known.user_id AND f.activated_at IS NOT NULL AND f.codes_saved_at IS NULL;
    END IF;
    RETURN CASE current_step WHEN 'idle' THEN 'expired' ELSE current_step END;
END $$
"""

_STATE = """
CREATE FUNCTION factor_state(p_user uuid, OUT enabled boolean, OUT required boolean, OUT codes_left integer,
                             OUT codes_saved boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT EXISTS (SELECT FROM public.totp_factors f WHERE f.user_id = p_user AND f.activated_at IS NOT NULL),
           public.needs_factor(p_user, NULL),
           (SELECT count(*)::integer FROM public.recovery_codes r WHERE r.user_id = p_user AND r.used_at IS NULL),
           EXISTS (SELECT FROM public.totp_factors f WHERE f.user_id = p_user AND f.codes_saved_at IS NOT NULL)
$$
"""

_LIMITS = "integer, integer"
_INTERNAL = {
    "needs_factor(uuid, uuid)": _NEEDS,
    "proof_is_recent(sessions)": _RECENT,
    "use_factor(uuid, uuid, bigint, bytea)": _USE,
    "replace_recovery_codes(uuid, bytea[])": _KEEP_CODES,
    "count_refusal(text, text, timestamptz)": _COUNT,
    "carries_link(text)": _CARRIES,
    "queue_notice(uuid, text)": _NOTIFY,
}
_FOR_API = {
    f"begin_factor_check(bytea, {_LIMITS})": _BEGIN,
    f"finish_factor_check(bytea, bytea, uuid, bigint, bytea, timestamptz, {_LIMITS}, uuid)": _FINISH,
    f"start_factor(bytea, uuid, bytea, integer, {_LIMITS})": _START,
    f"pending_factor(bytea, {_LIMITS})": _PENDING,
    f"activate_factor(bytea, bytea, uuid, bigint, bytea[], {_LIMITS}, uuid)": _ACTIVATE,
    f"renew_recovery_codes(bytea, bytea[], {_LIMITS}, uuid)": _RENEW_CODES,
    f"remove_factor(bytea, bytea, {_LIMITS}, uuid)": _REMOVE,
    f"confirm_recovery_codes(bytea, {_LIMITS})": _SAVED,
    "factor_state(uuid)": _STATE,
}
_PREPARE_CALL = "prepare_email(uuid, bytea)"
_OLD_END = "end_sessions(uuid, uuid, text, integer, integer, uuid)"
_NEW_END = "end_sessions(uuid, uuid, text, integer, integer, uuid, uuid)"
_BEGIN_ACCEPTANCE = "begin_acceptance(bytea, uuid)"
_OLD_ACCEPT = "finish_acceptance(bytea, text, text, text, uuid)"
_NEW_ACCEPT = "finish_acceptance(bytea, text, text, text, uuid, uuid, bigint)"


def _previous(number: str):
    return context.script.get_revision(number).module


def _changed(statement: str, *changes: tuple[str, str]) -> str:
    """Como na 0014: um trecho que não exista mais, ou que apareça duas vezes, para a migração."""
    for old, new in changes:
        if statement.count(old) != 1:
            raise RuntimeError("A função anterior mudou: confira a migração 0015.")
        statement = statement.replace(old, new)
    return statement


def _again(statement: str) -> str:
    return statement.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION")


def _new(statement: str) -> str:
    return statement.replace("CREATE OR REPLACE FUNCTION", "CREATE FUNCTION")


def _grant(names: list[str], role: str | None = None) -> None:
    op.execute(f"REVOKE EXECUTE ON FUNCTION {', '.join(names)} FROM PUBLIC")
    if role:
        op.execute(f"GRANT EXECUTE ON FUNCTION {', '.join(names)} TO {role}")


def _swap(old: str, statement: str, new: str, role: str | None = None) -> None:
    """A resposta ou os argumentos mudam, então não basta CREATE OR REPLACE."""
    op.execute(f"DROP FUNCTION {old}")
    op.execute(_new(statement))
    _grant([new], role)


def _check(name: str, table: str, condition: str) -> None:
    op.drop_constraint(op.f(name), table, type_="check")
    op.create_check_constraint(op.f(name), table, condition)


def _allow(purposes: str, kinds: str, actions: str) -> None:
    _check("ck_password_attempts_purpose_known", "password_attempts", f"purpose::text IN ({purposes})")
    _check("ck_outgoing_emails_kind_known", "outgoing_emails", f"kind::text IN ({kinds})")
    _check("ck_account_events_action_known", "account_events", f"action::text IN ({actions})")


_PURPOSES = "'invitation', 'sign_in', 'reauthentication'"
_ENTERED = "IN ('email', 'company', 'ready')"
_ALIVE = "IN ('email', 'second_factor', 'enrollment', 'company', 'ready')"


def _sessions() -> list[str]:
    step, read, _ = _previous("0014")._sessions()
    return [
        _changed(
            step,
            (
                "        RETURN 'email';\n    END IF;\n",
                "        RETURN 'email';\n    END IF;\n"
                "    -- Quem tem o fator o apresenta em qualquer empresa, mesmo que nenhuma o exija.\n"
                "    IF EXISTS (SELECT FROM public.totp_factors f "
                "WHERE f.user_id = p_session.user_id AND f.activated_at IS NOT NULL) THEN\n"
                "        IF p_session.factor_confirmed_at IS NULL THEN\n"
                "            RETURN 'second_factor';\n"
                "        END IF;\n"
                "    ELSIF public.needs_factor(p_session.user_id, p_session.company_id) THEN\n"
                "        RETURN 'enrollment';\n"
                "    END IF;\n",
            ),
        ),
        read.replace(_ENTERED, _ALIVE),
        # Quem está cadastrando o fator também pode precisar digitar a senha de novo.
        _again(
            _changed(
                _previous("0013")._BEGIN_REAUTHENTICATION,
                ("IF step NOT IN ('company', 'ready') THEN", "IF step NOT IN ('enrollment', 'company', 'ready') THEN"),
            )
        ),
        # Uma sessão de B sem o fator não vira uma sessão de A, se A o exige: a senha é pedida de novo, e a
        # sessão nova passa pelo cadastro.
        _changed(
            _previous("0012")._CHOOSE,
            (
                "IF link.user_id IS NULL OR link.access_since >= known.password_confirmed_at THEN",
                "IF link.user_id IS NULL OR link.access_since >= known.password_confirmed_at\n"
                "        OR (known.factor_confirmed_at IS NULL AND public.needs_factor(known.user_id, p_company)) THEN",
            ),
        ),
    ]


def _end_sessions() -> str:
    """Com a sessão que continua, para quem muda a própria conta."""
    everyone = "    s.ended_at IS NULL AND s.expires_at > clock_timestamp()\n"
    statement = _changed(
        _previous("0011")._END,
        ("p_correlation uuid) RETURNS integer", "p_correlation uuid, p_keep uuid DEFAULT NULL) RETURNS integer"),
    )
    if statement.count(everyone) != 2:
        raise RuntimeError("A função anterior mudou: confira a migração 0015.")
    return statement.replace(everyone, everyone + "    AND (p_keep IS NULL OR s.id <> p_keep)\n")


def _acceptance() -> tuple[str, str]:
    _, begin, finish = _previous("0014")._acceptance()
    return (
        _changed(
            begin,
            (
                "wait_seconds integer, password_hash text)",
                "wait_seconds integer, password_hash text, started_at timestamptz, person uuid,\n"
                "               factor uuid, secret bytea, key_version smallint)",
            ),
            (
                "                JOIN public.users u ON u.id = c.user_id WHERE u.email = inv.email;\n",
                "                JOIN public.users u ON u.id = c.user_id WHERE u.email = inv.email;\n"
                "            started_at := clock_timestamp();\n"
                "            SELECT f.user_id, f.id, f.secret, f.key_version INTO person, factor, secret, key_version\n"
                "                FROM public.totp_factors f JOIN public.users u ON u.id = f.user_id\n"
                "                WHERE u.email = inv.email AND f.activated_at IS NOT NULL;\n",
            ),
        ),
        _changed(
            finish,
            (
                "p_correlation uuid)",
                "p_correlation uuid,\n                                  p_factor uuid, p_counter bigint)",
            ),
            ("    identified boolean;\n", "    identified boolean;\n    refusal text := 'refused';\n"),
            # Só depois da senha certa: antes, a resposta diria a quem tem o link que a conta existe.
            (
                "    IF NOT identified THEN\n",
                "    IF identified AND p_new_hash IS NULL AND EXISTS (\n"
                "        SELECT FROM public.totp_factors f WHERE f.user_id = person.id AND f.activated_at IS NOT NULL) "
                "THEN\n"
                "        refusal := CASE WHEN p_factor IS NULL THEN 'factor_required'\n"
                "                        ELSE public.use_factor(person.id, p_factor, p_counter, NULL) END;\n"
                "        IF refusal IN ('factor_required', 'reused') THEN\n"
                "            PERFORM public.clear_attempts('invitation', inv.email);\n"
                "            RETURN CASE refusal WHEN 'reused' THEN 'factor_reused' ELSE refusal END;\n"
                "        END IF;\n"
                "        identified := refusal = 'proven';\n"
                "        refusal := 'factor_refused';\n"
                "    END IF;\n"
                "    IF NOT identified THEN\n",
            ),
            ("        RETURN 'refused';\n", "        RETURN refusal;\n"),
        ),
    )


def upgrade() -> None:
    op.execute("LOCK TABLE users, sessions, password_attempts, outgoing_emails IN ACCESS EXCLUSIVE MODE")
    now = sa.text("clock_timestamp()")
    op.create_table(
        "totp_factors",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("secret", sa.LargeBinary(), nullable=False),
        sa.Column("key_version", sa.SmallInteger(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=now, nullable=False),
        sa.Column("activated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_counter", sa.BigInteger(), nullable=True),
        sa.Column("consecutive_refusals", sa.Integer(), server_default="0", nullable=False),
        sa.Column("codes_saved_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "(activated_at IS NULL) = (last_counter IS NULL)", name=op.f("ck_totp_factors_active_with_counter")
        ),
        # O segredo em texto tem 32 letras; cifrado, passa de 100 bytes.
        sa.CheckConstraint("octet_length(secret) >= 100", name=op.f("ck_totp_factors_secret_is_sealed")),
        sa.CheckConstraint("key_version >= 1", name=op.f("ck_totp_factors_key_version_positive")),
        sa.CheckConstraint("consecutive_refusals >= 0", name=op.f("ck_totp_factors_refusals_counted")),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_totp_factors_users"), ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_totp_factors")),
    )
    for name, condition in (("active", "activated_at IS NOT NULL"), ("pending", "activated_at IS NULL")):
        op.create_index(
            f"uq_totp_factors_one_{name}", "totp_factors", ["user_id"], unique=True, postgresql_where=sa.text(condition)
        )
    op.create_table(
        "recovery_codes",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("code_hash", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=now, nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("octet_length(code_hash) = 32", name=op.f("ck_recovery_codes_code_is_hashed")),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_recovery_codes_users"), ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("user_id", "code_hash", name=op.f("pk_recovery_codes")),
    )
    for table in ("totp_factors", "recovery_codes"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.add_column("sessions", sa.Column("factor_confirmed_at", sa.DateTime(timezone=True), nullable=True))
    # Toda sessão nova pede o fator de novo. Por isso, comparar `access_since` com a hora da senha já basta.
    op.create_check_constraint(
        op.f("ck_sessions_factor_after_password"), "sessions", "factor_confirmed_at >= password_confirmed_at"
    )
    _allow(f"{_PURPOSES}, 'second_factor'", f"{_LINKS}, {_NOTICES}", f"{_previous('0014')._ACTIONS}, {_ACTIONS}")

    for functions, role in ((_INTERNAL, None), (_FOR_API, _API)):
        for statement in functions.values():
            op.execute(statement)
        _grant(list(functions), role)
    _swap(_OLD_END, _end_sessions(), _NEW_END)
    _swap(_PREPARE_CALL, _PREPARE, _PREPARE_CALL, _WORKER)
    # Os avisos ficam fora da contagem de links por dia.
    counted = "e.email = p_email AND e.created_at > yesterday"
    op.execute(_again(_changed(_previous("0014")._QUEUE, (counted, f"{counted} AND public.carries_link(e.kind)"))))
    begin, finish = _acceptance()
    _swap(_BEGIN_ACCEPTANCE, begin, _BEGIN_ACCEPTANCE, _API)
    _swap(_OLD_ACCEPT, finish, _NEW_ACCEPT, _API)
    for statement in (_REFUSE, _RECORD_DELIVERY, *_sessions()):
        op.execute(statement)


def downgrade() -> None:
    # Voltar deixaria entrar só com a senha quem hoje precisa do segundo fator.
    if op.get_bind().scalar(sa.text("SELECT count(*) FROM totp_factors WHERE activated_at IS NOT NULL")):
        raise RuntimeError("Há segundos fatores ativos, que esta volta apagaria. Restaure um backup anterior.")
    op.execute("LOCK TABLE users, sessions, password_attempts, outgoing_emails IN ACCESS EXCLUSIVE MODE")
    before = _previous("0014")
    _, begin, finish = before._acceptance()
    _swap(_NEW_ACCEPT, finish, _OLD_ACCEPT, _API)
    _swap(_BEGIN_ACCEPTANCE, begin, _BEGIN_ACCEPTANCE, _API)
    _swap(_PREPARE_CALL, before._PREPARE, _PREPARE_CALL, _WORKER)
    _swap(_NEW_END, _previous("0011")._END, _OLD_END)
    step, read, _ = before._sessions()
    for statement in (
        step,
        read,
        _previous("0012")._CHOOSE,
        _again(_previous("0013")._BEGIN_REAUTHENTICATION),
        _again(_previous("0013")._REFUSE),
        _again(before._QUEUE),
        _again(before._RECORD_DELIVERY),
    ):
        op.execute(statement)
    op.execute(f"DROP FUNCTION {', '.join([*_FOR_API, *_INTERNAL])}")

    op.execute("ALTER TABLE account_events DISABLE TRIGGER append_only")
    op.execute("DELETE FROM account_events WHERE action LIKE 'factor.%'")
    op.execute("ALTER TABLE account_events ENABLE TRIGGER append_only")
    op.execute(f"DELETE FROM outgoing_emails WHERE kind::text IN ({_NOTICES})")  # noqa: S608
    op.execute("DELETE FROM password_attempts WHERE purpose = 'second_factor'")
    _allow(_PURPOSES, _LINKS, before._ACTIONS)
    op.drop_constraint(op.f("ck_sessions_factor_after_password"), "sessions", type_="check")
    op.drop_column("sessions", "factor_confirmed_at")
    op.drop_table("recovery_codes")
    op.drop_table("totp_factors")
