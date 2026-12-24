"""O que se sabe da comunicação com o Bling, e a vez de cada consulta.

Revisão: 0024
Anterior: 0023

`bling_health` guarda, por empresa e conector, a última resposta, a última falha e o contrato das ferramentas: nada
do que foi consultado. `bling_turns` faz todos os processos respeitarem o mesmo ritmo, porque o limite do Bling é da
conta inteira. Uma conta provada tem o próprio ritmo, em qualquer empresa ou conector; sem prova, tudo o que a empresa
consulta conta junto, porque pode ser a mesma conta. Desenho em docs/INTEGRATIONS.md.
"""

import sqlalchemy as sa
from alembic import context, op

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None

_API = "bling_ai_api"
_CONNECTORS = "'bling_mcp', 'bling_rest'"
# Com as de FailureCode que nasceram aqui: uma tentativa de conexão também pode terminar assim.
_NEW_FAILURES = "'limited', 'unavailable', 'forbidden', 'contract', 'tool'"

# As filas de uma consulta. Sem acesso para a API: a chave não diz a conta, mas permitiria comparar empresas.
_KEYS = """
CREATE FUNCTION bling_turn_keys(p_company uuid, p_connector text) RETURNS text[]
LANGUAGE sql STABLE SET search_path = '' AS $$
    SELECT array_remove(ARRAY[
        CASE WHEN bool_and(c.account_id IS NOT NULL) FILTER (WHERE c.status::text = 'active')
             THEN NULL ELSE 'company:' || p_company::text END,
        'account:' || encode(sha256(convert_to(
            max(c.account_id) FILTER (WHERE c.connector = p_connector AND c.status::text = 'active'), 'UTF8')), 'hex')
    ], NULL)
    FROM public.bling_connections c WHERE c.company_id = p_company
$$
"""

# Reserva o próximo horário livre e diz quanto falta. Quem desistir só deixa um horário vazio. Se a espera passar do
# que quem pede aceita, nada é reservado: a fila nunca cresce sem limite. Cada via tem a própria sequência, e a soma
# dos ritmos delas é o limite da conta.
_TAKE = """
CREATE FUNCTION take_bling_turn(p_connector text, p_lane text, p_interval double precision, p_patience double precision,
                                OUT granted boolean, OUT seconds double precision)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    queues text[];
    wanted text;
    slot timestamptz := '-infinity';
    taken timestamptz;
    moment timestamptz;
BEGIN
    IF public.actor_role() IS NULL THEN
        RAISE EXCEPTION 'Só quem participa da empresa consulta o Bling.' USING ERRCODE = 'insufficient_privilege';
    END IF;
    queues := public.bling_turn_keys(public.actor_company(), p_connector);
    FOREACH wanted IN ARRAY queues LOOP
        INSERT INTO public.bling_turns (queue, lane, next_at) VALUES (wanted, p_lane, clock_timestamp())
            ON CONFLICT DO NOTHING;
        SELECT t.next_at INTO taken FROM public.bling_turns t WHERE t.queue = wanted AND t.lane = p_lane
            FOR UPDATE;
        slot := greatest(slot, taken);
    END LOOP;
    moment := clock_timestamp();  -- só depois de esperar pelas travas
    slot := greatest(slot, moment);
    seconds := extract(epoch FROM slot - moment);
    granted := seconds <= p_patience;
    IF granted THEN
        UPDATE public.bling_turns t SET next_at = slot + make_interval(secs => p_interval)
            WHERE t.queue = ANY(queues) AND t.lane = p_lane;
    END IF;
END $$
"""

# O Bling pediu uma pausa: ela vale para todos os processos e todas as vias, por no máximo um minuto.
_HOLD = """
CREATE FUNCTION hold_bling(p_connector text, p_seconds double precision) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    until timestamptz := clock_timestamp() + make_interval(secs => least(greatest(p_seconds, 0), 60));
    wanted text;
    kind text;
BEGIN
    IF public.actor_role() IS NULL THEN
        RAISE EXCEPTION 'Só quem participa da empresa consulta o Bling.' USING ERRCODE = 'insufficient_privilege';
    END IF;
    -- Na ordem de take_bling_turn, para um não esperar pelo outro. Uma via ainda sem uso também precisa parar.
    FOREACH wanted IN ARRAY public.bling_turn_keys(public.actor_company(), p_connector) LOOP
        FOREACH kind IN ARRAY ARRAY['common', 'urgent'] LOOP
            INSERT INTO public.bling_turns AS t (queue, lane, next_at) VALUES (wanted, kind, until)
                ON CONFLICT (queue, lane) DO UPDATE SET next_at = greatest(t.next_at, until);
        END LOOP;
    END LOOP;
END $$
"""

