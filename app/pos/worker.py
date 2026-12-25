"""O que o worker faz com os avisos, e a limpeza do que já cumpriu o papel."""

import logging
import uuid
from collections.abc import Callable

from procrastinate import App
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.engine import Database
from app.jobs.queue import Backoff, Result, idempotent_task
from app.pos.intake import EVENT_TASK

logger = logging.getLogger("app.jobs")

TIMEOUT_SECONDS = 90
RETRY = Backoff(max_attempts=5, first_delay=2)


async def _finish(session: AsyncSession, result: Result) -> None:
    if result["estado"] != "encerrado":
        values = {"event": uuid.UUID(result["evento"]), "state": "done", "outcome": "accepted"}
        await session.execute(text("SELECT finish_bling_event(:event, :state, :outcome)"), values)


def register_pos_tasks(database: Database) -> Callable[[App], None]:
    def register(queue: App) -> None:
        @idempotent_task(queue, EVENT_TASK, timeout=TIMEOUT_SECONDS, effect=_finish, retry=RETRY)
        async def process(*, attempt: int, evento: str) -> Result:
            async with database.transaction() as session:
                step = await session.scalar(text("SELECT begin_bling_event(:event)"), {"event": uuid.UUID(evento)})
            return {"evento": evento, "estado": "encerrado" if step == "finished" else "novo"}

    return register


async def housekeeping(database: Database) -> None:
    """Apaga avisos, tarefas e chaves já concluídos há mais de 30 dias. Os prazos estão na função do banco."""
    async with database.transaction() as session:
        found = (await session.execute(text("SELECT * FROM housekeeping()"))).one()
    if any(found):
        logger.info("Limpeza: %d avisos, %d tarefas e %d resultados antigos.", found.events, found.jobs, found.results)
