"""A conversa com o ClamAV, contra um `clamd` de mentira nesta máquina. O de verdade está em
`tests/integration/test_scanner_service.py`."""

import asyncio
import socket
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from app.attachments.clamav import ClamAV
from app.attachments.processing import ScannerUnavailable, Verdict

APP = Path(__file__).parents[1] / "app"


def version(age: timedelta = timedelta(hours=5)) -> bytes:
    return f"ClamAV 1.4.7/27900/{(datetime.now() - age).ctime()}\0".encode()


class Pretend:
    """Responde como o `clamd`. `answer` pode ser vazia, que é fechar sem dizer nada, ou None, que é nunca dizer."""

    def __init__(self, answer: bytes | None = b"stream: OK\0", about: bytes | None = None) -> None:
        self.answer, self.about = answer, version() if about is None else about
        self.received, self.pieces = b"", 0
        self.asked, self.left = asyncio.Event(), asyncio.Event()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            if await reader.readuntil(b"\0") == b"zVERSION\0":
                writer.write(self.about)
                return
            while size := int.from_bytes(await reader.readexactly(4)):
                self.received += await reader.readexactly(size)
                self.pieces += 1
            self.asked.set()
            if self.answer is None:
                await reader.read()  # só termina quando o outro lado desiste
                self.left.set()
                return
            writer.write(self.answer)
        finally:
            writer.close()

    async def __aenter__(self) -> ClamAV:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        return ClamAV(*self._server.sockets[0].getsockname())

    async def __aexit__(self, *_) -> None:
        self._server.close()


class ScanTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_whole_file_goes_and_the_answer_is_read(self):
        content = bytes(range(256)) * 1000
        for answer, verdict in (
            (b"stream: OK\0", Verdict.CLEAN),
            (b"stream: Inventada.Para-Testes FOUND\0", Verdict.THREAT),
            (b"stream: Heuristics.Limits.Exceeded.MaxFiles FOUND\0", Verdict.UNREAD),
        ):
            async with (pretend := Pretend(answer)) as scanner:
                self.assertIs(await scanner.scan(content), verdict, answer)
            self.assertEqual((pretend.received, pretend.pieces), (content, 4))

    async def test_what_is_not_an_answer_never_approves(self):
        for answer in (
            b"", b"stream: OK", b"stream: OK\n\0", b"OK\0", b"\0", b"stream:  FOUND\0", b"UNKNOWN COMMAND\0", b"\xff\0",
            b"INSTREAM size limit exceeded. ERROR\0", b"stream: Can't allocate memory ERROR\0", b"x" * 9000 + b"\0",
        ):  # fmt: skip
            async with Pretend(answer) as scanner:
                with self.assertRaises(ScannerUnavailable, msg=answer[:40]):
                    await scanner.scan(b"arquivo")

    async def test_an_old_or_missing_list_of_threats_never_approves(self):
        for about in (
            version(timedelta(days=8)), version(timedelta(days=-2)), b"ClamAV 1.4.7\0", b"",
            b"ClamAV 1.4.7/27900/Xxx Yyy 99 10:00:00 2026\0",
        ):  # fmt: skip
            async with (pretend := Pretend(about=about)) as scanner:
                with self.assertRaises(ScannerUnavailable, msg=about):
                    await scanner.scan(b"arquivo")
            self.assertEqual(pretend.received, b"")

    async def test_nobody_listening(self):
        with socket.socket() as taken:  # reservada e sem ninguém escutando
            taken.bind(("127.0.0.1", 0))
            with self.assertRaises(ScannerUnavailable):
                await ClamAV(*taken.getsockname()).scan(b"arquivo")

    async def test_giving_up_closes_the_conversation(self):
        async with (pretend := Pretend(None)) as scanner:
            scanning = asyncio.create_task(scanner.scan(b"arquivo"))
            await asyncio.wait_for(pretend.asked.wait(), 10)
            scanning.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await scanning
            await asyncio.wait_for(pretend.left.wait(), 10)


class GateTests(unittest.TestCase):
    def test_nothing_in_the_application_turns_it_on(self):
        """O portão da DT-52. Ligar o analisador é uma decisão, e começa por mudar este teste."""
        for name, file in (("clamav", "clamav.py"), ("remotereader", "remote.py")):
            users = [one.name for one in APP.rglob("*.py") if name in one.read_text(encoding="utf-8").lower()]
            self.assertEqual(users, [file])


if __name__ == "__main__":
    unittest.main()
