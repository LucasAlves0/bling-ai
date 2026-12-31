"""A conversa entre o worker e o contêiner do leitor. Aqui o socket é uma porta desta máquina, para valer no Windows.

As paredes em volta dele são medidas em `integration/test_reader_service.py`, com o Docker.
"""

import asyncio
import json
import sys
import unittest
from contextlib import suppress
from unittest.mock import mock_open, patch

from attachment_samples import manual

from app.attachments import remote, sandbox
from app.attachments.files import MAX_BYTES, FileKind
from app.attachments.remote import RemoteReader, Service
from app.attachments.sandbox import Broken, Inspected, ReaderUnavailable

GOOD = Inspected(content=b"%PDF-copia", pages=2, texts=("um", "ção \n dois"), missing="longo")


class RemoteTestCase(unittest.IsolatedAsyncioTestCase):
    async def attended_by(self, attend) -> RemoteReader:
        self.over = over = asyncio.Semaphore(0)

        async def whole(reader, writer):
            try:
                await attend(reader, writer)
            finally:
                over.release()

        server = await asyncio.start_server(whole, "127.0.0.1", 0)
        self.addCleanup(server.close)
        self.port = server.sockets[0].getsockname()[1]
        dialed = patch.object(remote.asyncio, "open_unix_connection", self.dial, create=True)
        dialed.start()
        self.addCleanup(dialed.stop)
        return RemoteReader("/canal/leitor.sock")

    async def dial(self, _path: str):
        return await asyncio.open_connection("127.0.0.1", self.port)

    async def says(self, answer: bytes, hello: bytes = b"+") -> RemoteReader:
        """Um leitor tomado por quem não devia: responde o que quiser."""

        async def attend(reader, writer):
            writer.write(hello)
            if await reader.readline():
                await reader.readexactly(1)
                writer.write(answer)
                await writer.drain()
            writer.close()

        return await self.attended_by(attend)

    async def settled(self) -> None:
        """Até o outro lado acabar de atender."""
        await asyncio.wait_for(self.over.acquire(), 10)


class ConversationTests(RemoteTestCase):
    async def test_the_file_goes_and_the_answer_comes_back_whole(self):
        seen = []

        async def inspect(kind, content):
            seen.append((kind, content))
            return GOOD if len(seen) == 1 else Inspected(reason="protegido")

        reader = await self.attended_by(Service(inspect).attend)
        content = b"%PDF-" + bytes(range(256)) * 4000
        self.assertEqual(await reader.inspect(FileKind.PDF, content), GOOD)
        self.assertEqual(await reader.inspect(FileKind.PNG, b"x"), Inspected(reason="protegido"))
        self.assertEqual(seen, [(FileKind.PDF, content), (FileKind.PNG, b"x")])

    async def test_with_the_real_reader(self):
        reader, given = await self.attended_by(Service().attend), manual("Código: 0012-A")
        found, here = await reader.inspect(FileKind.PDF, given), await sandbox.inspect(FileKind.PDF, given)
        self.assertEqual((found.pages, found.texts, found.reason), (here.pages, here.texts, None))
        self.assertIn("0012-A", found.texts[0])

    async def test_an_answer_that_lies_is_worth_nothing(self):
        for answer in (
            b"", b"%PDF-", b'{"ok": true, "pages": 1}\n<html>', b'{"ok": true, "pages": -1}\n%PDF-',
            b'{"ok": true, "pages": 1, "texts": ["a", "b"]}\n%PDF-',
            b'{"ok": true, "pages": 1}\n%PDF-' + b"x" * sandbox.MAX_ANSWER,
        ):  # fmt: skip
            with self.subTest(answer[:50]), self.assertRaises(Broken):
                await (await self.says(answer)).inspect(FileKind.PDF, b"x")

    async def test_a_reason_made_up_is_not_shown(self):
        reader = await self.says(b'{"ok": false, "reason": "<b>ligue para mim</b>"}\n')
        self.assertEqual((await reader.inspect(FileKind.PDF, b"x")).reason, "invalido")

    async def test_nobody_there_is_not_the_fault_of_the_file(self):
        for hello in (b"", b"-", b"?"):
            with self.subTest(hello), self.assertRaises(ReaderUnavailable):
                await (await self.says(b"", hello)).inspect(FileKind.PDF, b"x")
        with (
            patch.object(remote.asyncio, "open_unix_connection", side_effect=FileNotFoundError, create=True),
            self.assertRaises(ReaderUnavailable),
        ):
            await RemoteReader("/canal/leitor.sock").inspect(FileKind.PDF, b"x")

    async def test_a_silent_one_is_left_in_time(self):
        async def attend(reader, writer):
            await reader.read()
            writer.close()

        reader = await self.attended_by(attend)
        with patch.object(remote, "HELLO_SECONDS", 0.05), self.assertRaises(ReaderUnavailable):
            await reader.inspect(FileKind.PDF, b"x")
        with patch.object(remote, "SECONDS", 0.05):

            async def greet(reader, writer):
                writer.write(b"+")
                await attend(reader, writer)

            with self.assertRaises(Broken):
                await (await self.attended_by(greet)).inspect(FileKind.PDF, b"x")


