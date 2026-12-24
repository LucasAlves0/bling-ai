"""Gestão da equipe, das próprias sessões e do próprio e-mail. Desenho em docs/ACCESS.md.

Revisão: 0019
Anterior: 0018

As mudanças de perfil e de unidade continuam sendo gravações comuns da API, limitadas pelas políticas da 0005.
Aqui entram a trava que as coloca em fila, a regra de que gerentes e vendedores têm uma unidade, e o que mexe em
sessões ou em mensagens, tabelas que a API não alcança.

`mark_access_change` e `close_session` são refeitas. A primeira passa a aceitar que `access_since` avance, sempre para
o instante da gravação: encerrar as sessões de alguém pede a senha de novo para entrar nesta empresa. A segunda trava
a pessoa antes da sessão, como as demais.
"""

from alembic import context, op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None

_API = "bling_ai_api"
_AUDITED = "'membership.units_changed', 'membership.permissions_changed', 'membership.sessions_closed'"
_ACTIONS = "'email.change_requested', 'email.changed'"

# --- regras, sem acesso para a API --------------------------------------------------------------

# Conferida no fim da transação, para trocar de unidade em qualquer ordem. A trava da empresa coloca em fila duas
# mudanças que, juntas, deixariam alguém sem unidade. Sem pessoa no contexto, é o aceite ou um comando local.
_KEEP_A_UNIT = """
CREATE FUNCTION keep_a_unit() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    company uuid := NEW.company_id;
BEGIN
    IF public.actor_company() IS NULL THEN
        RETURN NULL;
    END IF;
    PERFORM FROM public.companies c WHERE c.id = company FOR NO KEY UPDATE;
    IF EXISTS (
        SELECT FROM public.company_memberships m
        WHERE m.company_id = company AND m.deactivated_at IS NULL AND m.role::text IN ('manager', 'seller')
          AND CASE TG_TABLE_NAME WHEN 'units' THEN EXISTS (
                  SELECT FROM public.unit_memberships l
                  WHERE l.unit_id = (to_jsonb(NEW) ->> 'id')::uuid AND l.user_id = m.user_id
                    AND l.deactivated_at IS NULL)
              ELSE m.user_id = (to_jsonb(NEW) ->> 'user_id')::uuid END
          AND NOT EXISTS (
              SELECT FROM public.unit_memberships l JOIN public.units n ON n.id = l.unit_id
              WHERE l.company_id = company AND l.user_id = m.user_id
                AND l.deactivated_at IS NULL AND n.deactivated_at IS NULL)
    ) THEN
        RAISE EXCEPTION 'Gerentes e vendedores precisam de uma unidade ativa.'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'member_keeps_a_unit';
    END IF;
    RETURN NULL;
END $$
"""

_TRIGGERS = {
    "units": "UPDATE OF deactivated_at ON units",
    "unit_memberships": "UPDATE OF deactivated_at ON unit_memberships",
    "company_memberships": "UPDATE OF role, deactivated_at ON company_memberships",
}
_WHEN = {
    "units": "NEW.deactivated_at IS NOT NULL AND OLD.deactivated_at IS NULL",
    "unit_memberships": "NEW.deactivated_at IS NOT NULL AND OLD.deactivated_at IS NULL",
    "company_memberships": "NEW.deactivated_at IS NULL AND (NEW.role <> OLD.role OR OLD.deactivated_at IS NOT NULL)",
}

# Quem pede uma data maior recebe a de agora; uma data menor é ignorada, como antes. Nada a faz recuar.
_MOVE_DATE = (
    "    ELSE\n        NEW.access_since := OLD.access_since;",
    "    ELSIF NEW.access_since > OLD.access_since THEN\n        NEW.access_since := clock_timestamp();\n"
    "    ELSE\n        NEW.access_since := OLD.access_since;",
)

# A trilha da conta aponta para a pessoa, e gravá-la pede uma trava nela. Com a sessão já travada, a ordem seria a
# contrária da de quem confirma um e-mail novo, e as duas operações se travariam.
_PERSON_FIRST = (
    "BEGIN\n    SELECT * INTO known FROM public.sessions s WHERE s.id = leaving FOR UPDATE;",
    "BEGIN\n    PERFORM FROM public.users u\n"
    "        WHERE u.id = (SELECT s.user_id FROM public.sessions s WHERE s.id = leaving)\n"
    "        FOR KEY SHARE;\n    SELECT * INTO known FROM public.sessions s WHERE s.id = leaving FOR UPDATE;",
)

