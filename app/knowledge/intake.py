"""Da pasta das publicações para o banco: conferir, trocar tudo de uma vez e tirar o que não vale mais.

Roda no worker, de tempos em tempos, e em `python -m ops.knowledge`. Ler a pasta não muda nada: o que está em vigor só
sai por outra publicação, pela validade ou porque a chave que a assinou deixou de ser aceita.
"""

import asyncio
import logging
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from enum import StrEnum
from itertools import batched
from pathlib import Path
from typing import Any

from sqlalchemy import cast, func, insert, select, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import KnowledgeSettings
from app.database.engine import Database
from app.database.models import KnowledgeCandidate, KnowledgeCode, KnowledgeEntry, KnowledgePublication
from app.jobs.worker import Chore
from app.knowledge import index
from app.knowledge.contract import Channel, Exploratory, Received, Refused, Snapshot, current_id, receive

logger = logging.getLogger("app.jobs")
EVERY_SECONDS = 60.0
LIMIT_SECONDS = 900.0
RETRY_TURNS = 10  # de quantas em quantas voltas uma publicação recusada é lida de novo
_ROWS = 1000  # por comando: cada linha tem até 12 valores, e o PostgreSQL aceita 65 mil


class Result(StrEnum):
    OFF = "desligada"
    NOTHING = "nada_publicado"
    SAME = "sem_mudanca"
    RECEIVED = "recebida"
    ENDED = "encerrada"  # venceu ou a chave saiu, e não há outra
    REFUSED = "recusada"


async def _standing(session: AsyncSession, channel: Channel) -> KnowledgePublication | None:
    """A que não foi encerrada, vencida ou não."""
    return await session.scalar(
        select(KnowledgePublication).where(
            KnowledgePublication.channel == channel.value, KnowledgePublication.ended_at.is_(None)
        )
    )


def folder_of(settings: KnowledgeSettings, channel: Channel) -> Path | None:
    return settings.folder if channel is Channel.VERIFIED else settings.exploratory_folder


async def refresh(
    database: Database,
    settings: KnowledgeSettings,
    channel: Channel,
    now: datetime | None = None,
    known_bad: dict[Channel, tuple[str, str]] | None = None,
) -> tuple[Result, str | None]:
    """Uma volta. O segundo valor é o código da recusa, que pode ir para o log.

    `known_bad` lembra a última recusada, para não a ler inteira de novo a cada volta.
    """
    now = now or datetime.now(UTC)
    folder = folder_of(settings, channel) if settings.enabled else None
    trusted = settings.trusted()
    async with database.transaction() as session:
        standing = await _standing(session, channel)
        newest = await session.scalar(
            select(func.max(KnowledgePublication.published_at)).where(KnowledgePublication.channel == channel.value)
        )
    ended = None
    if standing is not None:
        ended = "expired" if standing.expires_at <= now else "untrusted_key" if standing.key_id not in trusted else None
        ended = "withdrawn" if folder is None else ended
        if ended:
            async with database.transaction() as session:
                await _end(session, channel, ended)
            logger.warning("Base técnica: a publicação %s saiu de uso (%s).", channel, ended)
    if folder is None:
        return (Result.ENDED if ended else Result.OFF), None
    found = None
    try:
        found = await asyncio.to_thread(current_id, folder)
        if found is None:
            return (Result.ENDED if ended else Result.NOTHING), None
        if standing is not None and not ended and found == str(standing.snapshot_id):
            return Result.SAME, None
        if known_bad and known_bad.get(channel, ("", ""))[0] == found:
            return Result.REFUSED, known_bad[channel][1]
        # Ler, conferir e montar pode levar segundos em uma base grande: fora do laço de eventos.
        received = await asyncio.to_thread(
            receive, folder, channel, trusted, now, synthetic=settings.synthetic, since=newest
        )
    except Refused as refused:
        logger.warning("Base técnica: a publicação %s foi recusada (%s).", channel, refused.code)
        if known_bad is not None and found:
            known_bad[channel] = found, refused.code
        return Result.REFUSED, refused.code
    if received is None:
        return Result.NOTHING, None
    async with database.transaction() as session:
        made = await _open(session, received)
        if made is None:
            return Result.SAME, None
        await _fill(session, made, received)
    logger.info("Base técnica: publicação %s recebida, %s.", channel, received.content.counts())
    return Result.RECEIVED, None


async def _end(session: AsyncSession, channel: Channel, reason: str) -> None:
    await session.execute(
        text("SELECT end_knowledge_publication(:channel, :reason)"), {"channel": channel.value, "reason": reason}
    )


async def _open(session: AsyncSession, received: Received) -> Any:
    content = received.content
    header = {
        "snapshot_id": str(content.snapshot_id),
        "schema_version": content.schema_version,
        "published_at": content.published_at_utc.isoformat(),
        "expires_at": content.valid_until_utc.isoformat(),
        "key_id": received.key_id,
        "sha256": received.sha256,
        "synthetic": content.contains_synthetic_data,
        "counts": content.counts(),
    }
    statement = select(func.open_knowledge_publication(received.channel.value, cast(header, JSONB)))
    return await session.scalar(statement)


async def _fill(session: AsyncSession, made: Any, received: Received) -> None:
    if isinstance(received.content, Exploratory):
        await _write(session, KnowledgeCandidate, made, index.candidates(received.content))
        return
    assert isinstance(received.content, Snapshot)  # noqa: S101
    # Em partes, para a memória não guardar três cópias da publicação ao mesmo tempo.
    for some in batched(index.entries(received.content), _ROWS):
        await _write(session, KnowledgeEntry, made, ({**vars(entry), "refs": list(entry.refs)} for entry, _ in some))
        await _write(session, KnowledgeCode, made, (vars(code) for _, codes in some for code in codes))


async def _write(session: AsyncSession, table: Any, made: Any, rows: Iterable[dict[str, Any]]) -> None:
    for some in batched(rows, _ROWS):
        await session.execute(insert(table).inline(), [{"publication_id": made, **row} for row in some])


async def refresh_all(
    database: Database,
    settings: KnowledgeSettings,
    now: datetime | None = None,
    known_bad: dict[Channel, tuple[str, str]] | None = None,
) -> dict[Channel, tuple[Result, str | None]]:
    return {channel: await refresh(database, settings, channel, now, known_bad) for channel in Channel}


def knowledge_chores(settings: KnowledgeSettings) -> Sequence[Chore]:
    """Também com o recurso desligado: uma publicação que ficou no banco sai de uso."""
    known_bad: dict[Channel, tuple[str, str]] = {}
    turns = 0

    async def work(database: Database) -> None:
        nonlocal turns
        turns += 1
        if turns % RETRY_TURNS == 0:  # uma entrega pela metade pode ter sido completada, e um relógio, acertado
            known_bad.clear()
        await refresh_all(database, settings, known_bad=known_bad)

    return (Chore("atualizar a base técnica", EVERY_SECONDS, work, LIMIT_SECONDS),)
