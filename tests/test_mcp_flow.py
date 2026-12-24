"""Fluxo real do SDK MCP 2.3.0 contra um servidor Bling simulado, sem rede.

Percorre: POST /auth/bling/connect -> 401 -> descoberta -> registro dinâmico ->
redirect_handler (navegador simulado) -> GET /auth/bling/callback -> troca de token
com PKCE -> sessão MCP -> list_tools() em duas páginas -> GET /auth/bling/status.
"""

import asyncio
import io
import json
import logging
import unittest
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlparse

import httpx2
from app_support import CALLBACK_BASE
from bling_support import ACCESS_TOKEN, CODE, ISSUER, LONG_SECRET, SHORT_SECRET, FakeBling, McpFlowTestCase

from app import bling_mcp, mcp_auth
from app.database.errors import DatabaseUnavailable
from app.log_safety import install_sdk_log_redaction
from app.mcp_auth import ConnectionNotAllowed


class EndToEndTests(McpFlowTestCase):
    async def test_connect_authorizes_and_lists_tools_in_two_pages(self):
        fake = self.use(FakeBling())
        with self.assertLogs("uvicorn.error", level="INFO") as app_log:
            query = await self.start_and_authorize(fake, iss=ISSUER)
            body = await self.finished_status()

        self.assertEqual(self.callback_status, 303)
        self.assertEqual(
            body,
            {
                "status": "succeeded",
                "tools": ["pedidos_listar", "pedidos_obter", "situacoes_listar"],
                "error": None,
            },
        )
        # Autorização com PKCE e escopo escolhido pelo SDK a partir da descoberta.
        self.assertEqual(query["code_challenge_method"], ["S256"])
        self.assertEqual(query["redirect_uri"], ["http://127.0.0.1:8000/auth/bling/callback"])
        self.assertEqual(query["scope"], ["bling:read bling:write"])
        self.assertEqual(fake.token_requests[0]["grant_type"], "authorization_code")
        # Sessão inicializada, listagem em duas páginas e nenhuma ferramenta executada.
        self.assertIn("initialize", fake.mcp_methods)
        self.assertEqual(fake.mcp_methods.count("tools/list"), 2)
        self.assertNotIn("tools/call", fake.mcp_methods)
        # Tokens ficam só no armazenamento em memória.
        self.assertEqual(bling_mcp._storage.tokens.access_token, ACCESS_TOKEN)
        for text in ("\n".join(app_log.output), self.sdk_log.getvalue(), json.dumps(body)):
            for value in (ACCESS_TOKEN, CODE, query["state"][0]):
                self.assertNotIn(value, text)

    async def test_tool_contracts_are_available_after_connecting(self):
        self.assertEqual((await self.http.get("/auth/bling/tools")).status_code, 409)

        fake = self.use(FakeBling())
        await self.start_and_authorize(fake)
        await self.finished_status()
        requests_before = len(fake.mcp_methods)

        tools = (await self.http.get("/auth/bling/tools")).json()
        self.assertEqual([t["name"] for t in tools], ["pedidos_listar", "pedidos_obter", "situacoes_listar"])
        self.assertEqual(tools[0]["input_schema"], {"type": "object"})
        found = (await self.http.get("/auth/bling/tools", params={"search": "SITUACOES"})).json()
        self.assertEqual([t["name"] for t in found], ["situacoes_listar"])
        self.assertEqual(len(fake.mcp_methods), requests_before)  # nada foi pedido ao servidor

    async def test_second_connect_reuses_tokens_without_browser(self):
        fake = self.use(FakeBling())
        await self.start_and_authorize(fake)
        self.assertEqual((await self.finished_status())["status"], "succeeded")
        self.browser.reset_mock()

        self.assertEqual((await self.http.post("/auth/bling/connect")).status_code, 202)
        body = await self.finished_status()
        self.assertEqual(body["status"], "succeeded")
        self.browser.assert_not_awaited()