# --- API: gestão da equipe ----------------------------------------------------------------------

# Uma mudança por vez em cada empresa. A ordem é a de sempre: a pessoa, os vínculos e a empresa. Quem chama relê o
# próprio perfil em seguida: ele pode ter mudado enquanto esperava.
_LOCK = """
CREATE FUNCTION lock_for_change(p_user uuid, p_unit uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    company uuid := public.actor_company();
BEGIN
    PERFORM FROM public.users u WHERE u.id = p_user FOR KEY SHARE;
    PERFORM FROM public.company_memberships m
        WHERE m.company_id = company AND (
            m.user_id = p_user
            OR m.user_id = nullif(current_setting('app.user_id', true), '')::uuid
            OR m.user_id IN (SELECT l.user_id FROM public.unit_memberships l
                             WHERE l.company_id = company AND l.unit_id = p_unit AND l.deactivated_at IS NULL))
        ORDER BY m.user_id FOR NO KEY UPDATE;
    PERFORM FROM public.companies c WHERE c.id = company FOR NO KEY UPDATE;
END $$
"""

# As sessões que estão nesta empresa, e as que ainda não escolheram nenhuma. Só as primeiras são contadas: as outras
# indicariam a quem administra que a pessoa participa de outra empresa. Uma sessão aberta em outra empresa continua
# lá, mas a data nova do vínculo exige a senha de novo para entrar nesta.
_CLOSE_MEMBER = """
CREATE FUNCTION close_member_sessions(p_user uuid, p_idle integer, p_seller_idle integer, p_correlation uuid)
RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    company uuid := public.actor_company();
    target text;
    total integer;
BEGIN
    SELECT m.role INTO target FROM public.company_memberships m
        WHERE m.company_id = company AND m.user_id = p_user AND m.deactivated_at IS NULL;
    IF target IS NULL OR NOT (public.actor_role() = 'owner'
                              OR (public.actor_role() = 'admin' AND target IN ('manager', 'seller'))) THEN
        RAISE EXCEPTION 'Pessoa fora do alcance.' USING ERRCODE = 'insufficient_privilege';
    END IF;
    SELECT count(*) INTO total FROM public.sessions s
        WHERE s.user_id = p_user AND s.company_id = company AND s.ended_at IS NULL
          AND s.expires_at > clock_timestamp() AND NOT public.session_is_idle(s, p_idle, p_seller_idle);
    PERFORM public.end_sessions(p_user, company, 'access_changed', p_idle, p_seller_idle, p_correlation);
    UPDATE public.company_memberships m SET access_since = clock_timestamp()
        WHERE m.company_id = company AND m.user_id = p_user;
    RETURN total;
END $$
"""

# --- API: as próprias sessões -------------------------------------------------------------------

_OWN_SESSIONS = """
CREATE FUNCTION own_sessions(p_token bytea, p_idle integer, p_seller_idle integer)
RETURNS TABLE (session_id uuid, step text, company text, created_at timestamptz, last_activity_at timestamptz,
               this_one boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    WITH me AS (
        SELECT s.id, s.user_id FROM public.sessions s
        WHERE s.token_hash = p_token AND public.session_step(s, p_idle, p_seller_idle) IN ('company', 'ready')
    )
    SELECT s.id, t.step, c.name::text, s.created_at, s.last_activity_at, s.id = me.id
    FROM me JOIN public.sessions s ON s.user_id = me.user_id AND s.ended_at IS NULL
    CROSS JOIN LATERAL (SELECT public.session_step(s, p_idle, p_seller_idle)) AS t (step)
    LEFT JOIN public.companies c ON c.id = s.company_id
    WHERE t.step NOT IN ('none', 'ended', 'expired', 'idle')
    ORDER BY s.id = me.id DESC, s.last_activity_at DESC, s.id
$$
"""

