"""O consumo de IA da empresa, para o proprietário. Reserva, estimativa e o que ficou sem contagem não se misturam."""

from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.access.context import Identity, company_transaction
from app.access.permissions import Permission
from app.database.engine import Database

# Uma chamada em andamento ou sem fim conhecido conta pela reserva. Os tokens somam só o que o provedor informou.
_TOTALS = """
count(*) FILTER (WHERE u.state <> 'released') AS calls,
count(*) FILTER (WHERE u.state = 'released') AS refused,
count(*) FILTER (WHERE u.state = 'unknown') AS unknown,
count(*) FILTER (WHERE u.state = 'settled') AS settled,
count(*) FILTER (WHERE u.mismatch = 'over_reserve') AS over,
count(*) FILTER (WHERE u.mismatch = 'inconsistent') AS inconsistent,
coalesce(sum(u.cost), 0)::bigint AS estimated,
coalesce(sum(u.reserved) FILTER (WHERE u.state IN ('reserved', 'unknown')), 0)::bigint AS held,
coalesce(sum(u.input_tokens), 0)::bigint AS input_tokens,
coalesce(sum(u.output_tokens), 0)::bigint AS output_tokens
"""
_PERIOD = "FROM ai_usage u WHERE u.company_id = :company AND u.created_at > now() - make_interval(hours => :hours)"
_WHOLE = f"SELECT {_TOTALS} {_PERIOD}"  # noqa: S608 (só textos fixos)
# Cada divisão, com o nome que aparece. As vinte maiores bastam para achar o que pesa.
_NAMED = {
    "provider": "u.provider",
    "model": "u.model",
    "feature": "u.feature",
    "user_id": "(SELECT name FROM users WHERE id = u.user_id)",
}
_DIVIDED = {
    column: f"SELECT {name} AS key, {_TOTALS} {_PERIOD} GROUP BY u.{column} "  # noqa: S608
    f"ORDER BY sum(u.counted) DESC, u.{column} LIMIT 20"
    for column, name in _NAMED.items()
}

DAY, MONTH = 24, 24 * 30


@dataclass(frozen=True)
class Total:
    calls: int
    refused: int  # recusadas pelo provedor antes de gerar
    unknown: int  # sem fim conhecido: valem a reserva
    settled: int  # com o uso informado pelo provedor
    over: int  # das acertadas, as que gastaram mais do que o reservado
    inconsistent: int  # das sem fim conhecido, as que vieram com uma contagem impossível
    estimated: int
    held: int
    input_tokens: int
    output_tokens: int
    key: str | None = None


@dataclass(frozen=True)
class Consumption:
    day: Total
    month: Total
    models: tuple[Total, ...]
    people: tuple[Total, ...]


async def total_of(session: AsyncSession, who: Identity, hours: int, by: str | None = None) -> tuple[Total, ...]:
    rows = await session.execute(text(_DIVIDED[by] if by else _WHOLE), {"company": who.company_id, "hours": hours})
    return tuple(Total(**row) for row in rows.mappings())


async def consumption(database: Database, who: Identity) -> Consumption:
    async with company_transaction(database, who) as operation:
        operation.access.require(Permission.MANAGE_ASSISTANT)
        session = operation.session
        (day,), (month,) = await total_of(session, who, DAY), await total_of(session, who, MONTH)
        return Consumption(
            day, month, await total_of(session, who, MONTH, "model"), await total_of(session, who, MONTH, "user_id")
        )
