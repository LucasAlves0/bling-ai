"""Pergunta ao ClamAV, na própria máquina, se um arquivo traz uma ameaça conhecida.

**Nada na aplicação usa isto ainda**: ligar um analisador depende da decisão da DT-52 (docs/ATTACHMENTS.md). Um
antivírus só conhece o que já foi visto. Ele não substitui o processo isolado, que abre o arquivo depois.

Só uma resposta conhecida vale. Qualquer outra coisa é `ScannerUnavailable`, e o arquivo continua em quarentena.
"""

import asyncio
import re
from contextlib import suppress
from datetime import datetime, timedelta

from app.attachments.processing import ScannerUnavailable, Verdict

_PIECE = 64 * 1024
_ANSWER = 4096  # bytes: um nome de ameaça cabe com folga
_PART = re.compile(r"stream: Heuristics\.Limits\.Exceeded\S* FOUND")  # só leu uma parte (`AlertExceedsMax`)
_FOUND = re.compile(r"stream: \S[^\n]* FOUND")
_MADE = re.compile(r"ClamAV [^/\n]+/\d+/(\w{3} \w{3} [ \d]\d \d\d:\d\d:\d\d \d{4})")


class ClamAV:
    """O `clamd` não tem senha nem cifra: o endereço precisa ser o desta máquina, ou de uma rede só dos dois."""

    def __init__(self, host: str, port: int = 3310, oldest: timedelta = timedelta(days=7)) -> None:
        self._host, self._port, self._oldest = host, port, oldest

    async def scan(self, content: bytes) -> Verdict:
        await self._up_to_date()
        answer = await self._ask(b"zINSTREAM\0", content)
        if answer == "stream: OK":
            return Verdict.CLEAN
        if _PART.fullmatch(answer):
            return Verdict.UNREAD
        if _FOUND.fullmatch(answer):
            return Verdict.THREAT
        raise ScannerUnavailable  # inclusive o limite de tamanho dele: um arquivo que ele não leu não está limpo

    async def _up_to_date(self) -> None:
        """Com a lista velha, "nada encontrado" não quer dizer nada. Uma data no futuro também não serve."""
        found = _MADE.fullmatch(await self._ask(b"zVERSION\0"))
        try:
            age = datetime.now() - datetime.strptime(found[1], "%a %b %d %H:%M:%S %Y") if found else None
        except ValueError:
            age = None
        if age is None or not -timedelta(days=1) < age < self._oldest:
            raise ScannerUnavailable

    async def _ask(self, command: bytes, content: bytes | None = None) -> str:
        writer = None
        try:
            reader, writer = await asyncio.open_connection(self._host, self._port, limit=_ANSWER)
            writer.write(command)
            if content is not None:
                for start in range(0, len(content), _PIECE):
                    piece = content[start : start + _PIECE]
                    writer.write(len(piece).to_bytes(4) + piece)
                    await writer.drain()
                writer.write(bytes(4))
            await writer.drain()
            return (await reader.readuntil(b"\0"))[:-1].decode()
        except (OSError, EOFError, asyncio.LimitOverrunError, UnicodeDecodeError) as exc:
            raise ScannerUnavailable from exc
        finally:
            if writer is not None:  # também quando o prazo de quem chamou acaba no meio
                with suppress(OSError):
                    writer.close()
