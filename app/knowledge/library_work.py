"""O que o worker faz pela biblioteca: abrir um PDF em quarentena e calcular os vetores que faltam.

A análise é a dos anexos: quem procura ameaças responde primeiro, e só então um processo isolado abre o arquivo
(docs/ATTACHMENTS.md). Sem um verificador de verdade, `library_chore` não é ligada, e a API nem aceita um PDF.
"""

import asyncio
import logging
import uuid

from sqlalchemy import text

from app.attachments import sandbox
from app.attachments.files import FileKind
from app.attachments.processing import (
    LEASE,
    PER_TURN,
    REFUSED,
    SCAN_SECONDS,
    WAIT_AGAIN,
    Inspect,
    Scanner,
    ScannerUnavailable,
    Verdict,
)
from app.attachments.sandbox import Broken, ReaderUnavailable
from app.database.engine import Database
from app.jobs.worker import Chore
from app.knowledge.embeddings import Embedder, NoMeaning
from app.knowledge.library import stored
from app.knowledge.passages import MAX_PASSAGES, split

logger = logging.getLogger(__name__)

_AT_ONCE = 16  # trechos por pedido ao modelo
_BATCHES = 20


class LibraryProcessing:
    def __init__(self, database: Database, scanner: Scanner, inspect: Inspect = sandbox.inspect) -> None:
        self._database, self._scanner, self._inspect = database, scanner, inspect

    async def turn(self) -> int:
        for done in range(PER_TURN):
            async with self._database.transaction() as session:
                claimed = (
                    await session.execute(text("SELECT * FROM claim_library_file(:seconds)"), {"seconds": LEASE})
                ).one_or_none()
            if claimed is None:
                return done
            await self._one(claimed)
        return PER_TURN

    async def _one(self, claimed) -> None:
        try:
            async with asyncio.timeout(SCAN_SECONDS):
                verdict = await self._scanner.scan(claimed.content)
        except (ScannerUnavailable, TimeoutError):
            logger.warning("Análise de arquivos indisponível. O documento continua em quarentena.")
            await self._call("release_library_file(:document, :lease, :seconds)", claimed, seconds=WAIT_AGAIN)
            return
        if verdict is not Verdict.CLEAN:
            await self._finish(claimed, REFUSED.get(verdict, "nao_conferido"))
            return
        try:
            found = await self._inspect(FileKind.PDF, claimed.content)
        except ReaderUnavailable:
            logger.warning("Leitor de arquivos indisponível. O documento continua em quarentena.")
            await self._call("release_library_file(:document, :lease, :seconds)", claimed, seconds=WAIT_AGAIN)
            return
        except Broken:  # outra tentativa vem depois do prazo, e a terceira falha recusa o arquivo
            logger.warning("Um documento não pôde ser aberto pelo processo isolado.")
            return
        if found.reason:
            await self._finish(claimed, found.reason)
            return
        passages = await asyncio.to_thread(split, found.texts, numbered=True)
        lost = found.missing or (None if passages else "sem_texto")
        if lost or len(passages) > MAX_PASSAGES:  # um pedaço não pode valer como se fosse o documento inteiro
            await self._finish(claimed, lost or "longo", found.pages)
            return
        about = claimed.about
        rows = stored(passages, claimed.title, about["category"], about["brand"], about["models"])
        await self._finish(claimed, None, found.pages, rows)

    async def _finish(
        self, claimed, refusal: str | None, pages: int | None = None, passages: str | None = None
    ) -> None:
        call = "finish_library_file(:document, :lease, :refusal, :pages, CAST(:passages AS jsonb))"
        if not await self._call(call, claimed, refusal=refusal, pages=pages, passages=passages):
            logger.info("Um documento foi trocado, retirado ou pego por outro worker durante a análise.")

    async def _call(self, function: str, claimed, **values) -> bool:
        async with self._database.transaction() as session:
            return await session.scalar(
                text(f"SELECT {function}"),  # noqa: S608 (só as chamadas acima)
                {"document": claimed.document, "lease": claimed.lease, **values},
            )


def library_chore(scanner: Scanner, inspect: Inspect = sandbox.inspect) -> Chore:
    async def do(database: Database) -> None:
        await LibraryProcessing(database, scanner, inspect).turn()

    return Chore("documentos da biblioteca", 2, do)


async def give_meaning(database: Database, embedder: Embedder) -> int:
    """Calcula os vetores que faltam, ou os de outro modelo. Uma falha deixa o resto para a próxima vez."""
    done = 0
    for _ in range(_BATCHES):
        async with database.transaction() as session:
            rows: list[tuple[uuid.UUID, str]] = [
                (one.passage, one.words)
                for one in await session.execute(
                    text("SELECT * FROM passages_without_meaning(:model, :most)"),
                    {"model": embedder.name, "most": _AT_ONCE},
                )
            ]
        if not rows:
            break
        try:
            vectors = await embedder.embed([words for _, words in rows])
        except NoMeaning:
            break
        async with database.transaction() as session:
            for (passage, _), vector in zip(rows, vectors, strict=True):
                await session.execute(
                    text("SELECT save_passage_meaning(:passage, :model, :vector)"),
                    {"passage": passage, "model": embedder.name, "vector": vector},
                )
        done += len(rows)
    if done:
        logger.info("Biblioteca: %d trechos indexados por significado.", done)
    return done


def meaning_chore(embedder: Embedder) -> Chore:
    async def do(database: Database) -> None:
        await give_meaning(database, embedder)

    return Chore("significado dos trechos da biblioteca", 30, do)
