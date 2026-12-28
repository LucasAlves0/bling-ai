"""A releitura das vendas acompanhadas e a análise de arquivos na saúde (Issue 191).

Revisão: 0061
Anterior: 0060

Defeitos achados pelo benchmark do toolkit (docs/TOOLKIT_BENCHMARK.md) nas funções publicadas:

- As tentativas rápidas de uma tarefa contavam, cada uma, como uma falha da venda: meio minuto sem resposta do Bling
  adiava a releitura em 80 minutos. `pos_orders.retry_at` guarda até quando vai a espera da última falha contada, e uma
  falha dentro dela não conta de novo nem a alonga.
- Depois de 10 falhas, um aviso novo encontrava a venda já desistida, e a primeira falha dele também desistia.
- Uma leitura sem mudança cancelava a releitura de 6 horas de uma venda encerrada. Ela passa a valer da última mudança.
- Dois avisos do mesmo pedido, sem a venda ainda guardada, travavam um ao outro. A venda nasce antes, e os avisos são
  travados em uma ordem só.
- `service_health` conta os arquivos recusados porque a própria análise falhou.
"""

import sqlalchemy as sa
from alembic import context, op

revision = "0061"
down_revision = "0060"
branch_labels = None
depends_on = None

_OPEN = "open_pos_claim(uuid, text, integer, text)"
_CLAIM = "claim_pos_order(uuid)"
_SETTLE = "settle_pos_order(uuid, integer, uuid[], boolean, text, jsonb)"
_HEALTH = "service_health(integer)"
_GIVE_UP = 10  # o mesmo de 0029
_LATER = "6 hours"

# Os avisos de uma venda desistida já terminaram: um que espera chegou depois.
_STARTS_AGAIN = (
    "    -- Se esta leitura nunca terminar, alguém a refaz.\n    UPDATE public.pos_orders o SET claims = o.claims + 1,",
    f"""    -- Se esta leitura nunca terminar, alguém a refaz.
    UPDATE public.pos_orders o SET claims = o.claims + 1,
            failures = CASE WHEN o.failures >= {_GIVE_UP} AND events IS NOT NULL THEN 0 ELSE o.failures END,""",  # noqa: S608 (só constantes daqui)
)
_IN_ORDER = (
    "    PERFORM FROM public.pos_orders o WHERE o.company_id = known.company_id AND o.connector = known.connector\n"
    "        AND o.generation = known.generation AND o.order_ref = known.order_ref FOR UPDATE;\n",
    """    INSERT INTO public.pos_orders (company_id, connector, generation, order_ref, version, created_at)
        SELECT c.company_id, c.connector, c.generation, known.order_ref, 0, clock_timestamp()
        FROM public.bling_connections c JOIN public.companies n ON n.id = c.company_id AND n.deactivated_at IS NULL
        WHERE c.company_id = known.company_id AND c.connector = known.connector AND c.status = 'active'
          AND c.generation = known.generation
        ON CONFLICT ON CONSTRAINT uq_pos_orders_order DO NOTHING;
    PERFORM FROM public.pos_orders o WHERE o.company_id = known.company_id AND o.connector = known.connector
        AND o.generation = known.generation AND o.order_ref = known.order_ref FOR UPDATE;
    PERFORM FROM public.bling_events e WHERE e.company_id = known.company_id AND e.connector = known.connector
        AND e.generation = known.generation AND e.order_ref = known.order_ref AND e.state = 'pending'
        ORDER BY e.id FOR UPDATE;
""",
)
_COUNTS_ONCE = (
    (
        "    tries := CASE WHEN p_doubt IS NULL THEN 0 ELSE known.failures + 1 END;\n",
        """    tries := CASE WHEN p_doubt IS NULL THEN 0
        WHEN known.failures > 0 AND moment < known.retry_at THEN known.failures ELSE known.failures + 1 END;
    again := CASE WHEN p_doubt IS NULL THEN NULL
        WHEN tries = known.failures THEN known.retry_at
        ELSE moment + least(interval '5 minutes' * 2 ^ (tries - 1), interval '6 hours') END;
""",
    ),
    ("    tries integer;\n", "    tries integer;\n    again timestamptz;\n"),
    (
        "                WHEN p_doubt IS NOT NULL THEN moment + least(interval '5 minutes' * 2 ^ (tries - 1), "
        "interval '6 hours')\n",
        "                WHEN p_doubt IS NOT NULL THEN again\n",
    ),
    ("doubt = p_doubt, failures = tries,", "doubt = p_doubt, failures = tries, retry_at = again,"),
    (
        "                WHEN changed AND coalesce(o.last_event_at, o.created_at) > moment - interval '2 days'\n"
        f"                    THEN moment + interval '{_LATER}' END,",
        "                WHEN coalesce(o.last_event_at, o.created_at) > moment - interval '2 days'\n"
        f"                    AND (changed OR o.changed_at > moment - interval '{_LATER}')\n"
        f"                    THEN CASE WHEN changed THEN moment ELSE o.changed_at END + interval '{_LATER}' END,",
    ),
)
_FILES = (
    "        'waiting', count(*) FILTER (WHERE a.state::text IN ('quarantine', 'processing')),\n"
    "        'waiting_since', min(a.created_at)",
    "        'failed', count(*) FILTER (WHERE a.created_at > since AND a.reason = 'falha'),\n"
    "        'waiting', count(*) FILTER (WHERE a.state::text IN ('quarantine', 'processing')),\n"
    "        'waiting_since', min(a.created_at)",
)
_CHANGES = {_OPEN: (_STARTS_AGAIN,), _CLAIM: (_IN_ORDER,), _SETTLE: _COUNTS_ONCE, _HEALTH: (_FILES,)}


def _alter(name: str, *changes: tuple[str, str]) -> None:
    context.script.get_revision("0058").module._alter(name, *changes)


def upgrade() -> None:
    op.add_column("pos_orders", sa.Column("retry_at", sa.DateTime(timezone=True), nullable=True))
    # A espera em curso continua: a próxima falha só conta depois dela.
    op.execute("UPDATE pos_orders SET retry_at = due_at WHERE failures > 0")
    for name, changes in _CHANGES.items():
        _alter(name, *changes)


def downgrade() -> None:
    for name, changes in _CHANGES.items():
        _alter(name, *((new, old) for old, new in reversed(changes)))
    op.drop_column("pos_orders", "retry_at")
