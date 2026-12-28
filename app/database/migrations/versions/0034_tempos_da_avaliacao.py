"""Quanto demora cada passo de uma sugestão, e de quando é o estoque que ela usou. Desenho em docs/OFFERS.md.

Revisão: 0034
Anterior: 0033

A decisão passa a guardar quando o aviso chegou e quando o Bling informou o estoque. Sem isso, não há como dizer onde o
tempo foi gasto, nem se a sugestão ainda seria útil no balcão.
"""

import sqlalchemy as sa
from alembic import context, op

revision = "0034"
down_revision = "0033"
branch_labels = None
depends_on = None

_WORKER = "bling_ai_worker"
_FINISH = "finish_offer_decision(uuid, integer, text, jsonb, integer)"
_EMIT = (
    "emit_offer(uuid, integer, integer, uuid, uuid, uuid, uuid, numeric, jsonb, integer, boolean, integer, integer, "
    "integer)"
)
_NEW_FINISH = "finish_offer_decision(uuid, integer, text, jsonb, integer, timestamptz)"
_NEW_EMIT = _EMIT.replace("jsonb, integer, boolean", "jsonb, integer, timestamptz, boolean")


def _previous(number: str):
    return context.script.get_revision(number).module


def _change(source: str, *changes: tuple[str, str]) -> str:
    return _previous("0025")._change(source, *changes)


def _ask(timed: bool) -> str:
    text = _change(_previous("0033")._ASK, ("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION"))
    if not timed:
        return text
    return _change(
        text,
        ("    happened timestamptz;", "    happened timestamptz;\n    arrived timestamptz;"),
        (
            "SELECT max(least(e.occurred_at, e.received_at)) INTO happened",
            "SELECT max(least(e.occurred_at, e.received_at)), max(e.received_at) INTO happened, arrived",
        ),
        ("revision, event_at, created_at)", "revision, event_at, received_at, created_at)"),
        ("sale.revision, happened, clock_timestamp())", "sale.revision, happened, arrived, clock_timestamp())"),
    )


def _timed() -> dict[str, str]:
    base = _previous("0033")
    return {
        _NEW_FINISH: _change(
            base._FINISH,
            ("p_calls integer) RETURNS", "p_calls integer, p_stock_at timestamptz) RETURNS"),
            ("stock_calls = p_calls,", "stock_calls = p_calls, stock_at = p_stock_at,"),
        ),
        _NEW_EMIT: _change(
            base._EMIT,
            ("p_calls integer, p_live", "p_calls integer, p_stock_at timestamptz, p_live"),
            ("stock_calls = p_calls,", "stock_calls = p_calls, stock_at = p_stock_at,"),
        ),
    }


def _swap(old: tuple[str, ...], new: dict[str, str]) -> None:
    op.execute(f"DROP FUNCTION {', '.join(old)}")
    for statement in new.values():
        op.execute(statement)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {', '.join(new)} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {', '.join(new)} TO {_WORKER}")


def upgrade() -> None:
    for name in ("received_at", "stock_at"):
        op.add_column("offer_decisions", sa.Column(name, sa.DateTime(timezone=True), nullable=True))
    op.execute(_ask(timed=True))
    _swap((_FINISH, _EMIT), _timed())


def downgrade() -> None:
    base = _previous("0033")
    _swap((_NEW_FINISH, _NEW_EMIT), {_FINISH: base._FINISH, _EMIT: base._EMIT})
    op.execute(_ask(timed=False))
    for name in ("stock_at", "received_at"):
        op.drop_column("offer_decisions", name)
