"""A autorização do Bling de cada empresa, guardada entre reinícios e entre processos.

Revisão: 0022
Anterior: 0021

Três tabelas. `bling_connections` tem só o que pode ser lido sem risco: estado, geração, permissões e prazos.
`bling_credentials` tem os segredos, cifrados pela aplicação com uma chave que o banco não conhece. `bling_attempts`
tem a tentativa em andamento, para o retorno do Bling valer em qualquer processo. As duas últimas ficam fora do
backup: uma cópia antiga não pode devolver um acesso.

A API lê as duas primeiras, só da própria empresa, e muda tudo por funções. As que continuam um trabalho já autorizado
recebem o identificador dele, sorteado e conhecido só por quem o começou: uma pessoa pode ser desligada no meio de
uma renovação, e perder o acesso novo desconectaria a empresa inteira. Desenho em docs/BLING.md.
"""

import sqlalchemy as sa
from alembic import context, op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None

_API = "bling_ai_api"
_AUDITED = "'connection.established', 'connection.revoked'"
_LIMITS = "p_idle integer, p_seller_idle integer"
_CONNECTORS = "'bling_mcp', 'bling_rest'"
# O mesmo catálogo de FailureCode, em app/bling_failures.py. Um teste compara os dois.
_FAILURES = (
    "'denied', 'expired', 'not_allowed', 'not_confirmed', 'interrupted', 'invalid_url', 'flow', 'other_account', "
    "'changed', 'required', 'in_progress', 'scope', 'issuer', 'client_registration', 'token_exchange', 'discovery', "
    "'renewal', 'timeout', 'network', 'mcp_session', 'storage', 'unexpected'"
)

# --- regras, sem acesso para a API --------------------------------------------------------------

_REQUIRE_MANAGER = """
CREATE FUNCTION require_bling_manager() RETURNS uuid
LANGUAGE plpgsql STABLE SET search_path = '' AS $$
BEGIN
    IF public.actor_role() IS NULL OR public.actor_role() NOT IN ('owner', 'admin') THEN
        RAISE EXCEPTION 'Só quem administra a empresa muda a conexão.' USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN public.actor_company();
END $$
"""

# Quem começou ainda pode concluir: a mesma sessão, na mesma empresa, e um perfil que administra a conexão.
_STARTER_CAN = f"""
CREATE FUNCTION bling_starter_can(a public.bling_attempts, {_LIMITS}) RETURNS boolean
LANGUAGE sql STABLE SET search_path = '' AS $$
    SELECT EXISTS (
        SELECT FROM public.sessions s
        JOIN public.company_memberships m ON m.company_id = a.company_id AND m.user_id = a.user_id
        WHERE s.id = a.session_id AND s.user_id = a.user_id AND s.company_id = a.company_id
          AND public.session_step(s, p_idle, p_seller_idle) = 'ready'
          AND m.deactivated_at IS NULL AND m.role::text IN ('owner', 'admin'))
$$
"""  # noqa: S608 (só constantes daqui)

# Um processo que parou não segura a vez: sem sinal dele por 15 segundos, a tentativa acabou.
_IS_ALIVE = """
CREATE FUNCTION bling_attempt_is_alive(a public.bling_attempts) RETURNS boolean
LANGUAGE sql STABLE SET search_path = '' AS $$
    SELECT a.ended_at IS NULL AND a.expires_at > clock_timestamp()
       AND a.seen_at > clock_timestamp() - interval '15 seconds'
$$
"""

# --- API: a tentativa ----------------------------------------------------------------------------

# Uma por vez em cada empresa e conector. A chave primária decide entre dois processos.
_START = f"""
CREATE FUNCTION start_bling_attempt(p_connector text, p_attempt uuid, p_session uuid, p_seconds integer, {_LIMITS})
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    company uuid := public.require_bling_manager();
    person uuid := nullif(current_setting('app.user_id', true), '')::uuid;
    base integer;
BEGIN
    SELECT c.generation INTO base FROM public.bling_connections c
        WHERE c.company_id = company AND c.connector = p_connector;
    INSERT INTO public.bling_attempts AS a
        (company_id, connector, id, user_id, session_id, base_generation, started_at, seen_at, expires_at)
        VALUES (company, p_connector, p_attempt, person, p_session, coalesce(base, 0), clock_timestamp(),
                clock_timestamp(), clock_timestamp() + make_interval(secs => p_seconds))
        ON CONFLICT (company_id, connector) DO UPDATE SET
            id = excluded.id, user_id = excluded.user_id, session_id = excluded.session_id,
            base_generation = excluded.base_generation, started_at = excluded.started_at, seen_at = excluded.seen_at,
            expires_at = excluded.expires_at, ended_at = NULL, answered_at = NULL, failure = NULL,
            state_hash = NULL, key_version = NULL, url = NULL, answer = NULL
        WHERE NOT public.bling_attempt_is_alive(a) OR NOT public.bling_starter_can(a, p_idle, p_seller_idle);
    RETURN FOUND;
END $$
"""  # noqa: S608 (só constantes daqui)

