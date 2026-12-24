"""Falhas do Bling na camada HTTP, reconexão e consultas simultâneas, com o servidor simulado."""

import asyncio
import json
import unittest
from unittest.mock import AsyncMock, patch

import httpx2
from mcp.client.auth import OAuthFlowError
from test_mcp_flow import ACCESS_TOKEN
from test_sales_orders import (
    CUSTOMER,
    DETAIL_PATH,
    PERIOD,
    PROVIDER_TEXT,
    STATUSES_PATH,
    SalesOrdersTestCase,
    detailed_order,
    module,
    order,
    text_result,
    transition,
)

from app import bling_mcp, mcp_auth


class BlingHttpFailureTests(SalesOrdersTestCase):
    def fail_when(self, content: bytes, failure: int | Exception):
        """Troca por uma falha as respostas às mensagens que contêm `content`."""
        healthy = type(self.fake).mcp

        def mcp(request: httpx2.Request) -> httpx2.Response:
            if request.method != "POST" or content not in request.content:
                return healthy(self.fake, request)
            if isinstance(failure, Exception):
                raise failure
            return httpx2.Response(failure, text=f"{PROVIDER_TEXT} {CUSTOMER}")

        return patch.object(self.fake, "mcp", mcp)

    async def test_http_and_network_errors_become_controlled_answers(self):
        await self.connect()
        cases = [(status, 502) for status in (400, 403, 404, 429, 500, 503)]
        cases += [(httpx2.ConnectError(PROVIDER_TEXT), 502), (httpx2.ReadTimeout(PROVIDER_TEXT), 504)]
        for step in (b"initialize", b"tools/call"):
            for failure, expected in cases:
                with self.subTest(step=step, failure=repr(failure)), self.fail_when(step, failure):
                    with self.assertLogs("uvicorn.error", level="ERROR") as app_log:
                        response = await self.query()
                    self.assertEqual(response.status_code, expected, response.text)
                    for text in (response.text, "\n".join(app_log.output), self.sdk_log.getvalue()):
                        for value in (PROVIDER_TEXT, CUSTOMER, ACCESS_TOKEN):
                            self.assertNotIn(value, text)
        # Nenhuma dessas falhas descarta a autorização: a próxima consulta funciona.
        self.assertEqual((await self.query()).status_code, 200)

    async def test_reconnecting_after_a_temporary_401_restores_the_queries(self):
        await self.connect()
        with self.fail_when(b"initialize", 401):
            self.assertEqual((await self.query()).status_code, 409)
        # O Bling volta a aceitar o acesso. "succeeded" precisa significar que as consultas funcionam.
        await self.connect()
        self.assertEqual((await self.query()).status_code, 200)

    async def test_failed_reconnection_does_not_enable_queries(self):
        await self.connect()
        with self.fail_when(b"initialize", 401):
            await self.query()
        self.browser.side_effect = OAuthFlowError("sem navegador")
        with self.assertLogs("uvicorn.error", level="ERROR"):
            await self.http.post("/auth/bling/connect")
            self.assertEqual((await self.finished_status())["status"], "failed")
        self.assertEqual((await self.query()).status_code, 409)

    async def test_refusal_during_a_reconnection_does_not_discard_it(self):
        await self.connect()
        old_query = bling_mcp._AuthorizationMode(interactive=False, provider=bling_mcp._get_provider())
        original = bling_mcp.list_tools

        async def refused_while_connecting(connecting):
            mode = bling_mcp._mode.set(old_query)
            try:
                with self.assertRaises(mcp_auth.AuthorizationRequired):
                    await bling_mcp._on_authorization_needed("https://externo.example?state=s")
            finally:
                bling_mcp._mode.reset(mode)
            self.assertEqual(bling_mcp.get_status().status, "running")
            return await original(connecting)

        with patch.object(bling_mcp, "list_tools", refused_while_connecting):
            await self.http.post("/auth/bling/connect")  # o acesso ainda vale: não há novo login
            self.assertEqual((await self.finished_status())["status"], "succeeded")
        self.assertEqual((await self.query()).status_code, 200)

    async def test_simultaneous_queries_keep_their_own_parameters(self):
        await self.connect()
        self.fake.call_delay = 0.01
        responses = await asyncio.gather(*(self.query(pagina=number) for number in range(1, 7)))
        self.assertEqual([(r.status_code, r.json()["pagina"]) for r in responses], [(200, n) for n in range(1, 7)])
        self.assertEqual(sorted(c["arguments"]["pagina"] for c in self.fake.calls), list(range(1, 7)))

    async def test_lost_authorization_is_no_longer_reported_as_connected(self):
        await self.connect()
        self.assertEqual((await self.http.get("/auth/bling/tools")).status_code, 200)
        with self.fail_when(b"initialize", 401):
            self.assertEqual((await self.query()).status_code, 409)
        body = (await self.http.get("/auth/bling/status")).json()
        self.assertEqual((body["status"], body["tools"]), ("idle", []))
        self.assertEqual((await self.http.get("/auth/bling/tools")).status_code, 409)

    async def test_failed_reconnection_does_not_keep_the_previous_catalog(self):
        await self.connect()
        with self.fail_when(b"tools/list", 500), self.assertLogs("uvicorn.error", level="ERROR"):
            await self.http.post("/auth/bling/connect")
            self.assertEqual((await self.http.get("/auth/bling/tools")).status_code, 409)
            self.assertEqual((await self.finished_status())["status"], "failed")
        self.assertEqual((await self.http.get("/auth/bling/tools")).status_code, 409)

    async def test_late_refusal_of_an_old_query_keeps_the_new_authorization(self):
        await self.connect()
        old_provider = bling_mcp._get_provider()
        with self.fail_when(b"initialize", 401):
            self.assertEqual((await self.query()).status_code, 409)
        await self.connect()
        # Uma consulta iniciada na conexão anterior só agora recebe a recusa do Bling.
        self.assertIsNot(bling_mcp._provider, old_provider)
        with (
            self.fail_when(b"initialize", 401),
            patch.object(bling_mcp, "_get_provider", return_value=old_provider),
        ):
            self.assertEqual((await self.query()).status_code, 409)
        self.assertEqual((await self.http.get("/auth/bling/status")).json()["status"], "succeeded")
        self.assertEqual((await self.query()).status_code, 200)


