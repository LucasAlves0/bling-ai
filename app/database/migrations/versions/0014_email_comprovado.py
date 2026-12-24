"""E-mail comprovado: os links passam a ser enviados, e ninguém além do destinatário os recebe.

Revisão: 0014
Anterior: 0013

O código deixa de nascer com o convite. A API pede uma mensagem, o worker sorteia o código na hora de
enviar, e o banco guarda só o hash. Cada pedido é uma geração: repetir o envio dela troca o código e ainda
aceita o anterior, porque a primeira mensagem pode ter chegado. Um pedido novo encerra a geração inteira.

Os convites pendentes são cancelados: quem os emitiu tem o link, então ele não comprova nada. Nenhuma
conta existente é marcada como comprovada. Desenho em docs/AUTHENTICATION.md.
"""

import sqlalchemy as sa
from alembic import context, op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None

_API, _WORKER = "bling_ai_api", "bling_ai_worker"
_ACTIONS = (
    "'session.opened', 'session.company_chosen', 'session.closed', 'session.all_closed', 'session.revoked', "
    "'email.verified'"
)
_OLD_ACTIONS = "'session.opened', 'session.company_chosen', 'session.closed', 'session.all_closed', 'session.revoked'"
_ACTION_KNOWN = "ck_account_events_action_known"

# --- mensagens, sem acesso para a API nem para o worker -----------------------------------------

# Dez mensagens com link por dia para o mesmo endereço, e cem convites por empresa: a aplicação não pode
# servir para encher a caixa de alguém. NULL é a recusa. A trava faz dois pedidos contarem um de cada vez.
_QUEUE = """
CREATE FUNCTION queue_email(p_kind text, p_user uuid, p_invitation uuid, p_email text, p_expires_at timestamptz)
RETURNS uuid LANGUAGE plpgsql SET search_path = '' AS $$
DECLARE
    long_gone timestamptz := clock_timestamp() - interval '31 days';
    yesterday timestamptz := clock_timestamp() - interval '24 hours';
    company uuid;
    created uuid;
BEGIN
    DELETE FROM public.outgoing_emails e WHERE e.id IN (
        SELECT o.id FROM public.outgoing_emails o WHERE o.expires_at < long_gone LIMIT 100 FOR UPDATE SKIP LOCKED);
    SELECT i.company_id INTO company FROM public.invitations i WHERE i.id = p_invitation;
    IF company IS NOT NULL THEN
        PERFORM pg_advisory_xact_lock(hashtextextended('outgoing_emails.company.' || company, 0));
        IF (SELECT count(*) FROM public.outgoing_emails e JOIN public.invitations i ON i.id = e.invitation_id
            WHERE i.company_id = company AND e.created_at > yesterday) >= 100 THEN
            RETURN NULL;
        END IF;
    END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended('outgoing_emails.address.' || p_email, 0));
    IF (SELECT count(*) FROM public.outgoing_emails e
        WHERE e.email = p_email AND e.created_at > yesterday) >= 10 THEN
        RETURN NULL;
    END IF;
    UPDATE public.outgoing_emails e SET closed_at = clock_timestamp(), close_reason = 'replaced'
        WHERE e.closed_at IS NULL AND e.kind = p_kind
          AND (e.user_id = p_user OR e.invitation_id = p_invitation);
    INSERT INTO public.outgoing_emails (kind, user_id, invitation_id, email, expires_at)
        VALUES (p_kind, p_user, p_invitation, p_email, p_expires_at) RETURNING id INTO created;
    RETURN created;
END $$
"""

# A geração de um código, aberta ou não. O anterior vale enquanto a geração valer, e nem um dia a mais.
_FIND = """
CREATE FUNCTION email_of_code(p_code bytea, p_kind text) RETURNS public.outgoing_emails
LANGUAGE sql STABLE SET search_path = '' AS $$
    SELECT e.* FROM public.outgoing_emails e
    WHERE e.kind = p_kind AND (e.token_hash = p_code OR e.previous_token_hash = p_code)
$$
"""

_OF_INVITATION = """
CREATE FUNCTION invitation_of_code(p_code bytea) RETURNS uuid LANGUAGE sql STABLE SET search_path = '' AS $$
    SELECT (public.email_of_code(p_code, 'invitation')).invitation_id
$$
"""