_SHOW = """
CREATE FUNCTION show_bling_attempt(p_attempt uuid, p_state bytea, p_key integer, p_url bytea) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
    UPDATE public.bling_attempts a SET state_hash = p_state, key_version = p_key, url = p_url
        WHERE a.id = p_attempt AND a.state_hash IS NULL AND public.bling_attempt_is_alive(a);
    RETURN FOUND;
END $$
"""

# O retorno chega sem sessão. Quem sabe o state é o Bling e o navegador que foi até ele.
_FIND = """
CREATE FUNCTION find_bling_attempt(p_state bytea, OUT attempt uuid, OUT company uuid, OUT connector text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT a.id, a.company_id, a.connector::text FROM public.bling_attempts a
    WHERE a.state_hash = p_state AND a.answered_at IS NULL AND public.bling_attempt_is_alive(a)
$$
"""

_ANSWER = """
CREATE FUNCTION answer_bling_attempt(p_attempt uuid, p_key integer, p_answer bytea) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
    UPDATE public.bling_attempts a
        SET answered_at = clock_timestamp(), key_version = p_key, answer = p_answer, url = NULL
        WHERE a.id = p_attempt AND a.state_hash IS NOT NULL AND a.answered_at IS NULL
          AND public.bling_attempt_is_alive(a);
    RETURN FOUND;
END $$
"""

# Quem conduz a tentativa dá sinal de vida e recolhe o retorno, que some do banco na mesma hora.
_FOLLOW = """
CREATE FUNCTION follow_bling_attempt(p_attempt uuid, OUT alive boolean, OUT key_version integer, OUT answer bytea)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    known public.bling_attempts;
BEGIN
    SELECT * INTO known FROM public.bling_attempts a WHERE a.id = p_attempt FOR UPDATE;
    -- Sem olhar o último sinal: um processo que se atrasou continua, se ninguém tomou o lugar dele.
    alive := known.id IS NOT NULL AND known.ended_at IS NULL AND known.expires_at > clock_timestamp();
    IF NOT alive THEN
        RETURN;
    END IF;
    key_version := known.key_version;
    answer := known.answer;
    UPDATE public.bling_attempts a SET seen_at = clock_timestamp(), answer = NULL WHERE a.id = p_attempt;
END $$
"""

_END = """
CREATE FUNCTION end_bling_attempt(p_attempt uuid, p_failure text) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
    UPDATE public.bling_attempts a SET ended_at = clock_timestamp(), failure = p_failure,
            state_hash = NULL, key_version = NULL, url = NULL, answer = NULL
        WHERE a.id = p_attempt AND a.ended_at IS NULL;
    RETURN FOUND;
END $$
"""

_CANCEL = """
CREATE FUNCTION cancel_bling_attempt(p_connector text) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    company uuid := public.require_bling_manager();
BEGIN
    UPDATE public.bling_attempts a SET ended_at = clock_timestamp(),
            state_hash = NULL, key_version = NULL, url = NULL, answer = NULL
        WHERE a.company_id = company AND a.connector = p_connector AND public.bling_attempt_is_alive(a);
    RETURN FOUND;
END $$
"""

# O endereço de autorização só sai para a sessão que começou.
_VIEW = f"""
CREATE FUNCTION view_bling_attempt(p_connector text, p_session uuid, {_LIMITS}, OUT attempt uuid, OUT state text,
                                   OUT ended_at timestamptz, OUT failure text, OUT key_version integer, OUT url bytea)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    company uuid := public.require_bling_manager();
    known public.bling_attempts;
BEGIN
    SELECT * INTO known FROM public.bling_attempts a WHERE a.company_id = company AND a.connector = p_connector;
    attempt := known.id;
    ended_at := coalesce(known.ended_at, known.seen_at);
    IF known.id IS NULL THEN
        state := 'none';
    ELSIF known.ended_at IS NOT NULL THEN
        state := 'ended';
        failure := known.failure;
    ELSIF NOT public.bling_attempt_is_alive(known) THEN
        state := 'ended';
        failure := CASE WHEN known.expires_at <= clock_timestamp() THEN 'expired' ELSE 'interrupted' END;
    ELSIF NOT public.bling_starter_can(known, p_idle, p_seller_idle) THEN
        state := 'ended';
        failure := 'not_allowed';
    ELSE
        state := 'running';
        IF known.session_id = p_session THEN
            key_version := known.key_version;
            url := known.url;
        END IF;
    END IF;
END $$
"""  # noqa: S608 (só constantes daqui)