# 'gone': já tinha terminado, ou não é desta pessoa. As duas respostas são iguais.
_CLOSE_OWN = """
CREATE FUNCTION close_own_session(p_token bytea, p_session uuid, p_idle integer, p_seller_idle integer,
                                  p_correlation uuid, OUT step text, OUT outcome text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    known public.sessions;
    target public.sessions;
BEGIN
    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_token;
    PERFORM FROM public.users u WHERE u.id = known.user_id FOR SHARE;
    PERFORM FROM public.sessions s WHERE s.id IN (known.id, p_session) AND s.user_id = known.user_id
        ORDER BY s.id FOR UPDATE;
    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_token;
    step := public.session_step(known, p_idle, p_seller_idle);
    IF step NOT IN ('company', 'ready') THEN
        step := CASE step WHEN 'idle' THEN 'expired' ELSE step END;
        RETURN;
    END IF;
    SELECT * INTO target FROM public.sessions s
        WHERE s.id = p_session AND s.user_id = known.user_id AND s.id <> known.id;
    IF target.id IS NULL OR public.session_step(target, p_idle, p_seller_idle) IN ('none', 'ended', 'expired', 'idle')
    THEN
        outcome := 'gone';
        RETURN;
    END IF;
    UPDATE public.sessions s SET ended_at = clock_timestamp(), end_reason = 'signed_out' WHERE s.id = target.id;
    PERFORM public.record_account_event(known.user_id, 'session.closed', 'succeeded', target.id, p_correlation);
    outcome := 'closed';
END $$
"""

# --- API: o próprio e-mail ----------------------------------------------------------------------

# O endereço atual continua valendo até o novo ser comprovado. Se o novo já é de outra conta, o pedido é gravado do
# mesmo jeito e o worker não envia nada: quem pediu não descobre quem tem conta aqui.
_REQUEST_CHANGE = """
CREATE FUNCTION request_email_change(p_token bytea, p_email text, p_hours integer, p_idle integer,
                                     p_seller_idle integer, p_correlation uuid, OUT step text, OUT outcome text,
                                     OUT wait_seconds integer, OUT message uuid)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    known public.sessions;
    owner public.users;
    latest timestamptz;
    today integer;
BEGIN
    wait_seconds := 0;
    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_token;
    SELECT * INTO owner FROM public.users u WHERE u.id = known.user_id FOR NO KEY UPDATE;
    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_token;
    step := public.session_step(known, p_idle, p_seller_idle);
    IF step NOT IN ('company', 'ready') THEN
        step := CASE step WHEN 'idle' THEN 'expired' ELSE step END;
        RETURN;
    ELSIF NOT public.proof_is_recent(known) THEN
        outcome := 'stale';
        RETURN;
    ELSIF p_email = owner.email THEN
        outcome := 'same';
        RETURN;
    END IF;
    SELECT max(e.created_at), count(*) INTO latest, today FROM public.outgoing_emails e
        WHERE e.user_id = owner.id AND e.kind = 'change_email'
          AND e.created_at > clock_timestamp() - interval '24 hours';
    IF latest > clock_timestamp() - interval '1 minute' THEN
        outcome := 'wait';
        wait_seconds := ceil(extract(epoch FROM latest + interval '1 minute' - clock_timestamp()));
        RETURN;
    END IF;
    IF today < 10 THEN
        message := public.queue_email('change_email', owner.id, NULL, p_email,
                                      clock_timestamp() + p_hours * interval '1 hour');
    END IF;
    IF message IS NULL THEN
        outcome := 'limit';
        RETURN;
    END IF;
    PERFORM public.record_account_event(owner.id, 'email.change_requested', 'succeeded', known.id, p_correlation);
    outcome := 'queued';
END $$
"""