# Fechar um convite, por qualquer caminho, inutiliza o link dele na mesma transação.
_FOLLOW_INVITATION = """
CREATE FUNCTION close_invitation_email() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
    UPDATE public.outgoing_emails e SET closed_at = clock_timestamp(),
        close_reason = CASE NEW.status WHEN 'accepted' THEN 'used' ELSE 'cancelled' END
        WHERE e.invitation_id = NEW.id AND e.closed_at IS NULL;
    RETURN NULL;
END $$
"""

# Outro endereço, ou uma conta bloqueada: os links pedidos antes não servem mais.
_FOLLOW_PERSON = """
CREATE FUNCTION close_person_emails() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
    UPDATE public.outgoing_emails e SET closed_at = clock_timestamp(), close_reason = 'cancelled'
        WHERE e.user_id = NEW.id AND e.closed_at IS NULL AND e.kind = 'verify';
    RETURN NULL;
END $$
"""

# Quem mudar só o endereço, de propósito ou por engano, não leva a comprovação do anterior.
_FORGET_PROOF = """
CREATE FUNCTION forget_email_proof() RETURNS trigger LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
    IF NEW.email_verified_at IS NOT DISTINCT FROM OLD.email_verified_at THEN
        NEW.email_verified_at := NULL;
    END IF;
    RETURN NEW;
END $$
"""

# Um código novo para a mesma sessão, com os anteriores guardados só para sair. Trecho da 0012.
_ROTATE = """
CREATE FUNCTION rotate_session(p_session uuid, p_new_token bytea) RETURNS public.sessions
LANGUAGE plpgsql SET search_path = '' AS $$
DECLARE
    moment timestamptz := clock_timestamp();
    rotated public.sessions;
BEGIN
    UPDATE public.sessions s SET token_hash = p_new_token,
        (retired_token_hashes, retired_at) = (
            SELECT coalesce(array_agg(k.hash ORDER BY k.position), '{}') || s.token_hash,
                   coalesce(array_agg(k.at ORDER BY k.position), '{}') || moment
            FROM (SELECT * FROM unnest(s.retired_token_hashes, s.retired_at) WITH ORDINALITY AS r (hash, at, position)
                  WHERE r.at > moment - interval '2 minutes' ORDER BY r.position DESC LIMIT 4) AS k),
        last_activity_at = greatest(s.last_activity_at, least(moment, s.expires_at))
        WHERE s.id = p_session RETURNING * INTO rotated;
    RETURN rotated;
END $$
"""

# --- worker -------------------------------------------------------------------------------------

# Confere tudo na hora de enviar: uma tarefa atrasada não ressuscita um pedido encerrado, um convite
# cancelado nem o de quem perdeu a permissão de convidar. Fora de 'send', nada volta sobre ninguém.
_PREPARE = """
CREATE FUNCTION prepare_email(p_id uuid, p_token_hash bytea)
RETURNS TABLE (state text, kind text, email text, person text, company text, expires_at timestamptz)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    message public.outgoing_emails;
    valid boolean;
BEGIN
    SELECT * INTO message FROM public.outgoing_emails e WHERE e.id = p_id FOR UPDATE;
    valid := message.id IS NOT NULL AND message.closed_at IS NULL AND message.expires_at > clock_timestamp();
    IF valid AND message.kind = 'invitation' THEN
        valid := public.invitation_state(message.invitation_id) = 'pending';
    ELSIF valid THEN
        valid := EXISTS (SELECT FROM public.users u WHERE u.id = message.user_id AND u.deactivated_at IS NULL
                         AND u.email = message.email AND u.email_verified_at IS NULL);
    END IF;
    IF NOT valid THEN
        state := 'skip';
        RETURN NEXT;
        RETURN;
    END IF;
    UPDATE public.outgoing_emails e SET previous_token_hash = e.token_hash, token_hash = p_token_hash
        WHERE e.id = p_id;
    state := 'send';
    kind := message.kind;
    email := message.email;
    expires_at := message.expires_at;
    SELECT u.name INTO person FROM public.users u WHERE u.id = message.user_id;
    SELECT c.name INTO company FROM public.invitations i JOIN public.companies c ON c.id = i.company_id
        WHERE i.id = message.invitation_id;
    RETURN NEXT;
END $$
"""

