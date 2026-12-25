"""Do envio ao uso: o worker pega um arquivo em quarentena, procura ameaças, abre em um processo isolado e responde.

Cada arquivo é pego por um prazo, com um código novo. Se o worker cair, outro pega depois do prazo, e a resposta do
primeiro, atrasada, é recusada pelo banco: o código dela não vale mais. Nenhuma transação fica aberta na análise.
"""

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import Enum, auto
from typing import Protocol

from sqlalchemy import text

from app.attachments import sandbox
from app.attachments.files import FileKind
from app.attachments.sandbox import Broken, Inspected
from app.database.engine import Database
from app.jobs.worker import Chore

logger = logging.getLogger(__name__)

LEASE = 120  # mais que a varredura e a abertura juntas
SCAN_SECONDS = 30
WAIT_AGAIN = 60
PER_TURN = 10

Inspect = Callable[[FileKind, bytes], Awaitable[Inspected]]


class Verdict(Enum):
    CLEAN = auto()
    THREAT = auto()


class ScannerUnavailable(Exception):
    """Sem resposta não há aprovação: o arquivo volta para a quarentena e espera."""


class Scanner(Protocol):
    """Quem procura ameaças conhecidas. Ainda não há um de verdade: o único que existe fica nos testes."""

    async def scan(self, content: bytes) -> Verdict: ...


@dataclass(frozen=True)
class Claimed:
    id: uuid.UUID
    lease: uuid.UUID
    kind: FileKind
    content: bytes


class Processing:
    def __init__(self, database: Database, scanner: Scanner, inspect: Inspect = sandbox.inspect) -> None:
        self._database, self._scanner, self._inspect = database, scanner, inspect

    async def turn(self) -> int:
        """Quantos arquivos foram analisados. Um por vez: a máquina também roda o banco e a API."""
        for done in range(PER_TURN):
            claimed = await self._claim()
            if claimed is None:
                return done
            await self._one(claimed)
        return PER_TURN

    async def _claim(self) -> Claimed | None:
        async with self._database.transaction() as session:
            found = (
                await session.execute(text("SELECT * FROM claim_attachment(:seconds)"), {"seconds": LEASE})
            ).one_or_none()
        return found and Claimed(found.attachment, found.lease, FileKind(found.kind), found.content)

    async def _one(self, claimed: Claimed) -> None:
        try:
            async with asyncio.timeout(SCAN_SECONDS):
                verdict = await self._scanner.scan(claimed.content)
        except (ScannerUnavailable, TimeoutError):
            logger.warning("Análise de arquivos indisponível. O arquivo continua em quarentena.")
            await self._call("release_attachment(:id, :lease, :seconds)", claimed, seconds=WAIT_AGAIN)
            return
        if verdict is not Verdict.CLEAN:
            await self._finish(claimed, Inspected(reason="ameaca"))
            return
        try:
            found = await self._inspect(claimed.kind, claimed.content)
        except Broken:
            # O prazo continua correndo: outra tentativa vem depois dele, e a terceira falha recusa o arquivo.
            logger.warning("Um arquivo não pôde ser aberto pelo processo isolado.")
            return
        await self._finish(claimed, found)

    async def _finish(self, claimed: Claimed, found: Inspected) -> None:
        kept = await self._call(
            "finish_attachment(:id, :lease, :reason, :content, :pages, :width, :height)",
            claimed,
            reason=found.reason,
            content=found.content or None,
            pages=found.pages,
            width=found.width,
            height=found.height,
        )
        if not kept:
            logger.info("Um arquivo foi apagado, ou pego por outro worker, durante a análise.")

    async def _call(self, function: str, claimed: Claimed, **values) -> bool:
        async with self._database.transaction() as session:
            return await session.scalar(
                text(f"SELECT {function}"),  # noqa: S608 (só as duas chamadas acima)
                {"id": claimed.id, "lease": claimed.lease, **values},
            )


def attachment_chore(scanner: Scanner, inspect: Inspect = sandbox.inspect) -> Chore:
    async def do(database: Database) -> None:
        await Processing(database, scanner, inspect).turn()

    return Chore("arquivos da conversa", 2, do)
