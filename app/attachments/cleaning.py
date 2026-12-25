"""Apaga os arquivos que ninguém usou e, se houver um prazo definido, os antigos."""

import logging

from sqlalchemy import text

from app.database.engine import Database
from app.jobs.worker import Chore

logger = logging.getLogger("app.jobs")

BATCH = 200
MAX_BATCHES = 50  # o resto fica para a próxima vez
EVERY_SECONDS = 3600


async def clear(database: Database, days: int | None = None) -> tuple[int, int, int]:
    """Sem uso, vencidos e pela metade. Um lote por transação: se o worker cair, o próximo continua."""
    total = (0, 0, 0)
    for _ in range(MAX_BATCHES):
        async with database.transaction() as session:
            row = await session.execute(
                text("SELECT unused, old, broken FROM clear_attachments(:days, :batch)"), {"days": days, "batch": BATCH}
            )
            found = tuple(row.one())
        total = tuple(map(sum, zip(total, found, strict=True)))
        if max(found) < BATCH:
            break
    unused, old, broken = total
    if unused or old:
        logger.info("Arquivos apagados: %s sem uso e %s pelo prazo.", unused, old)
    if broken:
        logger.warning("Arquivos pela metade, apagados: %s.", broken)
    return total


def cleaning_chore(days: int | None) -> Chore:
    """Roda também com os anexos desligados: o que ficou de quando estavam ligados não pode ficar para sempre."""

    async def do(database: Database) -> None:
        await clear(database, days)

    return Chore("limpeza dos arquivos", EVERY_SECONDS, do)