# Uma repetição que falhou não desfaz um envio que já deu certo.
_RECORD_DELIVERY = """
CREATE FUNCTION record_delivery(p_id uuid, p_sent boolean) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = '' AS $$
    UPDATE public.outgoing_emails e SET delivery = CASE WHEN p_sent THEN 'sent' ELSE 'failed' END,
        delivered_at = clock_timestamp()
        WHERE e.id = p_id AND e.delivery <> 'sent'
$$
"""

# --- API ----------------------------------------------------------------------------------------

# Quem convida pede o envio do próprio convite, e recebe só o identificador da mensagem.
_INVITE = """
CREATE FUNCTION request_invitation_email(p_invitation uuid) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    inv public.invitations;
BEGIN
    SELECT * INTO inv FROM public.invitations i
        WHERE i.id = p_invitation AND i.company_id = public.actor_company() AND i.status = 'pending'
          AND i.expires_at > clock_timestamp()
          AND (public.actor_role() = 'owner'
               OR (public.actor_role() = 'admin' AND i.role::text IN ('manager', 'seller')));
    IF inv.id IS NULL THEN
        RAISE EXCEPTION 'Convite fora do alcance.' USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN public.queue_email('invitation', NULL, inv.id, inv.email, inv.expires_at);
END $$
"""

# A pessoa e o endereço saem da sessão. Um pedido por minuto; 'limit' é o teto do dia.
_REQUEST_PROOF = """
CREATE FUNCTION request_email_proof(p_token bytea, p_hours integer, p_idle integer, p_seller_idle integer,
                                    OUT step text, OUT outcome text, OUT wait_seconds integer, OUT message uuid)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    known public.sessions;
    address text;
    latest timestamptz;
BEGIN
    wait_seconds := 0;
    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_token;
    step := public.session_step(known, p_idle, p_seller_idle);
    IF step <> 'email' THEN
        step := CASE step WHEN 'idle' THEN 'expired' ELSE step END;
        RETURN;
    END IF;
    SELECT u.email INTO address FROM public.users u WHERE u.id = known.user_id FOR SHARE;
    PERFORM pg_advisory_xact_lock(hashtextextended('outgoing_emails.address.' || address, 0));
    SELECT max(e.created_at) INTO latest FROM public.outgoing_emails e
        WHERE e.user_id = known.user_id AND e.kind = 'verify';
    IF latest > clock_timestamp() - interval '1 minute' THEN
        outcome := 'wait';
        wait_seconds := ceil(extract(epoch FROM latest + interval '1 minute' - clock_timestamp()));
        RETURN;
    END IF;
    message := public.queue_email('verify', known.user_id, NULL, address,
                                  clock_timestamp() + p_hours * interval '1 hour');
    outcome := CASE WHEN message IS NULL THEN 'limit' ELSE 'queued' END;
END $$
"""

# O código sozinho não basta: ele só vale na sessão da pessoa a quem foi enviado. Senão, a dona da caixa
# confirmaria, com um clique, uma conta que outra pessoa criou com o endereço dela.
_PROVE = """
CREATE FUNCTION prove_email(p_token bytea, p_new_token bytea, p_code bytea, p_idle integer, p_seller_idle integer,
                            p_correlation uuid, OUT step text, OUT outcome text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    known public.sessions;
    person public.users;
    message public.outgoing_emails;
BEGIN
    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_token;
    SELECT * INTO person FROM public.users u WHERE u.id = known.user_id FOR NO KEY UPDATE;
    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_token FOR UPDATE;
    step := public.session_step(known, p_idle, p_seller_idle);
    IF step <> 'email' THEN
        step := CASE step WHEN 'idle' THEN 'expired' ELSE step END;
        RETURN;
    END IF;
    PERFORM FROM public.outgoing_emails e WHERE e.id = (public.email_of_code(p_code, 'verify')).id FOR UPDATE;
    message := public.email_of_code(p_code, 'verify');
    IF message.id IS NULL OR message.user_id <> person.id OR message.email <> person.email THEN
        outcome := 'invalid';  -- inclusive o link de outra pessoa, sem dizer que é de outra pessoa
        RETURN;
    ELSIF message.closed_at IS NOT NULL OR message.expires_at <= clock_timestamp() THEN
        outcome := 'expired';
        RETURN;
    END IF;
    UPDATE public.outgoing_emails e SET closed_at = clock_timestamp(), close_reason = 'used' WHERE e.id = message.id;
    UPDATE public.users u SET email_verified_at = clock_timestamp(), updated_at = now() WHERE u.id = person.id;
    known := public.rotate_session(known.id, p_new_token);
    PERFORM public.record_account_event(person.id, 'email.verified', 'succeeded', known.id, p_correlation);
    outcome := 'verified';
    step := public.session_step(known, p_idle, p_seller_idle);
END $$
"""