# --- API: a autorização --------------------------------------------------------------------------

# Tudo o que poderia ter mudado durante a ida ao Bling é conferido aqui, com as linhas travadas: o perfil, a sessão,
# a tentativa, a geração e a conta.
_SAVE = f"""
CREATE FUNCTION save_bling_authorization(
    p_attempt uuid, p_connection uuid, p_account text, p_scopes text[], p_token_endpoint text,
    p_revocation_endpoint text, p_resource text, p_expires timestamptz, p_key integer, p_access bytea,
    p_refresh bytea, p_client bytea, {_LIMITS}, OUT outcome text, OUT connection uuid, OUT generation integer)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    company uuid := public.require_bling_manager();
    person uuid := nullif(current_setting('app.user_id', true), '')::uuid;
    trying public.bling_attempts;
    known public.bling_connections;
BEGIN
    PERFORM FROM public.company_memberships m WHERE m.company_id = company AND m.user_id = person FOR SHARE;
    PERFORM FROM public.sessions s
        WHERE s.id = (SELECT a.session_id FROM public.bling_attempts a WHERE a.id = p_attempt) FOR SHARE;
    SELECT * INTO trying FROM public.bling_attempts a
        WHERE a.id = p_attempt AND a.company_id = company AND a.user_id = person FOR UPDATE;
    IF trying.id IS NULL OR trying.ended_at IS NOT NULL OR trying.expires_at <= clock_timestamp() THEN
        outcome := 'changed';
        RETURN;
    ELSIF NOT public.bling_starter_can(trying, p_idle, p_seller_idle) THEN
        outcome := 'not_allowed';
        RETURN;
    END IF;
    SELECT * INTO known FROM public.bling_connections c
        WHERE c.company_id = company AND c.connector = trying.connector FOR UPDATE;
    IF coalesce(known.generation, 0) <> trying.base_generation THEN
        outcome := 'changed';
        RETURN;
    ELSIF known.account_id IS NOT NULL AND known.account_id IS DISTINCT FROM p_account THEN
        outcome := 'other_account';
        RETURN;
    END IF;
    generation := trying.base_generation + 1;
    INSERT INTO public.bling_connections AS c
        (id, company_id, connector, status, generation, account_id, scopes, token_endpoint, revocation_endpoint,
         resource, expires_at, connected_by, connected_at)
        VALUES (p_connection, company, trying.connector, 'active', generation, p_account, p_scopes, p_token_endpoint,
                p_revocation_endpoint, p_resource, p_expires, person, clock_timestamp())
        ON CONFLICT (company_id, connector) DO UPDATE SET
            status = 'active', generation = excluded.generation, version = 0, account_id = excluded.account_id,
            scopes = excluded.scopes, token_endpoint = excluded.token_endpoint,
            revocation_endpoint = excluded.revocation_endpoint, resource = excluded.resource,
            expires_at = excluded.expires_at, connected_by = excluded.connected_by,
            connected_at = excluded.connected_at, renewed_at = NULL, ended_at = NULL, remote_revocation = NULL,
            renewal_id = NULL, renewal_until = NULL
        RETURNING c.id INTO connection;
    INSERT INTO public.bling_credentials AS k (company_id, connector, key_version, access, refresh, client)
        VALUES (company, trying.connector, p_key, p_access, p_refresh, p_client)
        ON CONFLICT (company_id, connector) DO UPDATE SET key_version = excluded.key_version,
            access = excluded.access, refresh = excluded.refresh, client = excluded.client;
    PERFORM public.end_bling_attempt(p_attempt, NULL);
    outcome := 'saved';
END $$
"""  # noqa: S608 (só constantes daqui)