# Só sobre a geração em uso: a resposta de uma conexão que já acabou não diz nada da atual. Sem as três últimas, o
# contrato não foi lido, e continua valendo o que se sabia dele.
_NOTE = """
CREATE FUNCTION note_bling_call(p_connector text, p_generation integer, p_failure text, p_duration integer,
                                p_attempts integer, p_limited boolean, p_fingerprint bytea, p_tools text[],
                                p_broken text[]) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    company uuid := public.actor_company();
    moment timestamptz := clock_timestamp();
BEGIN
    IF public.actor_role() IS NULL OR NOT EXISTS (
        SELECT FROM public.bling_connections c
        WHERE c.company_id = company AND c.connector = p_connector AND c.generation = p_generation) THEN
        RETURN false;
    END IF;
    INSERT INTO public.bling_health AS h (company_id, connector, generation) VALUES (company, p_connector, p_generation)
        ON CONFLICT (company_id, connector) DO UPDATE SET generation = excluded.generation, answered_at = NULL,
            duration_ms = NULL, attempts = NULL, failure = NULL, failed_at = NULL, limited_at = NULL,
            tools = NULL, broken = NULL, checked_at = NULL
        WHERE h.generation < excluded.generation;
    UPDATE public.bling_health h SET
            answered_at = CASE WHEN p_failure IS NULL THEN moment ELSE h.answered_at END,
            failure = coalesce(p_failure, h.failure),
            failed_at = CASE WHEN p_failure IS NULL THEN h.failed_at ELSE moment END,
            duration_ms = p_duration, attempts = p_attempts,
            limited_at = CASE WHEN p_limited THEN moment ELSE h.limited_at END,
            changed_at = CASE WHEN h.fingerprint <> p_fingerprint THEN moment ELSE h.changed_at END,
            checked_at = CASE WHEN p_fingerprint IS NULL THEN h.checked_at ELSE moment END,
            fingerprint = coalesce(p_fingerprint, h.fingerprint),
            tools = coalesce(p_tools, h.tools), broken = coalesce(p_broken, h.broken)
        WHERE h.company_id = company AND h.connector = p_connector AND h.generation = p_generation;
    RETURN FOUND;
END $$
"""

_INTERNAL = {"bling_turn_keys(uuid, text)": _KEYS}
_FOR_API = {
    "take_bling_turn(text, text, double precision, double precision)": _TAKE,
    "hold_bling(text, double precision)": _HOLD,
    "note_bling_call(text, integer, text, integer, integer, boolean, bytea, text[], text[])": _NOTE,
}


def _previous(number: str):
    return context.script.get_revision(number).module


def _failures(names: str) -> None:
    _previous("0016")._check("ck_bling_attempts_failure_known", "bling_attempts", f"failure::text IN ({names})")


def _moment(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=True)


def upgrade() -> None:
    known = _previous("0022")._FAILURES
    _failures(f"{known}, {_NEW_FAILURES}")
    op.create_table(
        "bling_health",
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("connector", sa.String(length=20), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        _moment("answered_at"),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("attempts", sa.SmallInteger(), nullable=True),
        sa.Column("failure", sa.String(length=40), nullable=True),
        _moment("failed_at"),
        _moment("limited_at"),
        sa.Column("fingerprint", sa.LargeBinary(), nullable=True),
        sa.Column("tools", sa.ARRAY(sa.Text()), nullable=True),
        sa.Column("broken", sa.ARRAY(sa.Text()), nullable=True),
        _moment("checked_at"),
        _moment("changed_at"),
        sa.CheckConstraint(f"failure::text IN ({known}, {_NEW_FAILURES})", name=op.f("ck_bling_health_failure_known")),
        sa.CheckConstraint("octet_length(fingerprint) = 32", name=op.f("ck_bling_health_fingerprint_is_hash")),
        sa.CheckConstraint("duration_ms >= 0 AND attempts >= 0", name=op.f("ck_bling_health_counts_forward")),
        sa.ForeignKeyConstraint(
            ["company_id", "connector"],
            ["bling_connections.company_id", "bling_connections.connector"],
            name=op.f("fk_bling_health_bling_connections"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("company_id", "connector", name=op.f("pk_bling_health")),
    )
    op.create_table(
        "bling_turns",
        sa.Column("queue", sa.String(length=80), nullable=False),
        sa.Column("lane", sa.String(length=10), nullable=False),
        sa.Column("next_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("lane::text IN ('common', 'urgent')", name=op.f("ck_bling_turns_lane_known")),
        sa.PrimaryKeyConstraint("queue", "lane", name=op.f("pk_bling_turns")),
    )
    for statement in (*_INTERNAL.values(), *_FOR_API.values()):
        op.execute(statement)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {', '.join((*_INTERNAL, *_FOR_API))} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {', '.join(_FOR_API)} TO {_API}")
    # Só quem administra vê a saúde da integração. As vezes, ninguém: são de contas, e não de uma empresa.
    for table in ("bling_health", "bling_turns"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY administration ON bling_health FOR SELECT TO {_API} "
        "USING (company_id = (SELECT actor_company()) AND (SELECT actor_role()) IN ('owner', 'admin'))"
    )
    op.execute(f"GRANT SELECT ON bling_health TO {_API}")


def downgrade() -> None:
    # Nada daqui faz falta: a próxima consulta mede tudo de novo.
    op.execute(f"DROP FUNCTION {', '.join((*_INTERNAL, *_FOR_API))}")
    op.drop_table("bling_turns")
    op.drop_table("bling_health")
    op.execute(f"UPDATE bling_attempts SET failure = 'unexpected' WHERE failure::text IN ({_NEW_FAILURES})")  # noqa: S608
    _failures(_previous("0022")._FAILURES)