# O que a etapa do e-mail mostra à própria pessoa. NULL: ela ainda não pediu nenhum link.
_PROOF_DELIVERY = """
CREATE FUNCTION proof_delivery(p_user uuid) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT public.delivery_state(e) FROM public.outgoing_emails e
    WHERE e.user_id = p_user AND e.kind = 'verify' ORDER BY e.id DESC LIMIT 1
$$
"""

# 'unknown': o worker está parado ou caiu no último envio. Ninguém sabe se a mensagem saiu.
_DELIVERY = """
CREATE FUNCTION delivery_state(p_message public.outgoing_emails) RETURNS text
LANGUAGE sql STABLE SET search_path = '' AS $$
    SELECT CASE WHEN p_message.delivery = 'waiting' AND p_message.created_at < clock_timestamp() - interval '30 minutes'
        THEN 'unknown' ELSE p_message.delivery::text END
$$
"""

# Como na 0009, com a situação do envio. Sem mensagem, como depois de uma restauração, só reemitir resolve.
_PENDING_STATES = """
CREATE FUNCTION pending_states() RETURNS TABLE (invitation_id uuid, state text, delivery text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT i.id, CASE WHEN s.state = 'pending' AND EXISTS (
            SELECT FROM public.company_memberships m JOIN public.users u ON u.id = m.user_id
            JOIN public.user_credentials c ON c.user_id = u.id
            WHERE m.company_id = i.company_id AND u.email = i.email AND m.deactivated_at IS NULL)
        THEN 'withdrawn' ELSE s.state END,
        coalesce((SELECT public.delivery_state(e) FROM public.outgoing_emails e
                  WHERE e.invitation_id = i.id ORDER BY e.id DESC LIMIT 1), 'failed')
    FROM public.invitations i, LATERAL (SELECT public.invitation_state(i.id)) AS s (state)
    WHERE i.company_id = public.actor_company() AND i.status = 'pending'
      AND (public.actor_role() = 'owner' OR (public.actor_role() = 'admin' AND i.role::text IN ('manager', 'seller')))
$$
"""

_INTERNAL = {
    "queue_email(text, uuid, uuid, text, timestamptz)": _QUEUE,
    "email_of_code(bytea, text)": _FIND,
    "invitation_of_code(bytea)": _OF_INVITATION,
    "close_invitation_email()": _FOLLOW_INVITATION,
    "close_person_emails()": _FOLLOW_PERSON,
    "forget_email_proof()": _FORGET_PROOF,
    "rotate_session(uuid, bytea)": _ROTATE,
    "delivery_state(outgoing_emails)": _DELIVERY,
}
_FOR_API = {
    "request_invitation_email(uuid)": _INVITE,
    "request_email_proof(bytea, integer, integer, integer)": _REQUEST_PROOF,
    "prove_email(bytea, bytea, bytea, integer, integer, uuid)": _PROVE,
    "proof_delivery(uuid)": _PROOF_DELIVERY,
}
_FOR_WORKER = {"prepare_email(uuid, bytea)": _PREPARE, "record_delivery(uuid, boolean)": _RECORD_DELIVERY}
_TRIGGERS = {
    "close_invitation_email": "AFTER UPDATE OF status ON invitations FOR EACH ROW WHEN (NEW.status <> 'pending')",
    "close_person_emails": (
        "AFTER UPDATE OF email, deactivated_at ON users FOR EACH ROW "
        "WHEN (OLD.email <> NEW.email OR NEW.deactivated_at IS NOT NULL)"
    ),
    "forget_email_proof": "BEFORE UPDATE OF email ON users FOR EACH ROW WHEN (OLD.email <> NEW.email)",
}