# Um arrendamento com prazo. Se o processo cair, outro o assume; se só se atrasar, o resultado dele é recusado.
_BEGIN_RENEWAL = """
CREATE FUNCTION begin_bling_renewal(p_connector text, p_generation integer, p_version integer, p_renewal uuid,
                                    p_seconds integer) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    known public.bling_connections;
BEGIN
    SELECT * INTO known FROM public.bling_connections c
        WHERE c.company_id = public.actor_company() AND c.connector = p_connector FOR UPDATE;
    IF known.id IS NULL OR known.status <> 'active' OR known.generation <> p_generation THEN
        RETURN 'changed';
    ELSIF known.version <> p_version THEN
        RETURN 'renewed';
    ELSIF known.renewal_until > clock_timestamp() THEN
        RETURN 'busy';
    END IF;
    UPDATE public.bling_connections c
        SET renewal_id = p_renewal, renewal_until = clock_timestamp() + make_interval(secs => p_seconds)
        WHERE c.id = known.id;
    RETURN 'granted';
END $$
"""

_FINISH_RENEWAL = """
CREATE FUNCTION finish_bling_renewal(p_renewal uuid, p_scopes text[], p_expires timestamptz, p_key integer,
                                     p_access bytea, p_refresh bytea, p_client bytea) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    known public.bling_connections;
BEGIN
    UPDATE public.bling_connections c SET version = c.version + 1, scopes = p_scopes, expires_at = p_expires,
            renewed_at = clock_timestamp(), renewal_id = NULL, renewal_until = NULL
        WHERE c.renewal_id = p_renewal AND c.status = 'active' RETURNING * INTO known;
    IF known.id IS NULL THEN
        RETURN NULL;
    END IF;
    UPDATE public.bling_credentials k
        SET key_version = p_key, access = p_access, refresh = p_refresh, client = p_client
        WHERE k.company_id = known.company_id AND k.connector = known.connector;
    RETURN known.version;
END $$
"""

# `p_refused`: o Bling disse que esta autorização não vale mais. Sem isso, só devolve a vez.
_FAIL_RENEWAL = """
CREATE FUNCTION fail_bling_renewal(p_renewal uuid, p_refused boolean) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    known public.bling_connections;
BEGIN
    UPDATE public.bling_connections c SET renewal_id = NULL, renewal_until = NULL,
            status = CASE WHEN p_refused THEN 'reconnect' ELSE c.status END,
            ended_at = CASE WHEN p_refused THEN clock_timestamp() ELSE c.ended_at END
        WHERE c.renewal_id = p_renewal AND c.status = 'active' RETURNING * INTO known;
    IF known.id IS NOT NULL AND p_refused THEN
        DELETE FROM public.bling_credentials k
            WHERE k.company_id = known.company_id AND k.connector = known.connector;
    END IF;
    RETURN known.id IS NOT NULL;
END $$
"""

# O acesso foi recusado logo depois de renovado. Só vale para a versão que foi recusada.
_REFUSE = """
CREATE FUNCTION refuse_bling_authorization(p_connector text, p_generation integer, p_version integer) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    known public.bling_connections;
BEGIN
    UPDATE public.bling_connections c
        SET status = 'reconnect', ended_at = clock_timestamp(), renewal_id = NULL, renewal_until = NULL
        WHERE c.company_id = public.actor_company() AND c.connector = p_connector AND c.status = 'active'
          AND c.generation = p_generation AND c.version = p_version RETURNING * INTO known;
    DELETE FROM public.bling_credentials k WHERE k.company_id = known.company_id AND k.connector = known.connector;
    RETURN known.id IS NOT NULL;
END $$
"""

# Vale na hora, com ou sem o Bling. A geração avança: nada do que estava em andamento serve depois. Os segredos saem
# do banco aqui e só voltam a quem pediu, para tentar a revogação do outro lado.
_DISCONNECT = """
CREATE FUNCTION disconnect_bling(p_connector text, OUT connection uuid, OUT generation integer,
                                 OUT key_version integer, OUT access bytea, OUT refresh bytea, OUT client bytea)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    company uuid := public.require_bling_manager();
    known public.bling_connections;
BEGIN
    PERFORM public.cancel_bling_attempt(p_connector);
    SELECT * INTO known FROM public.bling_connections c
        WHERE c.company_id = company AND c.connector = p_connector FOR UPDATE;
    IF known.id IS NULL OR known.status = 'disconnected' THEN
        RETURN;
    END IF;
    DELETE FROM public.bling_credentials k WHERE k.company_id = company AND k.connector = p_connector
        RETURNING k.key_version, k.access, k.refresh, k.client INTO key_version, access, refresh, client;
    UPDATE public.bling_connections c SET status = 'disconnected', generation = c.generation + 1, version = 0,
            account_id = NULL, expires_at = NULL, ended_at = clock_timestamp(), remote_revocation = 'pending',
            renewal_id = NULL, renewal_until = NULL
        WHERE c.id = known.id RETURNING c.id, c.generation INTO connection, generation;
END $$
"""

