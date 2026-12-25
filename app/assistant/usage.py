"""O consumo de IA da empresa, para o proprietário. Reserva, estimativa e o que ficou sem contagem não se misturam."""

from dataclasses import dataclass

from sqlalchemy import text

from app.access.context import Identity, company_transaction
from app.access.permissions import Permission
from app.database.engine import Database

# Uma chamada em andamento ou sem fim conhecido conta pela reserva. Os tokens somam só o que o provedor informou.
_TOTALS = """
count(*) FILTER (WHERE u.state <> 'released') AS calls,
count(*) FILTER (WHERE u.state = 'released') AS refused,
count(*) FILTER (WHERE u.state = 'unknown') AS unknown,
coalesce(sum(u.cost), 0)::bigint AS estimated,
coalesce(sum(u.reserved) FILTER (WHERE u.state IN ('reserved', 'unknown')), 0)::bigint AS held,
coalesce(sum(u.input_tokens), 0)::bigint AS input_tokens,
coalesce(sum(u.output_tokens), 0)::bigint AS output_tokens
"""
_PERIOD = "FROM ai_usage u WHERE u.company_id = :company AND u.created_at > now() - make_interval(hours => :hours)"
_WHOLE = f"SELECT {_TOTALS} {_PERIOD}"  # noqa: S608 (só textos fixos)
_BY_MODEL = f"SELECT u.model AS key, {_TOTALS} {_PERIOD} GROUP BY u.model ORDER BY sum(u.counted) DESC, u.model"  # noqa: S608
_BY_PERSON = f"""
SELECT (SELECT name FROM users WHERE id = u.user_id) AS key, {_TOTALS} {_PERIOD}
GROUP BY u.user_id ORDER BY sum(u.counted) DESC, u.user_id LIMIT 20
"""  # noqa: S608

DAY, MONTH = 24, 24 * 30


@dataclass(frozen=True)
class Total:
    calls: int
    refused: int  # recusadas pelo provedor antes de gerar
    unknown: int  # sem fim conhecido: valem a reserva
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


async def consumption(database: Database, who: Identity) -> Consumption:
    async with company_transaction(database, who) as operation:
        operation.access.require(Permission.MANAGE_ASSISTANT)

        async def read(statement: str, hours: int) -> tuple[Total, ...]:
            rows = await operation.session.execute(text(statement), {"company": who.company_id, "hours": hours})
            return tuple(Total(**row) for row in rows.mappings())

        (day,), (month,) = await read(_WHOLE, DAY), await read(_WHOLE, MONTH)
        return Consumption(day, month, await read(_BY_MODEL, MONTH), await read(_BY_PERSON, MONTH))