def _previous(number: str):
    return context.script.get_revision(number).module


def _changed(statement: str, *changes: tuple[str, str]) -> str:
    """Uma função publicada com poucas linhas diferentes. Se o trecho não existir mais, a migração para."""
    for old, new in changes:
        if statement.count(old) != 1:
            raise RuntimeError("A função anterior mudou: confira a migração 0014.")
        statement = statement.replace(old, new)
    return statement.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION")


# As consultas ao convite passam a começar pelo código da mensagem.
_BY_HASH = "WHERE i.token_hash = p_token"
_BY_CODE = "WHERE i.id = public.invitation_of_code(p_token)"


def _acceptance() -> list[str]:
    finish = (
        _previous("0009")
        ._FINISH.replace(f"{_BY_HASH};", f"{_BY_CODE};")
        .replace(f"{_BY_HASH} FOR UPDATE", f"{_BY_CODE} FOR UPDATE")
    )
    return [
        _changed(_previous("0008")._VIEW, (_BY_HASH, _BY_CODE)),
        _changed(_previous("0009")._BEGIN, (_BY_HASH, _BY_CODE)),
        _changed(
            finish,
            # A pessoa será alterada no fim. Pedir a trava mais forte só lá faria dois aceites se travarem.
            (
                "ORDER BY u.id FOR SHARE;\n    SELECT * INTO person",
                "ORDER BY u.id FOR NO KEY UPDATE;\n    SELECT * INTO person",
            ),
            # Só quem lê a caixa tem o código: aceitar é a comprovação, para conta nova ou antiga.
            (
                "    PERFORM public.clear_attempts('invitation', inv.email);\n",
                "    IF person.email_verified_at IS NULL THEN\n"
                "        UPDATE public.users u SET email_verified_at = clock_timestamp(), updated_at = now()\n"
                "            WHERE u.id = person.id;\n"
                "        PERFORM public.record_account_event(person.id, 'email.verified', 'succeeded', NULL, "
                "p_correlation);\n"
                "    END IF;\n"
                "    PERFORM public.clear_attempts('invitation', inv.email);\n",
            ),
        ),
    ]


def _sessions() -> list[str]:
    read = _previous("0013")._READ
    return [
        _changed(
            _previous("0012")._STEP.replace("CREATE OR REPLACE FUNCTION", "CREATE FUNCTION"),
            (
                "    RETURN CASE WHEN p_session.company_id IS NULL",
                "    -- Antes de qualquer empresa: sem isto, a senha certa bastaria.\n"
                "    IF EXISTS (SELECT FROM public.users u WHERE u.id = p_session.user_id "
                "AND u.email_verified_at IS NULL) THEN\n"
                "        RETURN 'email';\n"
                "    END IF;\n"
                "    RETURN CASE WHEN p_session.company_id IS NULL",
            ),
        ),
        _changed(
            read,
            (
                "ELSIF p_activity AND step IN ('company', 'ready')",
                "ELSIF p_activity AND step IN ('email', 'company', 'ready')",
            ),
            ("    IF step IN ('company', 'ready') THEN", "    IF step IN ('email', 'company', 'ready') THEN"),
        ),
        _changed(
            _previous("0013")._OPEN,
            ("    created uuid;\n", "    created public.sessions;\n"),
            ("        RETURNING id INTO created;", "        RETURNING * INTO created;"),
            ("'session.opened', 'succeeded', created,", "'session.opened', 'succeeded', created.id,"),
            (
                "    RETURN CASE WHEN chosen.company_id IS NULL THEN 'company' ELSE 'ready' END;",
                "    RETURN public.session_step(created, p_idle, p_seller_idle);",
            ),
        ),
    ]