_SETTLE = """
CREATE FUNCTION settle_bling_revocation(p_connection uuid, p_generation integer) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
    UPDATE public.bling_connections c SET remote_revocation = 'done'
        WHERE c.id = p_connection AND c.generation = p_generation AND c.status = 'disconnected';
    RETURN FOUND;
END $$
"""

_INTERNAL = {
    "require_bling_manager()": _REQUIRE_MANAGER,
    "bling_starter_can(bling_attempts, integer, integer)": _STARTER_CAN,
    "bling_attempt_is_alive(bling_attempts)": _IS_ALIVE,
}
_FOR_API = {
    "start_bling_attempt(text, uuid, uuid, integer, integer, integer)": _START,
    "show_bling_attempt(uuid, bytea, integer, bytea)": _SHOW,
    "find_bling_attempt(bytea)": _FIND,
    "answer_bling_attempt(uuid, integer, bytea)": _ANSWER,
    "follow_bling_attempt(uuid)": _FOLLOW,
    "end_bling_attempt(uuid, text)": _END,
    "cancel_bling_attempt(text)": _CANCEL,
    "view_bling_attempt(text, uuid, integer, integer)": _VIEW,
    "save_bling_authorization(uuid, uuid, text, text[], text, text, text, timestamptz, integer, bytea, bytea, bytea, "
    "integer, integer)": _SAVE,
    "begin_bling_renewal(text, integer, integer, uuid, integer)": _BEGIN_RENEWAL,
    "finish_bling_renewal(uuid, text[], timestamptz, integer, bytea, bytea, bytea)": _FINISH_RENEWAL,
    "fail_bling_renewal(uuid, boolean)": _FAIL_RENEWAL,
    "refuse_bling_authorization(text, integer, integer)": _REFUSE,
    "disconnect_bling(text)": _DISCONNECT,
    "settle_bling_revocation(uuid, integer)": _SETTLE,
}
_TABLES = "bling_attempts", "bling_credentials", "bling_connections"


def _previous(number: str):
    return context.script.get_revision(number).module


def _known() -> str:
    team = _previous("0019")
    return f"{team._known()[2]}, {team._AUDITED}"


def _allow(actions: str) -> None:
    _previous("0016")._check("ck_audit_events_action_known", "audit_events", f"action::text IN ({actions})")


def _moment(name: str, **options: object) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), **options)


