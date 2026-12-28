"""O sinal de vida do worker não prova que ele trabalha (AUD-02-04, Issue 142).

Revisão: 0059
Anterior: 0058

`service_health` passa a dizer também se a fila de todos anda. São só duas respostas, sim ou não: a fila é de todas as
empresas, e um horário ou uma contagem contaria a uma o movimento da outra.
"""

from alembic import context, op

revision = "0059"
down_revision = "0058"
branch_labels = None
depends_on = None

_NAME = "service_health(integer)"
_DECLARED = ("OUT files jsonb)", "OUT files jsonb,\n                               OUT queue jsonb)")
# `late`: uma tarefa que já podia ter começado há dois minutos. `moving`: alguma começou ou terminou desde então.
_COUNTED = (
    "    SELECT max(w.last_heartbeat) INTO worker_seen_at FROM fila.procrastinate_workers w;\n",
    """    SELECT max(w.last_heartbeat) INTO worker_seen_at FROM fila.procrastinate_workers w;
    SELECT jsonb_build_object(
        'late', EXISTS (SELECT FROM fila.procrastinate_jobs j WHERE j.status = 'todo' AND coalesce(j.scheduled_at,
            (SELECT min(v.at) FROM fila.procrastinate_events v WHERE v.job_id = j.id))
            < clock_timestamp() - interval '2 minutes'),
        'moving', EXISTS (SELECT FROM fila.procrastinate_events v WHERE v.at > clock_timestamp() - interval '2 minutes'
            AND v.type IN ('started', 'succeeded', 'failed', 'deferred_for_retry'))) INTO queue;
""",
)


def _previous(number: str):
    return context.script.get_revision(number).module


def _swap(definition: str) -> None:
    op.execute(f"DROP FUNCTION {_NAME}")
    op.execute(definition)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {_NAME} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {_NAME} TO bling_ai_api")


def upgrade() -> None:
    _swap(_previous("0057")._change(_previous("0050")._HEALTH, _DECLARED, _COUNTED))


def downgrade() -> None:
    _swap(_previous("0050")._HEALTH)