def _grant(functions: dict[str, str], role: str | None = None) -> None:
    names = ", ".join(functions)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {names} FROM PUBLIC")
    if role:
        op.execute(f"GRANT EXECUTE ON FUNCTION {names} TO {role}")


def _allow_actions(allowed: str) -> None:
    op.drop_constraint(op.f(_ACTION_KNOWN), "account_events", type_="check")
    op.create_check_constraint(op.f(_ACTION_KNOWN), "account_events", f"action::text IN ({allowed})")


def upgrade() -> None:
    op.execute("LOCK TABLE users, invitations, sessions IN ACCESS EXCLUSIVE MODE")
    op.add_column("users", sa.Column("email_verified_at", sa.DateTime(timezone=True), nullable=True))
    now = sa.text("clock_timestamp()")
    op.create_table(
        "outgoing_emails",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=True),
        sa.Column("invitation_id", sa.Uuid(), nullable=True),
        sa.Column("email", sa.String(length=254), nullable=False),
        sa.Column("token_hash", sa.LargeBinary(), nullable=True),
        sa.Column("previous_token_hash", sa.LargeBinary(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=now, nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("close_reason", sa.String(length=16), nullable=True),
        sa.Column("delivery", sa.String(length=16), server_default=sa.text("'waiting'"), nullable=False),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("kind::text IN ('invitation', 'verify')", name=op.f("ck_outgoing_emails_kind_known")),
        sa.CheckConstraint(
            "(kind = 'invitation') = (invitation_id IS NOT NULL) AND (kind = 'invitation') = (user_id IS NULL)",
            name=op.f("ck_outgoing_emails_one_subject"),
        ),
        sa.CheckConstraint(
            "email = lower(btrim(email)) AND position('@' in email) > 1",
            name=op.f("ck_outgoing_emails_email_normalized"),
        ),
        sa.CheckConstraint("octet_length(token_hash) = 32", name=op.f("ck_outgoing_emails_token_is_hashed")),
        sa.CheckConstraint(
            "octet_length(previous_token_hash) = 32 AND previous_token_hash <> token_hash",
            name=op.f("ck_outgoing_emails_previous_is_hashed"),
        ),
        sa.CheckConstraint(
            "expires_at > created_at AND expires_at <= created_at + interval '31 days'",
            name=op.f("ck_outgoing_emails_expires_soon"),
        ),
        sa.CheckConstraint(
            "(closed_at IS NULL) = (close_reason IS NULL)", name=op.f("ck_outgoing_emails_closed_with_reason")
        ),
        sa.CheckConstraint(
            "close_reason::text IN ('used', 'replaced', 'cancelled')", name=op.f("ck_outgoing_emails_reason_known")
        ),
        sa.CheckConstraint(
            "delivery::text IN ('waiting', 'sent', 'failed')", name=op.f("ck_outgoing_emails_delivery_known")
        ),
        sa.CheckConstraint(
            "(delivery = 'waiting') = (delivered_at IS NULL)", name=op.f("ck_outgoing_emails_delivery_with_time")
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_outgoing_emails_users"), ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["invitation_id"], ["invitations.id"], name=op.f("fk_outgoing_emails_invitations"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_outgoing_emails")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_outgoing_emails_token_hash")),
        sa.UniqueConstraint("previous_token_hash", name=op.f("uq_outgoing_emails_previous_token_hash")),
    )
    still_open = sa.text("closed_at IS NULL")
    for column in ("user_id", "invitation_id"):
        op.create_index(
            f"uq_outgoing_emails_open_{column}",
            "outgoing_emails",
            ["kind", column],
            unique=True,
            postgresql_where=still_open,
        )
    op.create_index(op.f("ix_outgoing_emails_invitation_id"), "outgoing_emails", ["invitation_id"])
    op.create_index(op.f("ix_outgoing_emails_email_created_at"), "outgoing_emails", ["email", "created_at"])
    op.execute("ALTER TABLE outgoing_emails ENABLE ROW LEVEL SECURITY")
    _allow_actions(_ACTIONS)

    # Quem emitiu estes convites recebeu o link. Reemitir envia um novo, só ao convidado.
    op.execute(
        "WITH closed AS (UPDATE invitations SET status = 'cancelled', closed_at = clock_timestamp() "
        "WHERE status = 'pending' RETURNING id, company_id, invited_by) "
        "INSERT INTO audit_events (company_id, action, resource_type, resource_id, outcome, correlation_id) "
        "SELECT company_id, CASE WHEN invited_by IS NULL THEN 'activation' ELSE 'invitation' END || '.cancelled', "
        "CASE WHEN invited_by IS NULL THEN 'activation' ELSE 'invitation' END, id, 'succeeded', "
        "(SELECT gen_random_uuid()) FROM closed"
    )
    op.drop_column("invitations", "token_hash")

    op.execute("DROP FUNCTION pending_states()")
    for functions, role in ((_INTERNAL, None), (_FOR_API, _API), (_FOR_WORKER, _WORKER)):
        for statement in functions.values():
            op.execute(statement)
        _grant(functions, role)
    op.execute(_PENDING_STATES)
    _grant({"pending_states()": ""}, _API)
    for statement in (*_acceptance(), *_sessions()):
        op.execute(statement)
    for name, when in _TRIGGERS.items():
        op.execute(f"CREATE TRIGGER {name} {when} EXECUTE FUNCTION {name}()")
    # Entrar pelo terminal passa a usar uma sessão de verdade, com as mesmas etapas da página.
    op.execute("DROP FUNCTION finish_sign_in(text, text, text)")


def downgrade() -> None:
    # Voltar apagaria a prova de que cada pessoa controla o próprio e-mail, e ninguém a refaria sozinho.
    if op.get_bind().scalar(sa.text("SELECT count(*) FROM users WHERE email_verified_at IS NOT NULL")):
        raise RuntimeError("Há e-mails comprovados, que esta volta apagaria. Restaure um backup anterior.")
    op.execute("LOCK TABLE users, invitations, sessions IN ACCESS EXCLUSIVE MODE")
    for name in _TRIGGERS:
        op.execute(f"DROP TRIGGER {name} ON {'invitations' if name == 'close_invitation_email' else 'users'}")

    def again(statement: str) -> str:
        return statement.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION")

    op.execute(_previous("0008")._FINISH_SIGN_IN)
    op.execute(again(_previous("0013")._FINISH_SIGN_IN))
    _grant({"finish_sign_in(text, text, text)": ""}, _API)
    for number, name in (
        ("0008", "_VIEW"),
        ("0009", "_BEGIN"),
        ("0009", "_FINISH"),
        ("0012", "_STEP"),
        ("0013", "_READ"),
        ("0013", "_OPEN"),
    ):
        op.execute(again(getattr(_previous(number), name)))
    op.execute(f"DROP FUNCTION pending_states(), {', '.join([*_FOR_WORKER, *_FOR_API])}")
    op.execute(_previous("0009")._PENDING_STATES)
    _grant({"pending_states()": ""}, _API)

    # Os links enviados ficam sem efeito. O hash de cada convite passa a ser um valor que ninguém conhece.
    op.execute("UPDATE invitations SET status = 'cancelled', closed_at = clock_timestamp() WHERE status = 'pending'")
    op.add_column("invitations", sa.Column("token_hash", sa.LargeBinary(), nullable=True))
    op.execute(
        "UPDATE invitations SET token_hash = sha256(uuid_send(gen_random_uuid()) || uuid_send(gen_random_uuid()))"
    )
    op.alter_column("invitations", "token_hash", nullable=False)
    op.create_check_constraint(op.f("ck_invitations_token_is_hashed"), "invitations", "octet_length(token_hash) = 32")
    op.create_unique_constraint(op.f("uq_invitations_token_hash"), "invitations", ["token_hash"])
    op.execute(f"GRANT INSERT (token_hash) ON invitations TO {_API}")

    op.execute(f"DROP FUNCTION {', '.join(name for name in _INTERNAL)}")
    op.drop_table("outgoing_emails")
    op.execute("ALTER TABLE account_events DISABLE TRIGGER append_only")
    op.execute("DELETE FROM account_events WHERE action = 'email.verified'")
    op.execute("ALTER TABLE account_events ENABLE TRIGGER append_only")
    _allow_actions(_OLD_ACTIONS)
    op.drop_column("users", "email_verified_at")