def upgrade() -> None:
    op.create_table(
        "bling_connections",
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("connector", sa.String(length=20), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), server_default="0", nullable=False),
        sa.Column("account_id", sa.String(length=200), nullable=True),
        sa.Column("scopes", sa.ARRAY(sa.Text()), nullable=False),
        sa.Column("token_endpoint", sa.String(length=500), nullable=False),
        sa.Column("revocation_endpoint", sa.String(length=500), nullable=True),
        sa.Column("resource", sa.String(length=500), nullable=False),
        _moment("expires_at", nullable=True),
        sa.Column("connected_by", sa.Uuid(), nullable=False),
        _moment("connected_at", nullable=False),
        _moment("renewed_at", nullable=True),
        _moment("ended_at", nullable=True),
        sa.Column("remote_revocation", sa.String(length=10), nullable=True),
        sa.Column("renewal_id", sa.Uuid(), nullable=True),
        _moment("renewal_until", nullable=True),
        sa.CheckConstraint(f"connector::text IN ({_CONNECTORS})", name=op.f("ck_bling_connections_connector_known")),
        sa.CheckConstraint(
            "status::text IN ('active', 'reconnect', 'disconnected')", name=op.f("ck_bling_connections_status_known")
        ),
        sa.CheckConstraint("generation > 0 AND version >= 0", name=op.f("ck_bling_connections_counts_forward")),
        sa.CheckConstraint(
            "(status::text = 'active') = (ended_at IS NULL)", name=op.f("ck_bling_connections_ended_has_date")
        ),
        sa.CheckConstraint(
            "CASE WHEN status::text = 'disconnected' THEN remote_revocation::text IN ('pending', 'done') "
            "ELSE remote_revocation IS NULL END",
            name=op.f("ck_bling_connections_revocation_known"),
        ),
        sa.CheckConstraint(
            "(renewal_id IS NULL) = (renewal_until IS NULL) AND (renewal_id IS NULL OR status::text = 'active')",
            name=op.f("ck_bling_connections_renewal_whole"),
        ),
        sa.ForeignKeyConstraint(
            ["company_id"], ["companies.id"], name=op.f("fk_bling_connections_companies"), ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["company_id", "connected_by"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            name=op.f("fk_bling_connections_company_memberships"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("company_id", "connector", name=op.f("pk_bling_connections")),
        sa.UniqueConstraint("id", name=op.f("uq_bling_connections_id")),
        sa.UniqueConstraint("renewal_id", name=op.f("uq_bling_connections_renewal_id")),
    )
    op.create_table(
        "bling_credentials",
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("connector", sa.String(length=20), nullable=False),
        sa.Column("key_version", sa.SmallInteger(), nullable=False),
        sa.Column("access", sa.LargeBinary(), nullable=False),
        sa.Column("refresh", sa.LargeBinary(), nullable=True),
        sa.Column("client", sa.LargeBinary(), nullable=False),
        sa.ForeignKeyConstraint(
            ["company_id", "connector"],
            ["bling_connections.company_id", "bling_connections.connector"],
            name=op.f("fk_bling_credentials_bling_connections"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("company_id", "connector", name=op.f("pk_bling_credentials")),
    )
    op.create_table(
        "bling_attempts",
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("connector", sa.String(length=20), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=False),  # sem chave estrangeira: as sessões são temporárias
        sa.Column("base_generation", sa.Integer(), nullable=False),
        _moment("started_at", nullable=False),
        _moment("seen_at", nullable=False),
        _moment("expires_at", nullable=False),
        _moment("answered_at", nullable=True),
        _moment("ended_at", nullable=True),
        sa.Column("failure", sa.String(length=40), nullable=True),
        sa.Column("state_hash", sa.LargeBinary(), nullable=True),
        sa.Column("key_version", sa.SmallInteger(), nullable=True),
        sa.Column("url", sa.LargeBinary(), nullable=True),
        sa.Column("answer", sa.LargeBinary(), nullable=True),
        sa.CheckConstraint(f"connector::text IN ({_CONNECTORS})", name=op.f("ck_bling_attempts_connector_known")),
        sa.CheckConstraint(f"failure::text IN ({_FAILURES})", name=op.f("ck_bling_attempts_failure_known")),
        sa.CheckConstraint("octet_length(state_hash) = 32", name=op.f("ck_bling_attempts_state_is_hashed")),
        sa.CheckConstraint(
            "ended_at IS NULL OR num_nonnulls(state_hash, key_version, url, answer) = 0",
            name=op.f("ck_bling_attempts_ended_keeps_nothing"),
        ),
        sa.ForeignKeyConstraint(
            ["company_id", "user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            name=op.f("fk_bling_attempts_company_memberships"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("company_id", "connector", name=op.f("pk_bling_attempts")),
        sa.UniqueConstraint("id", name=op.f("uq_bling_attempts_id")),
        sa.UniqueConstraint("state_hash", name=op.f("uq_bling_attempts_state_hash")),
    )
    for table in _TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    # `bling_attempts` fica sem regra nem permissão: a API só a alcança pelas funções.
    for table in ("bling_connections", "bling_credentials"):
        op.execute(
            f"CREATE POLICY own_company ON {table} FOR SELECT TO {_API} USING (company_id = (SELECT actor_company()))"
        )
        op.execute(f"GRANT SELECT ON {table} TO {_API}")
    _allow(f"{_known()}, {_AUDITED}")
    for statement in (*_INTERNAL.values(), *_FOR_API.values()):
        op.execute(statement)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {', '.join((*_INTERNAL, *_FOR_API))} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {', '.join(_FOR_API)} TO {_API}")


def downgrade() -> None:
    # A trilha não é apagada: depois da primeira conexão registrada, o próprio banco recusa a regra antiga. As
    # autorizações se perdem, e cada empresa conecta de novo.
    op.execute(f"DROP FUNCTION {', '.join(_FOR_API)}")
    op.execute(
        "DROP FUNCTION bling_starter_can(bling_attempts, integer, integer), "
        "bling_attempt_is_alive(bling_attempts), require_bling_manager()"
    )
    for table in _TABLES:
        op.drop_table(table)
    _allow(_known())
