"""Cliente REST: autorização, renovação, limites e a garantia de que só há leitura."""

import asyncio
import json
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import httpx

from experiments.pos_monitoring import bling_api
from experiments.pos_monitoring.bling_api import BlingReader, NotAuthorized, OrderNotFound, RateLimiter, ReadFailed
from experiments.pos_monitoring.simulator import PERSONAL_DATA
from experiments.pos_monitoring.tests.support import SECRET, settings

ORDER = {"data": {"id": 1, "situacao": {"id": 6}, "itens": [], "total": 0}}


class ReaderTests(unittest.IsolatedAsyncioTestCase):
    def reader(self, *answers: object, mode: str = "real") -> BlingReader:
        """Cada resposta é um código, um par (código, corpo) ou uma exceção do transporte."""
        queue, self.seen = list(answers), []

        def handle(request: httpx.Request) -> httpx.Response:
            self.seen.append(request)
            answer = queue.pop(0)
            if isinstance(answer, Exception):
                raise answer
            status, body = answer if isinstance(answer, tuple) else (answer, {"error": {"x": PERSONAL_DATA}})
            return httpx.Response(status, content=body if isinstance(body, bytes) else json.dumps(body).encode())

        patcher = patch.object(bling_api, "_RETRY_DELAYS", (0, 0))
        patcher.start()
        self.addCleanup(patcher.stop)
        reader = BlingReader(settings(mode=mode, bling_client_id="cliente"), httpx.MockTransport(handle))
        reader._limiter = RateLimiter(100_000)
        self.addAsyncCleanup(reader.aclose)
        if mode == "real":
            reader._access_token, reader._refresh_token = "acesso-1", "renovacao-1"
        return reader

    async def reason(self, reader: BlingReader) -> str:
        with self.assertRaises(ReadFailed) as caught:
            await reader.order(1)
        self.assertNotIn(PERSONAL_DATA, repr(caught.exception))
        self.assertIsNone(caught.exception.__cause__)
        return caught.exception.reason

    async def test_reads_only_from_a_closed_list(self):
        reader = self.reader((200, ORDER))
        await reader.order(1)
        self.assertEqual([r.method for r in self.seen], ["GET"])
        self.assertEqual(self.seen[0].headers["authorization"], "Bearer acesso-1")
        for path in (
            "/Api/v3/pedidos/vendas",
            "/Api/v3/pedidos/vendas/1/situacoes/2",
            "/Api/v3/contatos/1",
            "/Api/v3/pedidos/vendas/1?x=1",
            "https://externo.example/Api/v3/pedidos/vendas/1",
        ):
            with self.subTest(path=path), self.assertRaises(ValueError):
                await reader._get(path)
        self.assertEqual(len(self.seen), 1)

    async def test_temporary_failures_have_two_new_attempts(self):
        for failure in (503, 429, httpx.ConnectTimeout("x")):
            with self.subTest(failure=str(failure)):
                await self.reader(failure, failure, (200, ORDER)).order(1)
                self.assertEqual(len(self.seen), 3)
        self.assertEqual(await self.reason(self.reader(500, 500, 500)), "bling_indisponivel")
        self.assertEqual(await self.reason(self.reader(429, 429, 429)), "limite")

    async def test_failures_that_do_not_pass_are_not_repeated(self):
        self.assertEqual(await self.reason(self.reader((429, {"error": {"period": "day"}}))), "limite_diario")
        self.assertEqual(await self.reason(self.reader(403)), "bling_indisponivel")
        self.assertEqual(await self.reason(self.reader(404)), "pedido_inexistente")
        with self.assertRaises(OrderNotFound):
            await self.reader(404).order(1)
        for body in (b"", b"<html>", b"[]", b'{"data":[]}', b'{"data":{"id":2}}', b"\xff", b"[" * 100_000):
            with self.subTest(body=body[:20]):
                self.assertEqual(await self.reason(self.reader((200, body))), "resposta_inesperada")
                self.assertEqual(len(self.seen), 1)

    async def test_expired_access_is_renewed_once_for_simultaneous_reads(self):
        def answer(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/oauth/token"):
                tokens.append(parse_qs(request.content.decode()))
                return httpx.Response(200, json={"access_token": "acesso-2", "refresh_token": "renovacao-2"})
            valid = request.headers["authorization"] == "Bearer acesso-2"
            return httpx.Response(200 if valid else 401, json=ORDER)

        tokens: list[dict] = []
        reader = self.reader()
        await reader._http.aclose()
        reader._http = httpx.AsyncClient(base_url=bling_api.API_URL, transport=httpx.MockTransport(answer))
        await asyncio.gather(*(reader.order(1) for _ in range(5)))
        self.assertEqual(tokens, [{"grant_type": ["refresh_token"], "refresh_token": ["renovacao-1"]}])

    async def test_revoked_access_asks_for_a_new_authorization(self):
        reader = self.reader(401, 400)
        self.assertEqual(await self.reason(reader), "sem_autorizacao")
        self.assertFalse(reader.authorized)
        with self.assertRaises(NotAuthorized):
            await reader.order(1)
        self.assertEqual(len(self.seen), 2)
        # Recusado mesmo depois de renovar.
        renewed = (200, {"access_token": "a", "refresh_token": "b"})
        self.assertEqual(await self.reason(self.reader(401, renewed, 401)), "sem_autorizacao")

    async def test_authorization_only_accepts_its_own_state(self):
        reader = self.reader((200, {"access_token": "novo", "refresh_token": "novo"}))
        reader.forget_authorization()
        self.assertFalse(await reader.finish_authorization("codigo", "x"))
        url = urlsplit(reader.authorization_url())
        query = parse_qs(url.query)
        self.assertEqual((url.hostname, query["client_id"]), ("www.bling.com.br", ["cliente"]))
        self.assertNotIn(SECRET, url.query)
        self.assertFalse(await reader.finish_authorization("codigo", "é"))
        state = parse_qs(urlsplit(reader.authorization_url()).query)["state"][0]
        self.assertTrue(await reader.finish_authorization("codigo", state))
        self.assertTrue(reader.authorized)
        self.assertFalse(await reader.finish_authorization("codigo", state))  # uso único
        self.assertTrue(self.seen[0].headers["authorization"].startswith("Basic "))
        self.assertNotIn(SECRET, self.seen[0].content.decode())

    async def test_authorization_failures(self):
        for answer in (400, (200, b"x"), (200, {"access_token": 1}), httpx.ConnectError("x")):
            reader = self.reader(answer)
            state = parse_qs(urlsplit(reader.authorization_url()).query)["state"][0]
            with self.subTest(answer=str(answer)), self.assertRaises(ReadFailed) as caught:
                await reader.finish_authorization("codigo", state)
            self.assertEqual(caught.exception.reason, "falha_na_autorizacao")

    async def test_old_authorization_is_refused(self):
        reader = self.reader()
        state = parse_qs(urlsplit(reader.authorization_url()).query)["state"][0]
        reader._state = (state, time.monotonic() - 1)
        self.assertFalse(await reader.finish_authorization("codigo", state))

    async def test_company_and_statuses(self):
        company = (200, {"data": {"id": "empresa", "cnpj": PERSONAL_DATA}})
        self.assertEqual(await self.reader(company).company_id(), "empresa")
        with self.assertRaises(ReadFailed):
            await self.reader((200, {"data": {}})).company_id()
        rows = [{"id": 6, "nome": "Em aberto"}, {"id": None, "nome": "x"}, {"id": 7}, "x"]
        modules = (200, {"data": [{"id": 9, "nome": "Vendas"}]})
        self.assertEqual(await self.reader(modules, (200, {"data": rows})).statuses(), {6: "Em aberto"})
        with self.assertRaises(ReadFailed) as caught:
            await self.reader((200, {"data": []})).statuses()
        self.assertEqual(caught.exception.reason, "modulo_de_vendas_nao_identificado")

    async def test_requests_are_spaced(self):
        limiter, started = RateLimiter(50), time.monotonic()
        await asyncio.gather(*(limiter.wait() for _ in range(6)))
        self.assertGreaterEqual(time.monotonic() - started, 0.08)  # 5 × 20 ms, menos o passo do relógio


if __name__ == "__main__":
    unittest.main()