class ServiceTests(RemoteTestCase):
    async def test_who_arrives_with_the_house_full_is_told_at_once(self):
        go, inside = asyncio.Event(), asyncio.Semaphore(0)

        async def slow(*_):
            inside.release()
            await go.wait()
            return GOOD

        reader = await self.attended_by(Service(slow).attend)
        working = [asyncio.create_task(reader.inspect(FileKind.PDF, b"x")) for _ in range(remote.AT_ONCE)]
        for _ in working:
            await asyncio.wait_for(inside.acquire(), 10)
        with self.assertRaises(ReaderUnavailable):
            await reader.inspect(FileKind.PDF, b"x")
        go.set()
        self.assertEqual(await asyncio.gather(*working), [GOOD] * remote.AT_ONCE)
        self.assertEqual(await reader.inspect(FileKind.PDF, b"x"), GOOD)  # o lugar voltou

    async def test_giving_up_ends_the_reading_there(self):
        started, ended = asyncio.Event(), asyncio.Event()

        async def slow(*_):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                ended.set()

        reader = await self.attended_by(Service(slow).attend)
        asking = asyncio.create_task(reader.inspect(FileKind.PDF, b"x"))
        await asyncio.wait_for(started.wait(), 10)
        with self.assertLogs("app.attachments.remote", "WARNING"):
            asking.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await asking
            await asyncio.wait_for(ended.wait(), 10)
            await self.settled()

    async def test_what_is_not_a_request_is_never_opened(self):
        async def never(*_):
            self.fail("abriu")

        await self.attended_by(Service(never).attend)
        for asked in (b"\n", b"exe 3\nabc", b"pdf\n", b"pdf 0\n", f"pdf {MAX_BYTES + 1}\n".encode(), b"pdf -1\n",
                      b"pdf 9\ncurto", b"\xff\xff 3\nabc", b"x" * 200_000):  # fmt: skip
            with self.subTest(asked[:20]), self.assertLogs("app.attachments.remote", "WARNING") as logs:
                reader, writer = await self.dial("")
                self.assertEqual(await reader.readexactly(1), b"+")
                writer.write(asked)
                writer.write_eof()
                with suppress(ConnectionError):  # fechou com bytes por ler
                    self.assertEqual(await reader.read(), b"")
                await self.settled()
                writer.close()
            self.assertNotIn("abc", str(logs.output))

    async def test_a_reader_that_breaks_says_nothing_and_goes_on(self):
        answers = [Broken, GOOD]

        async def inspect(*_):
            if (now := answers.pop(0)) is Broken:
                raise Broken
            return now

        reader = await self.attended_by(Service(inspect).attend)
        with self.assertLogs("app.attachments.remote", "WARNING"), self.assertRaises(Broken):
            await reader.inspect(FileKind.PDF, b"x")
        self.assertEqual(await reader.inspect(FileKind.PDF, b"x"), GOOD)

    async def test_asking_only_if_it_is_alive_leaves_no_warning(self):
        await self.attended_by(Service().attend)
        with self.assertNoLogs("app.attachments.remote", "WARNING"):
            reader, writer = await self.dial("")
            self.assertEqual(await reader.readexactly(1), b"+")
            writer.write_eof()
            self.assertEqual(await reader.read(), b"")
            writer.close()

    def test_every_text_that_fits_comes_back(self):
        """O pior caso do cabeçalho: cada letra vira seis bytes."""
        found = Inspected(content=b"%PDF-", pages=1, texts=("\u4e00" * 100_000,))
        self.assertEqual(sandbox.accepted(FileKind.PDF, remote._written(found)), found)
        self.assertNotIn(b"\n", json.dumps({"texts": ["a\nb"]}).encode())


@unittest.skipUnless(sys.platform == "linux", "o serviço só existe no Linux")
class WallTests(unittest.TestCase):
    def test_outside_the_container_it_does_not_start(self):
        network = [(1, "lo"), (2, "eth0")]
        with (
            patch.object(remote.socket, "if_nameindex", return_value=network),
            self.assertRaises(SystemExit) as refused,
        ):
            remote.main()
        for wall in ("disco só de leitura", "sem rede"):
            self.assertIn(wall, str(refused.exception))


class LimitTests(unittest.TestCase):
    def test_a_limit_that_cannot_be_read_or_holds_nothing_is_no_limit(self):
        for name, said, limited in (
            ("memory.max", "1610612736\n", True),
            ("memory.max", "17179869184\n", False),
            ("pids.max", "32\n", True),
            ("pids.max", "4617\n", False),  # o que o systemd põe sozinho, na máquina da CI
            ("cpu.max", "150000 100000\n", True),
            ("cpu.max", "800000 100000\n", False),
            ("cpu.max", "max 100000\n", False),
            *((one, said, False) for one in ("memory.max", "pids.max") for said in ("max\n", "0\n", "")),
        ):
            with self.subTest(name, said=said), patch("builtins.open", mock_open(read_data=said)):
                self.assertEqual(remote._limited(name), limited)
        with patch("builtins.open", side_effect=FileNotFoundError):
            self.assertFalse(remote._limited("memory.max"))


if __name__ == "__main__":
    unittest.main()
