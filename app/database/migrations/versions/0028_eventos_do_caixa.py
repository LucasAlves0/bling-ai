"""Os avisos de venda do Bling: de onde vêm e quais já chegaram. Desenho em docs/POS_EVENTS.md.

Revisão: 0028
Anterior: 0027

- `bling_event_sources`: o endereço que recebe os avisos de uma empresa, com o segredo cifrado que os confere.
- `bling_events`: cada aviso aceito, uma vez só, com a geração da conexão em que chegou.

O aviso não tem uma pessoa por trás. A empresa vem do endereço cadastrado e confirmado pela assinatura, e nunca do
conteúdo. A API não lê nem altera as tabelas: só chama as funções. O worker, idem.

`housekeeping` apaga o que já cumpriu o papel. Um aviso pendente nunca é apagado, e um já apagado não volta: a entrada
recusa avisos mais velhos que `_OLDEST`, um prazo menor que o da limpeza.
"""

import sqlalchemy as sa
from alembic import context, op

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None

_API, _WORKER = "bling_ai_api", "bling_ai_worker"
_CONNECTORS = "'bling_mcp', 'bling_rest'"
_AUDITED = "'event_source.registered', 'event_source.removed'"
_OLDEST = "5 days"  # o Bling insiste por até 3
_KEPT = 30  # dias

# --- API: cadastro ------------------------------------------------------------------------------

_REGISTER = """
CREATE FUNCTION register_bling_event_source(p_connector text, p_account text, p_new uuid, p_key integer,
                                            p_secret bytea) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    company uuid := public.actor_company();
    conn public.bling_connections;
BEGIN
    IF public.actor_role() IS DISTINCT FROM 'owner' THEN
        RAISE EXCEPTION 'Pessoa fora do alcance.' USING ERRCODE = 'insufficient_privilege';
    END IF;
    PERFORM FROM public.companies c WHERE c.id = company FOR NO KEY UPDATE;
    SELECT * INTO conn FROM public.bling_connections c
        WHERE c.company_id = company AND c.connector = p_connector AND c.status = 'active' FOR SHARE;
    IF conn.id IS NULL THEN
        RETURN false;
    END IF;
    UPDATE public.bling_event_sources s SET ended_at = clock_timestamp(), secret = NULL, key_version = NULL
        WHERE s.company_id = company AND s.connector = p_connector AND s.ended_at IS NULL;
    INSERT INTO public.bling_event_sources
        (id, company_id, connector, account, generation, account_id, key_version, secret, created_by, created_at)
        VALUES (p_new, company, p_connector, p_account, conn.generation, conn.account_id, p_key, p_secret,
                nullif(current_setting('app.user_id', true), '')::uuid, clock_timestamp());
    RETURN true;
END $$
"""

_REMOVE = """
CREATE FUNCTION remove_bling_event_source(p_connector text) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    source uuid;
BEGIN
    IF public.actor_role() IS DISTINCT FROM 'owner' THEN
        RAISE EXCEPTION 'Pessoa fora do alcance.' USING ERRCODE = 'insufficient_privilege';
    END IF;
    UPDATE public.bling_event_sources s SET ended_at = clock_timestamp(), secret = NULL, key_version = NULL
        WHERE s.company_id = public.actor_company() AND s.connector = p_connector AND s.ended_at IS NULL
        RETURNING s.id INTO source;
    RETURN source;
END $$
"""

# --- API: a entrada -----------------------------------------------------------------------------

_FIND = """
CREATE FUNCTION find_bling_event_source(p_source uuid, OUT company uuid, OUT connector text, OUT account text,
                                        OUT key_version integer, OUT secret bytea)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT s.company_id, s.connector, s.account, s.key_version, s.secret
    FROM public.bling_event_sources s JOIN public.companies c ON c.id = s.company_id
    WHERE s.id = p_source AND s.ended_at IS NULL AND c.deactivated_at IS NULL
$$
"""