class FailureReportingTests(McpFlowTestCase):
    """Falhas com valores fictícios curtos e longos: status e logs sem os valores."""

    def assert_hidden(self, *texts: str, extra: tuple[str, ...] = ()) -> None:
        for text in texts:
            for value in (SHORT_SECRET, LONG_SECRET, CODE, ACCESS_TOKEN, *extra):
                self.assertNotIn(value, text)
            self.assertNotIn("?", text.replace("detalhes omitidos", ""))

    async def run_failing(self, fake: FakeBling, **callback_extra: str) -> tuple[dict, str, dict]:
        self.use(fake)
        with self.assertLogs("uvicorn.error", level="INFO") as app_log:
            query = await self.start_and_authorize(fake, **callback_extra)
            body = await self.finished_status()
        app_text = "\n".join(app_log.output)
        self.assert_hidden(json.dumps(body), app_text, self.sdk_log.getvalue(), extra=(query["state"][0],))
        return body, app_text, query

    async def test_token_exchange_failure_keeps_status_code_only(self):
        fake = FakeBling(
            token_status=400,
            token_body={
                "error": "invalid_grant",
                "error_description": f"{SHORT_SECRET} {LONG_SECRET}",
            },
        )
        body, app_text, _ = await self.run_failing(fake)
        self.assertEqual(body["status"], "failed")
        self.assertEqual(
            body["error"],
            {
                "stage": "token_exchange",
                "message": "O Bling não liberou o acesso. Tente conectar de novo.",
            },
        )
        self.assertIn("Falha na troca do código por token (HTTP 400).", app_text)
        # O SDK registrou a exceção; o handler seguro manteve só o tipo.
        self.assertIn("(exceção: OAuthTokenError)", self.sdk_log.getvalue())

    async def test_issuer_mismatch_is_reported_by_stage(self):
        body, _, _ = await self.run_failing(FakeBling(), iss=f"https://{SHORT_SECRET}.example.test")
        self.assertEqual(body["error"]["stage"], "issuer")
        self.assertIn("(exceção: OAuthFlowError)", self.sdk_log.getvalue())

    async def test_refusal_is_reported_with_known_code(self):
        fake = self.use(FakeBling())
        self.assertEqual((await self.http.post("/auth/bling/connect")).status_code, 202)
        state = parse_qs(urlparse(await self.authorization_url()).query)["state"][0]
        response = await self.http.get(
            f"{CALLBACK_BASE}/auth/bling/callback",
            params={
                "error": "access_denied",
                "error_description": LONG_SECRET,
                "state": state,
            },
        )
        self.assertEqual(response.status_code, 303)
        body = await self.finished_status()
        self.assertEqual(
            body["error"],
            {
                "stage": "authorization",
                "message": "A autorização no Bling não foi concluída. Tente conectar de novo.",
            },
        )
        self.assert_hidden(response.text, json.dumps(body), self.sdk_log.getvalue(), extra=(state,))
        self.assertEqual(fake.token_requests, [])

    async def test_timeout_is_reported(self):
        self.use(FakeBling())
        with (
            patch("app.mcp_auth.AUTH_TIMEOUT_SECONDS", 0.05),
            patch.object(mcp_auth.wait_for_authorization, "__defaults__", (0.05,)),
        ):
            self.assertEqual((await self.http.post("/auth/bling/connect")).status_code, 202)
            body = await self.finished_status()
        self.assertEqual(
            body["error"],
            {
                "stage": "authorization",
                "message": "Tempo esgotado aguardando a autorização no navegador.",
            },
        )


class DescribeFailureTests(unittest.TestCase):
    def test_messages_are_fixed_for_short_and_long_values(self):
        from mcp.client.auth import OAuthFlowError, OAuthRegistrationError, OAuthTokenError
        from mcp.shared.exceptions import MCPError

        cases = [
            (OAuthTokenError(f"Token exchange failed (401): {SHORT_SECRET}"), "token_exchange"),
            (OAuthTokenError(f"Invalid token response: {LONG_SECRET}"), "token_exchange"),
            (OAuthRegistrationError(f"Registration failed: 400 {SHORT_SECRET}"), "client_registration"),
            (OAuthFlowError(f"State parameter mismatch: {SHORT_SECRET} != {LONG_SECRET}"), "authorization"),
            (OAuthFlowError(f"Authorization response iss mismatch: {SHORT_SECRET} != x"), "issuer"),
            (OAuthFlowError(f"Authorization server metadata issuer mismatch: {LONG_SECRET} != x"), "issuer"),
            (OAuthFlowError(f"qualquer coisa ?code={SHORT_SECRET}"), "authorization"),
            (MCPError(-32603, f"falha {SHORT_SECRET}"), "mcp_session"),
            (httpx2.ConnectError(f"https://x.test/?a={SHORT_SECRET}"), "network"),
            (ValueError(SHORT_SECRET), "unexpected"),
            (ExceptionGroup("g", [RuntimeError(LONG_SECRET), OAuthTokenError(SHORT_SECRET)]), "token_exchange"),
        ]
        for exc, stage in cases:
            with self.subTest(exc=type(exc).__name__, stage=stage):
                failure = bling_mcp.describe_failure(exc)
                self.assertEqual(failure.stage, stage)
                self.assertNotIn(SHORT_SECRET, failure.message)
                self.assertNotIn(LONG_SECRET, failure.message)


