"""Um pedido que nunca termina de chegar (AUD-02-06). Sem banco, com o servidor de verdade em uma porta local."""

import asyncio
import json
import socket
import threading
import time
import unittest

import uvicorn
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from app.http_security import BODY_SECONDS, MAX_BODY_BYTES, BodyLimitMiddleware

SECONDS = 1.0


class DeadlineTests(unittest.IsolatedAsyncioTestCase):
    """O que o servidor entrega ao Teseu, uma mensagem por vez."""

    async def run_with(self, *parts, seconds: float = 0.2, path: str = "/x"):
        """Cada parte é uma mensagem ou uma espera. Depois da última, silêncio."""
        waiting, sent, reached = list(parts), [], []

        async def receive() -> dict:
            while waiting:
                part = waiting.pop(0)
                if isinstance(part, dict):
                    return part
                await asyncio.sleep(part)
            await asyncio.Event().wait()

        async def send(message: dict) -> None:
            sent.append(message)

        async def app(scope, receive, send) -> None:
            reached.append(await receive())

        scope = {"type": "http", "method": "POST", "path": path, "headers": []}
        await asyncio.wait_for(BodyLimitMiddleware(app, seconds)(scope, receive, send), 5)
        return (sent[0]["status"] if sent else None), reached

    @staticmethod
    def part(body: bytes = b"x", more: bool = True) -> dict:
        return {"type": "http.request", "body": body, "more_body": more}

    async def test_silence_and_drops_meet_the_same_total(self):
        self.assertEqual(await self.run_with(), (408, []))
        self.assertEqual(await self.run_with(self.part()), (408, []))
        drops = [item for _ in range(100) for item in (self.part(), 0.05)]  # cada pedaço chega em tempo
        self.assertEqual(await self.run_with(*drops), (408, []))

    async def test_a_page_that_left_gets_no_answer(self):
        self.assertEqual(await self.run_with(self.part(), {"type": "http.disconnect"}), (None, []))

    async def test_the_size_still_comes_first(self):
        self.assertEqual(await self.run_with(self.part(b"x" * (MAX_BODY_BYTES + 1))), (413, []))

    async def test_a_slow_and_honest_request_arrives_whole(self):
        status, [found] = await self.run_with(self.part(b"um "), 0.05, self.part(b"dois", more=False))
        self.assertEqual((status, found["body"]), (None, b"um dois"))

    async def test_the_server_can_still_cancel_it(self):
        task = asyncio.create_task(self.run_with(self.part(), seconds=60))
        await asyncio.sleep(0.05)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task

    async def test_an_upload_has_its_own_limit(self):
        """Quem o lê é a rota, com o prazo e o tamanho dela, em `app/attachments/files.py`."""
        path = "/conversas/00000000-0000-0000-0000-000000000000/anexos"
        _, [found] = await self.run_with(self.part(), path=path)
        self.assertTrue(found["more_body"])

    def test_the_limit_in_use_fits_the_largest_question_in_a_bad_connection(self):
        self.assertLess(MAX_BODY_BYTES / BODY_SECONDS, 1200)  # pouco mais de 1 KB por segundo


async def echo(request) -> JSONResponse:
    return JSONResponse({"recebido": len(await request.body())})


class ServerTests(unittest.TestCase):
    def setUp(self) -> None:
        app = Starlette(routes=[Route("/x", echo, methods=["POST"])])
        app.add_middleware(BodyLimitMiddleware, seconds=SECONDS)
        self.server = uvicorn.Server(uvicorn.Config(app, port=0, log_level="error", lifespan="off"))
        thread = threading.Thread(target=self.server.run, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 20)
        self.addCleanup(setattr, self.server, "should_exit", True)
        until = time.monotonic() + 20
        while not self.server.started and time.monotonic() < until:
            time.sleep(0.02)
        self.port = self.server.servers[0].sockets[0].getsockname()[1]

    def open(self, declared: int, body: bytes) -> socket.socket:
        client = socket.create_connection(("127.0.0.1", self.port), timeout=10)
        self.addCleanup(client.close)
        head = (
            f"POST /x HTTP/1.1\r\nHost: teste\r\nContent-Type: application/json\r\nContent-Length: {declared}\r\n\r\n"
        )
        client.sendall(head.encode() + body)
        return client

    @staticmethod
    def answer(client: socket.socket) -> bytes:
        """Tudo até a conexão fechar."""
        found = b""
        while part := client.recv(4096):
            found += part
        return found

    def test_slow_clients_are_let_go_and_do_not_delay_the_others(self):
        slow, began = [self.open(1000, b"{") for _ in range(20)], time.monotonic()
        body = json.dumps({"mensagem": "Oi"}).encode()
        quick = self.open(len(body), body)
        self.assertIn(b"200 OK", quick.recv(4096))
        self.assertLess(time.monotonic() - began, SECONDS)
        for client in slow:
            found = self.answer(client)
            self.assertIn(b"408", found.splitlines()[0])
            self.assertIn(b"O pedido demorou demais", found)
        self.assertGreaterEqual(time.monotonic() - began, SECONDS * 0.9)
        self.assertLess(time.monotonic() - began, 10)


if __name__ == "__main__":
    unittest.main()