# Como em `prove_email`, o link só vale na sessão da própria pessoa. FOR UPDATE, e não NO KEY: o endereço é único, e
# o PostgreSQL pediria a trava maior no meio do caminho.
_CONFIRM_CHANGE = """
CREATE FUNCTION confirm_email_change(p_token bytea, p_new_token bytea, p_code bytea, p_idle integer,
                                     p_seller_idle integer, p_correlation uuid, OUT step text, OUT outcome text,
                                     OUT message uuid)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    known public.sessions;
    owner public.users;
    asked public.outgoing_emails;
BEGIN
    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_token;
    SELECT * INTO owner FROM public.users u WHERE u.id = known.user_id FOR UPDATE;
    PERFORM FROM public.sessions s WHERE s.user_id = owner.id AND s.ended_at IS NULL ORDER BY s.id FOR UPDATE;
    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_token;
    step := public.session_step(known, p_idle, p_seller_idle);
    IF step NOT IN ('company', 'ready') THEN
        step := CASE step WHEN 'idle' THEN 'expired' ELSE step END;
        RETURN;
    END IF;
    PERFORM FROM public.outgoing_emails e
        WHERE e.id = (public.email_of_code(p_code, 'change_email')).id FOR UPDATE;
    asked := public.email_of_code(p_code, 'change_email');
    IF asked.id IS NULL OR asked.user_id <> owner.id THEN
        outcome := 'invalid';
        RETURN;
    ELSIF asked.closed_at IS NOT NULL OR asked.expires_at <= clock_timestamp() THEN
        outcome := 'expired';
        RETURN;
    END IF;
    BEGIN
        -- O aviso sai para o endereço que está deixando de valer: por isso, antes da troca.
        message := public.queue_notice(owner.id, 'email_changed');
        UPDATE public.users u SET email = asked.email, email_verified_at = clock_timestamp(), updated_at = now()
            WHERE u.id = owner.id;
    EXCEPTION WHEN unique_violation THEN
        -- Alguém criou uma conta com ele depois do pedido. O bloco desfez também o aviso.
        message := NULL;
        UPDATE public.outgoing_emails e SET closed_at = clock_timestamp(), close_reason = 'cancelled'
            WHERE e.id = asked.id;
        outcome := 'taken';
        RETURN;
    END;
    UPDATE public.outgoing_emails e SET closed_at = clock_timestamp(),
        close_reason = CASE WHEN e.id = asked.id THEN 'used' ELSE 'cancelled' END
        WHERE e.user_id = owner.id AND e.closed_at IS NULL AND public.carries_link(e.kind);
    PERFORM public.end_sessions(owner.id, NULL, 'access_changed', p_idle, p_seller_idle, p_correlation, known.id);
    known := public.rotate_session(known.id, p_new_token);
    PERFORM public.record_account_event(owner.id, 'email.changed', 'succeeded', known.id, p_correlation);
    outcome := 'changed';
    step := public.session_step(known, p_idle, p_seller_idle);
END $$
"""

_CANCEL_CHANGE = """
CREATE FUNCTION cancel_email_change(p_token bytea, p_idle integer, p_seller_idle integer, OUT step text,
                                    OUT cancelled boolean)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    known public.sessions;
BEGIN
    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_token;
    PERFORM FROM public.users u WHERE u.id = known.user_id FOR SHARE;
    -- De novo, depois de esperar: outro aparelho pode ter confirmado a troca e encerrado esta sessão.
    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_token;
    step := public.session_step(known, p_idle, p_seller_idle);
    cancelled := false;
    IF step IN ('company', 'ready') THEN
        UPDATE public.outgoing_emails e SET closed_at = clock_timestamp(), close_reason = 'cancelled'
            WHERE e.user_id = known.user_id AND e.kind = 'change_email' AND e.closed_at IS NULL;
        cancelled := FOUND;
    END IF;
    step := CASE step WHEN 'idle' THEN 'expired' ELSE step END;
END $$
"""

# Sem a situação do envio: ela diria, com o tempo, se o endereço já é de outra conta.
_PENDING_CHANGE = """
CREATE FUNCTION pending_email_change(p_user uuid, OUT email text, OUT expires_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT e.email, e.expires_at FROM public.outgoing_emails e
    WHERE e.user_id = p_user AND e.kind = 'change_email' AND e.closed_at IS NULL AND e.expires_at > clock_timestamp()
$$
"""

_FOR_API = {
    "lock_for_change(uuid, uuid)": _LOCK,
    "close_member_sessions(uuid, integer, integer, uuid)": _CLOSE_MEMBER,
    "own_sessions(bytea, integer, integer)": _OWN_SESSIONS,
    "close_own_session(bytea, uuid, integer, integer, uuid)": _CLOSE_OWN,
    "request_email_change(bytea, text, integer, integer, integer, uuid)": _REQUEST_CHANGE,
    "confirm_email_change(bytea, bytea, bytea, integer, integer, uuid)": _CONFIRM_CHANGE,
    "cancel_email_change(bytea, integer, integer)": _CANCEL_CHANGE,
    "pending_email_change(uuid)": _PENDING_CHANGE,
}


def _previous(number: str):
    return context.script.get_revision(number).module