class SdkLogRedactionTests(unittest.TestCase):
    def test_sdk_records_keep_only_level_logger_and_exception_type(self):
        stream = io.StringIO()
        install_sdk_log_redaction(stream)
        self.addCleanup(install_sdk_log_redaction)
        oauth_logger = logging.getLogger("mcp.client.auth.oauth2")
        try:
            raise ValueError(f"corpo {SHORT_SECRET} {LONG_SECRET}")
        except ValueError:
            oauth_logger.exception("OAuth flow error %s", SHORT_SECRET)
        logging.getLogger("mcp.client.streamable_http").warning(f"Session termination failed: {SHORT_SECRET}")
        logging.getLogger("client").warning("sessão %s", SHORT_SECRET)
        logging.getLogger("httpx2").warning("GET https://x.test/?code=%s", SHORT_SECRET)

        text = stream.getvalue()
        self.assertEqual(len(text.strip().splitlines()), 4)
        self.assertIn("[mcp.client.auth.oauth2]", text)
        self.assertIn("(exceção: ValueError)", text)
        for value in (SHORT_SECRET, LONG_SECRET, "?code"):
            self.assertNotIn(value, text)


class ConnectionOwnerTests(McpFlowTestCase):
    """A conexão vale só enquanto a sessão que a começou valer. O retorno do Bling não diz quem é."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.fake = self.use(FakeBling())
        self.still_allowed = AsyncMock(return_value=True)
        changed = patch("app.routers.bling_auth.still_allowed", self.still_allowed)
        changed.start()
        self.addCleanup(changed.stop)

    async def failed(self, answers: object, message: str) -> None:
        self.still_allowed.side_effect = answers
        with self.assertLogs("uvicorn.error", "ERROR"):
            await self.start_and_authorize(self.fake, iss=ISSUER)
            body = await self.finished_status()
        self.assertEqual((body["status"], body["error"]["message"]), ("failed", message))
        self.assertEqual(self.callback_status, 303)  # a volta não conta nada a quem a trouxe
        self.assertIsNone(await bling_mcp._storage.get_tokens())
        orders = "/pedidos/vendas?data_inicial=2026-12-01&data_final=2026-12-02"
        self.assertEqual((await self.http.get(orders)).status_code, 409)

    async def test_code_is_not_exchanged_for_who_already_left(self):
        await self.failed([False], "Quem começou a conexão saiu ou não tem mais esse acesso. Conecte de novo.")
        self.assertEqual(self.fake.token_requests, [])

    async def test_access_obtained_meanwhile_is_thrown_away(self):
        await self.failed([True, False], "Quem começou a conexão saiu ou não tem mais esse acesso. Conecte de novo.")
        self.assertEqual(len(self.fake.token_requests), 1)
        self.assertIsNone(bling_mcp._provider)  # o provedor do SDK guarda uma cópia dos tokens

    async def test_without_the_database_nobody_is_trusted(self):
        for answers in ([DatabaseUnavailable()], [True, DatabaseUnavailable()]):
            await self.failed(answers, "Não foi possível confirmar quem começou a conexão. Tente de novo.")
            self.browser.reset_mock()

    async def test_question_is_about_the_session_that_started_it(self):
        await self.start_and_authorize(self.fake, iss=ISSUER)
        self.assertEqual((await self.finished_status())["status"], "succeeded")
        self.assertEqual(self.still_allowed.await_count, 2)
        for call in self.still_allowed.await_args_list:
            self.assertEqual(call.args[2], self.reading.return_value)

    async def test_abandoned_attempt_gives_way_and_its_answer_is_useless(self):
        await self.http.post("/auth/bling/connect")
        first = parse_qs(urlparse(await self.authorization_url()).query)["state"][0]
        self.assertEqual((await self.http.post("/auth/bling/connect")).status_code, 409)  # ainda é de alguém
        self.still_allowed.side_effect = [DatabaseUnavailable()]
        self.assertEqual((await self.http.post("/auth/bling/connect")).status_code, 409)  # na dúvida, espera
        self.assertEqual(bling_mcp._task.cancelling(), 0)  # e a tentativa continua de pé

        self.browser.reset_mock()
        self.still_allowed.side_effect = [False, True, True]
        self.assertEqual((await self.http.post("/auth/bling/connect")).status_code, 202)
        second = parse_qs(urlparse(await self.authorization_url()).query)
        callback = f"{CALLBACK_BASE}/auth/bling/callback"
        late = await self.http.get(callback, params={"code": CODE, "state": first})
        self.assertEqual(late.status_code, 400)
        self.fake.code_challenge = second["code_challenge"][0]
        answer = {"code": CODE, "state": second["state"][0], "iss": ISSUER}
        self.assertEqual((await self.http.get(callback, params=answer)).status_code, 303)
        self.assertEqual((await self.finished_status())["status"], "succeeded")
        self.assertEqual((await self.http.get(callback, params=answer)).status_code, 409)  # o mesmo retorno, de novo
        self.assertEqual(len(self.fake.token_requests), 1)

    async def test_two_people_at_once_start_one_connection(self):
        async def slowly(*_):
            await asyncio.sleep(0.01)
            return False

        await self.http.post("/auth/bling/connect")
        await self.authorization_url()
        self.still_allowed.side_effect = slowly
        answers = await asyncio.gather(*(self.http.post("/auth/bling/connect") for _ in range(3)))
        self.assertEqual(sorted(answer.status_code for answer in answers), [202, 409, 409])
        self.assertEqual(bling_mcp.get_status().status, "running")  # é a situação da nova, e não a da trocada

    async def test_late_doubt_about_the_old_attempt_does_not_stop_the_new_one(self):
        """Duas pessoas ao mesmo tempo: a resposta mais lenta ainda fala da tentativa que já foi trocada."""
        delays = iter((0.01, 0.1))

        async def at_different_times(*_):
            await asyncio.sleep(next(delays))
            return False

        await self.http.post("/auth/bling/connect")
        await self.authorization_url()
        self.still_allowed.side_effect = at_different_times
        answers = await asyncio.gather(*(self.http.post("/auth/bling/connect") for _ in range(2)))
        self.assertEqual([answer.status_code for answer in answers], [202, 409])
        self.assertEqual((bling_mcp._task.cancelling(), bling_mcp.get_status().status), (0, "running"))

    async def test_status_does_not_hold_the_page_for_who_already_left(self):
        """A página só oferece o botão de conectar se a situação disser que a tentativa acabou."""
        await self.http.post("/auth/bling/connect")
        await self.authorization_url()
        self.assertEqual((await self.http.get("/auth/bling/status")).json()["status"], "running")
        self.still_allowed.side_effect = [DatabaseUnavailable()]
        self.assertEqual((await self.http.get("/auth/bling/status")).json()["status"], "running")  # na dúvida, espera
        self.still_allowed.side_effect = [False]
        body = (await self.http.get("/auth/bling/status")).json()
        self.assertEqual(body["status"], "failed")
        self.assertIn("Quem começou a conexão saiu", body["error"]["message"])
        self.assertTrue(bling_mcp._task.cancelled())
        self.still_allowed.side_effect = None
        self.assertEqual((await self.http.post("/auth/bling/connect")).status_code, 202)

    async def test_company_keeps_the_access_it_already_had(self):
        """Quem sai no meio de uma nova leitura não desfaz a autorização anterior, que é da empresa."""
        await self.start_and_authorize(self.fake, iss=ISSUER)
        await self.finished_status()
        self.still_allowed.side_effect = [False]
        with self.assertLogs("uvicorn.error", "ERROR"):
            await self.http.post("/auth/bling/connect")
            self.assertEqual((await self.finished_status())["status"], "failed")
        self.assertIsNotNone(await bling_mcp._storage.get_tokens())

    async def test_connection_without_an_owner_is_impossible(self):
        with self.assertRaises(ConnectionNotAllowed):
            await bling_mcp._AuthorizationMode(interactive=True).confirm()


if __name__ == "__main__":
    unittest.main()