# Tudo é conferido de novo aqui, com a conexão bloqueada: uma reconexão espera, ou já aconteceu e o aviso não entra.
_RECEIVE = f"""
CREATE FUNCTION receive_bling_event(p_source uuid, p_event text, p_kind text, p_order text, p_store text,
                                    p_seller text, p_status text, p_total numeric, p_occurred timestamptz,
                                    OUT outcome text, OUT event uuid)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    source public.bling_event_sources;
    conn public.bling_connections;
BEGIN
    SELECT * INTO source FROM public.bling_event_sources s WHERE s.id = p_source;
    SELECT * INTO conn FROM public.bling_connections c
        WHERE c.company_id = source.company_id AND c.connector = source.connector AND c.status = 'active' FOR SHARE;
    SELECT * INTO source FROM public.bling_event_sources s WHERE s.id = p_source AND s.ended_at IS NULL FOR SHARE;
    IF source.id IS NULL OR conn.id IS NULL
       OR NOT public.bling_link_holds(source.company_id, source.connector, source.generation, source.account_id) THEN
        outcome := 'confirm_again';
        RETURN;
    ELSIF p_occurred < clock_timestamp() - interval '{_OLDEST}' THEN
        outcome := 'too_old';
        RETURN;
    ELSIF p_occurred > clock_timestamp() + interval '1 day' THEN
        outcome := 'from_the_future';
        RETURN;
    END IF;
    INSERT INTO public.bling_events AS e
        (company_id, connector, generation, event_id, kind, order_ref, store_ref, seller_ref, status_ref, total,
         occurred_at, received_at)
        VALUES (source.company_id, source.connector, conn.generation, p_event, p_kind, p_order, p_store, p_seller,
                p_status, p_total, p_occurred, clock_timestamp())
        ON CONFLICT (company_id, connector, event_id) DO NOTHING RETURNING e.id INTO event;
    outcome := CASE WHEN event IS NULL THEN 'repeated' ELSE 'received' END;
END $$
"""  # noqa: S608 (só constantes daqui)

# --- worker -------------------------------------------------------------------------------------

# Conta a execução e diz se o aviso ainda vale. O de outra geração acaba aqui, sem nenhuma consulta ao Bling: o código
# do pedido pode ser de outra conta.
_BEGIN = """
CREATE FUNCTION begin_bling_event(p_event uuid) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    known public.bling_events;
BEGIN
    UPDATE public.bling_events e SET attempts = e.attempts + 1
        WHERE e.id = p_event AND e.state = 'pending' RETURNING * INTO known;
    IF known.id IS NULL THEN
        RETURN 'finished';
    ELSIF EXISTS (
        SELECT FROM public.bling_connections c JOIN public.companies o ON o.id = c.company_id
        WHERE c.company_id = known.company_id AND c.connector = known.connector AND c.status = 'active'
          AND c.generation = known.generation AND o.deactivated_at IS NULL) THEN
        RETURN 'process';
    END IF;
    UPDATE public.bling_events e SET state = 'ignored', outcome = 'old_connection', finished_at = clock_timestamp()
        WHERE e.id = p_event;
    RETURN 'finished';
END $$
"""

_FINISH = """
CREATE FUNCTION finish_bling_event(p_event uuid, p_state text, p_outcome text) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
    UPDATE public.bling_events e SET state = p_state, outcome = p_outcome, finished_at = clock_timestamp()
        WHERE e.id = p_event AND e.state = 'pending';
    RETURN FOUND;
END $$
"""

# A chave de uma tarefa só pode ser esquecida quando nenhuma tarefa com ela ainda puder rodar.
_HOUSEKEEPING = f"""
CREATE FUNCTION housekeeping(OUT events bigint, OUT jobs bigint, OUT results bigint)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    until timestamptz := clock_timestamp() - make_interval(days => {_KEPT});
BEGIN
    DELETE FROM public.bling_events e WHERE e.state <> 'pending' AND e.received_at < until;
    GET DIAGNOSTICS events = ROW_COUNT;
    -- Os gatilhos da fila citam as tabelas dela sem o esquema. Vale só até o fim desta função.
    PERFORM set_config('search_path', 'fila, pg_temp', true);
    DELETE FROM fila.procrastinate_jobs j WHERE j.status::text IN ('succeeded', 'cancelled', 'aborted')
        AND NOT EXISTS (SELECT FROM fila.procrastinate_events v WHERE v.job_id = j.id AND v.at >= until);
    GET DIAGNOSTICS jobs = ROW_COUNT;
    DELETE FROM public.task_results r WHERE r.completed_at < until AND NOT EXISTS (
        SELECT FROM fila.procrastinate_jobs j WHERE j.task_name = r.task AND j.args ->> 'key' = r.key);
    GET DIAGNOSTICS results = ROW_COUNT;
END $$
"""  # noqa: S608 (só constantes daqui)