def _mail_functions() -> tuple[str, str, str]:
    """As três da 0016 que conhecem os tipos de mensagem, como estão hoje."""
    carries, queue, prepare, *_ = _previous("0016")._replaced()
    return carries, queue, prepare


def _changed_mail() -> tuple[str, ...]:
    change = _previous("0016")._changed
    carries, queue, prepare = _mail_functions()
    return (
        change(carries, ("'verify', 'reset'", "'verify', 'reset', 'change_email'")),
        # Contado à parte: pedir a troca para o endereço de alguém não gasta a cota de convites dele.
        change(
            queue,
            (
                "AND e.kind::text IN ('invitation', 'verify')",
                "AND e.kind::text IN ('invitation', 'verify', 'change_email')\n"
                "          AND (e.kind = 'change_email') = (p_kind = 'change_email')",
            ),
        ),
        change(
            prepare,
            (
                "    END IF;\n    IF NOT valid THEN",
                "    ELSIF valid AND message.kind = 'change_email' THEN\n"
                "        valid := EXISTS (SELECT FROM public.users u WHERE u.id = message.user_id\n"
                "                         AND u.deactivated_at IS NULL)\n"
                "                 AND NOT EXISTS (SELECT FROM public.users u WHERE u.email = message.email);\n"
                "    END IF;\n    IF NOT valid THEN",
            ),
        ),
    )


def _replaced_here() -> tuple[tuple[str, str], tuple[str, str]]:
    """As duas funções de antes, cada uma com o trecho que muda."""
    return (_previous("0012")._MARK, _MOVE_DATE), (_previous("0011")._CLOSE, _PERSON_FIRST)


def _allow(kinds: str, account: str, administrative: str) -> None:
    check = _previous("0016")._check
    check("ck_outgoing_emails_kind_known", "outgoing_emails", f"kind::text IN ({kinds})")
    check("ck_account_events_action_known", "account_events", f"action::text IN ({account})")
    check("ck_audit_events_action_known", "audit_events", f"action::text IN ({administrative})")


def _known() -> tuple[str, str, str]:
    recovery, restored = _previous("0016"), _previous("0017")
    return (
        f"{recovery._kinds()}, 'reset', {recovery._NOTICES}",
        f"{recovery._actions()}, {recovery._ACTIONS}",
        f"{restored._OLD}, {restored._NEW}",
    )


def upgrade() -> None:
    kinds, account, administrative = _known()
    _allow(f"{kinds}, 'change_email', 'email_changed'", f"{account}, {_ACTIONS}", f"{administrative}, {_AUDITED}")
    recovery = _previous("0016")
    for statement, change in _replaced_here():
        op.execute(recovery._again(recovery._changed(statement, change)))
    for statement in _changed_mail():
        op.execute(statement)
    op.execute(_KEEP_A_UNIT)
    op.execute("REVOKE EXECUTE ON FUNCTION keep_a_unit() FROM PUBLIC")
    for table, event in _TRIGGERS.items():
        op.execute(
            f"CREATE CONSTRAINT TRIGGER keep_a_unit AFTER {event} DEFERRABLE INITIALLY DEFERRED "
            f"FOR EACH ROW WHEN ({_WHEN[table]}) EXECUTE FUNCTION keep_a_unit()"
        )
    for statement in _FOR_API.values():
        op.execute(statement)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {', '.join(_FOR_API)} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {', '.join(_FOR_API)} TO {_API}")


def downgrade() -> None:
    op.execute(f"DROP FUNCTION {', '.join(_FOR_API)}")
    for table in _TRIGGERS:
        op.execute(f"DROP TRIGGER keep_a_unit ON {table}")
    op.execute("DROP FUNCTION keep_a_unit()")
    for statement, _ in _replaced_here():
        op.execute(_previous("0016")._again(statement))
    for statement in _mail_functions():
        op.execute(statement)
    op.execute("DELETE FROM outgoing_emails WHERE kind::text IN ('change_email', 'email_changed')")
    op.execute("ALTER TABLE account_events DISABLE TRIGGER append_only")
    op.execute(f"DELETE FROM account_events WHERE action::text IN ({_ACTIONS})")  # noqa: S608 (só constantes daqui)
    op.execute("ALTER TABLE account_events ENABLE TRIGGER append_only")
    # A trilha administrativa não é apagada: com uma das ações novas, o próprio banco recusa a regra antiga.
    _allow(*_known())
