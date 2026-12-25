"""Por quanto tempo uma conversa parada é guardada. Sem um prazo definido, até a pessoa apagar."""

import logging

from sqlalchemy import text

from app.database.engine import Database
from app.jobs.worker import Chore

logger = logging.getLogger("app.jobs")

BATCH = 200
MAX_BATCHES = 50  # o resto fica para a próxima vez
EVERY_SECONDS = 3600


async def expire(database: Database, days: int) -> int:
    """Um lote por transação. Se o worker cair no meio, o próximo continua de onde parou."""
    gone = 0
    for _ in range(MAX_BATCHES):
        async with database.transaction() as session:
            found = await session.scalar(
                text("SELECT expire_conversations(:days, :batch)"), {"days": days, "batch": BATCH}
            )
        gone += found
        if found < BATCH:
            break
    if gone:
        logger.info("Conversas apagadas pelo prazo de %s dias: %s.", days, gone)
    return gone


def retention_chores(days: int | None) -> tuple[Chore, ...]:
    if days is None:
        return ()

    async def sweep(database: Database) -> None:
        await expire(database, days)

    return (Chore("prazo das conversas", EVERY_SECONDS, sweep),)