_FOR_API = {
    "register_bling_event_source(text, text, uuid, integer, bytea)": _REGISTER,
    "remove_bling_event_source(text)": _REMOVE,
    "find_bling_event_source(uuid)": _FIND,
    "receive_bling_event(uuid, text, text, text, text, text, text, numeric, timestamptz)": _RECEIVE,
}
_FOR_WORKER = {
    "begin_bling_event(uuid)": _BEGIN,
    "finish_bling_event(uuid, text, text)": _FINISH,
    "housekeeping()": _HOUSEKEEPING,
}


def _previous(number: str):
    return context.script.get_revision(number).module


def _known() -> str:
    deposits = _previous("0027")
    return f"{deposits._known()}, {deposits._AUDITED}"


def _allow(actions: str) -> None:
    _previous("0016")._check("ck_audit_events_action_known", "audit_events", f"action::text IN ({actions})")


def _connection_key(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["company_id", "connector"],
        ["bling_connections.company_id", "bling_connections.connector"],
        name=op.f(f"fk_{table}_bling_connections"),
        ondelete="RESTRICT",
    )


def _code(name: str, *, nullable: bool = True) -> sa.Column:
    return sa.Column(name, sa.String(length=64), nullable=nullable)


def upgrade() -> None:
    links = _previous("0023")
    moment = links._moment
    op.create_table(
        "bling_event_sources",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("connector", sa.String(length=20), nullable=False),
        sa.Column("account", sa.String(length=100), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("account_id", sa.String(length=200), nullable=True),
        sa.Column("key_version", sa.SmallInteger(), nullable=True),
        sa.Column("secret", sa.LargeBinary(), nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        moment("created_at", nullable=False),
        moment("ended_at", nullable=True),
        sa.CheckConstraint(f"connector::text IN ({_CONNECTORS})", name=op.f("ck_bling_event_sources_connector_known")),
        sa.CheckConstraint("account ~ '^[!-~]+$'", name=op.f("ck_bling_event_sources_account_plain")),
        sa.CheckConstraint(
            "num_nonnulls(key_version, secret) = CASE WHEN ended_at IS NULL THEN 2 ELSE 0 END",
            name=op.f("ck_bling_event_sources_ended_keeps_no_secret"),
        ),
        _connection_key("bling_event_sources"),
        links._member_key("bling_event_sources", "created_by", "created_by"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_bling_event_sources")),
    )
    op.create_index(
        "uq_bling_event_sources_open",
        "bling_event_sources",
        ["company_id", "connector"],
        unique=True,
        postgresql_where=sa.text("ended_at IS NULL"),
    )
    op.create_table(
        "bling_events",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("connector", sa.String(length=20), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("event_id", sa.String(length=100), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        _code("order_ref", nullable=False),
        _code("store_ref"),
        _code("seller_ref"),
        _code("status_ref"),
        sa.Column("total", sa.Numeric(20, 6), nullable=True),
        moment("occurred_at", nullable=False),
        moment("received_at", nullable=False),
        sa.Column("state", sa.String(length=20), server_default=sa.text("'pending'"), nullable=False),
        sa.Column("outcome", sa.String(length=40), nullable=True),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        moment("finished_at", nullable=True),
        sa.CheckConstraint("kind::text IN ('created', 'updated', 'deleted')", name=op.f("ck_bling_events_kind_known")),
        sa.CheckConstraint(
            "state::text IN ('pending', 'done', 'ignored', 'failed')", name=op.f("ck_bling_events_state_known")
        ),
        sa.CheckConstraint(
            "num_nonnulls(outcome, finished_at) = CASE state WHEN 'pending' THEN 0 ELSE 2 END",
            name=op.f("ck_bling_events_finished_whole"),
        ),
        _connection_key("bling_events"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_bling_events")),
        sa.UniqueConstraint(
            "company_id", "connector", "event_id", name=op.f("uq_bling_events_company_id_connector_event_id")
        ),
    )
    op.create_index(
        "ix_bling_events_pending",
        "bling_events",
        ["company_id", "connector", "order_ref"],
        postgresql_where=sa.text("state = 'pending'"),
    )
    _allow(f"{_known()}, {_AUDITED}")
    functions = {**_FOR_API, **_FOR_WORKER}
    for statement in functions.values():
        op.execute(statement)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {', '.join(functions)} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {', '.join(_FOR_API)} TO {_API}")
    op.execute(f"GRANT EXECUTE ON FUNCTION {', '.join(_FOR_WORKER)} TO {_WORKER}")
    for table in ("bling_event_sources", "bling_events"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.execute(f"DROP FUNCTION {', '.join((*_FOR_API, *_FOR_WORKER))}")
    op.drop_table("bling_events")
    op.drop_table("bling_event_sources")
    _allow(_known())