class UnexpectedDataTests(SalesOrdersTestCase):
    async def test_malformed_lists_are_not_presented_as_empty(self):
        await self.connect()
        for data in ("texto", {"id": 1}, [order(1), "texto"], 3):
            with self.subTest(data=json.dumps(data)), self.assertLogs("uvicorn.error", level="ERROR"):
                self.fake.result = text_result({"data": data})
                self.assertEqual((await self.query()).status_code, 502)

    async def test_detail_without_data_is_not_found(self):
        await self.connect()
        for data in (None, [], {}):
            with self.subTest(data=data):
                self.fake.result = text_result({"data": data})
                self.assertEqual((await self.http.get(DETAIL_PATH)).status_code, 404)

    async def test_detail_with_malformed_items_is_rejected(self):
        await self.connect()
        for items in ("texto", [1]):
            with self.subTest(items=items), self.assertLogs("uvicorn.error", level="ERROR"):
                self.fake.result = text_result({"data": {**detailed_order(1), "itens": items}})
                self.assertEqual((await self.http.get(DETAIL_PATH)).status_code, 502)

    async def test_missing_dates_are_kept_as_the_erp_sent_them(self):
        await self.connect()
        self.fake.result = text_result({"data": [{**order(1), "data": "0000-00-00"}, {"id": 2}]})
        orders = (await self.query()).json()["pedidos"]
        self.assertEqual((orders[0]["data"], orders[1]), ("0000-00-00", {"id": 2}))

    async def test_statuses_ignore_incomplete_entries_but_not_a_wholly_unknown_format(self):
        await self.connect()
        self.fake.results["listStatusModules"] = text_result({"data": [module(20, "Vendas", "")]})
        incomplete = {"situacaoOrigem": {"id": 1}, "situacaoDestino": None}
        self.fake.results["listStatusModuleTransitions"] = text_result(
            {"data": [incomplete, transition((5, "Atendido"), (5, "Outro nome"))]}
        )
        body = (await self.http.get(STATUSES_PATH)).json()
        self.assertEqual(body["situacoes"], [{"id": 5, "nome": "Atendido"}])

        self.fake.results["listStatusModuleTransitions"] = text_result({"data": [incomplete]})
        with self.assertLogs("uvicorn.error", level="ERROR"):
            self.assertEqual((await self.http.get(STATUSES_PATH)).status_code, 502)

    async def test_dates_must_be_calendar_dates(self):
        await self.connect()
        for value in ("0000-00-00", "2026-02-30", "2026-2-3", "1764547200", "02/12/2026", ""):
            with self.subTest(value=value):
                response = await self.http.get("/pedidos/vendas", params={**PERIOD, "data_inicial": value})
                self.assertEqual(response.status_code, 422)
        self.assertEqual(self.fake.calls, [])


class AuthorizationEdgeTests(unittest.IsolatedAsyncioTestCase):
    async def test_browser_that_does_not_open_is_reported(self):
        with patch("app.mcp_auth.webbrowser.open", return_value=False), self.assertRaises(mcp_auth.BrowserUnavailable):
            await mcp_auth.open_browser("https://externo.example")

    async def test_waiting_without_an_attempt_fails_at_once(self):
        with patch.object(mcp_auth, "_attempt", None), self.assertRaises(OAuthFlowError):
            await mcp_auth.wait_for_authorization()

    def test_each_authorization_failure_has_its_own_message(self):
        cases = {
            mcp_auth.AuthorizationInProgress(): ("authorization", "em andamento"),
            mcp_auth.AuthorizationRequired(): ("authorization", "Reconecte"),
            mcp_auth.BrowserUnavailable(): ("authorization", "navegador"),
            mcp_auth.InvalidAuthorizationUrl(): ("authorization", "state"),
            OAuthFlowError("Authorization response missing iss"): ("issuer", "iss"),
            OAuthFlowError("Protected resource x"): ("discovery", "descoberta"),
        }
        for exc, (stage, text) in cases.items():
            with self.subTest(exc=type(exc).__name__, stage=stage):
                failure = bling_mcp.describe_failure(exc)
                self.assertEqual(failure.stage, stage)
                self.assertIn(text, failure.message)

    async def test_browser_is_never_opened_by_a_query(self):
        browser = AsyncMock()
        mode = bling_mcp._mode.set(bling_mcp._AuthorizationMode(interactive=False))
        self.addCleanup(bling_mcp._mode.reset, mode)
        with (
            patch("app.mcp_auth.open_browser", browser),
            patch.object(bling_mcp, "_storage", mcp_auth.InMemoryTokenStorage()),
            patch.object(bling_mcp, "_provider", None),
            self.assertRaises(mcp_auth.AuthorizationRequired),
        ):
            await bling_mcp._on_authorization_needed("https://externo.example?state=s")
        browser.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
