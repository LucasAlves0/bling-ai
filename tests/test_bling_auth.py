"""Testes locais do fluxo de autorização, só com dados fictícios e sem rede.

Executar na raiz do repositório:
    .\\.venv\\Scripts\\python.exe -m unittest discover -s tests -v
"""

import asyncio
import unittest
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlparse

import httpx
from app_support import BASE, CALLBACK_BASE, client, sign_in
from isolation import block_external_access
from mcp.client.auth import OAuthClientProvider, OAuthFlowError
from mcp.shared.auth import OAuthClientInformationFull, OAuthClientMetadata, OAuthMetadata
from mcp_types import Tool

from app import bling_mcp, mcp_auth
from app.mcp_auth import InMemoryTokenStorage, redirect_to_authorization, wait_for_authorization

block_external_access()

STATE = "state-ficticio"
AUTH_URL = f"https://auth.example.test/authorize?client_id=teste&state={STATE}"
CALLBACK = f"{CALLBACK_BASE}/auth/bling/callback"


class FlowTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        mcp_auth._attempt = None
        bling_mcp._status = bling_mcp.ConnectionStatus()
        bling_mcp._task = None
        bling_mcp._catalog = []
        bling_mcp._storage = InMemoryTokenStorage()
        bling_mcp._provider = None
        bling_mcp._http_transport = None
        self.browser = AsyncMock()
        patcher = patch("app.mcp_auth.open_browser", self.browser)
        patcher.start()
        self.addCleanup(patcher.stop)
        sign_in(self)
        self.http = client()

    async def asyncTearDown(self) -> None:
        await self.http.aclose()

    async def start_waiting(self, timeout: float = 5) -> asyncio.Task:
        """Faz o papel do SDK: redirect_handler e depois callback_handler."""
        await redirect_to_authorization(AUTH_URL)
        waiter = asyncio.create_task(wait_for_authorization(timeout))
        await asyncio.sleep(0)
        return waiter

    async def callback(self, **params: str) -> httpx.Response:
        return await self.http.get(CALLBACK, params=params)


class CallbackTests(FlowTestCase):
    async def test_divergent_state_keeps_attempt_and_matching_callback_completes(self):
        waiter = await self.start_waiting()

        response = await self.callback(code="codigo-ficticio", state="outro")
        self.assertEqual(response.status_code, 400)
        await asyncio.sleep(0)
        self.assertFalse(waiter.done())

        response = await self.callback(code="codigo-ficticio", state=STATE, iss="https://auth.example.test")
        self.assertEqual((response.status_code, response.headers["location"]), (303, f"{BASE}/"))
        result = await waiter
        self.assertEqual(
            (result.code, result.state, result.iss), ("codigo-ficticio", STATE, "https://auth.example.test")
        )
        self.assertIsNone(mcp_auth._attempt)

    async def test_invalid_states_keep_attempt_for_success_and_refusal(self):
        waiter = await self.start_waiting()
        invalid_states = [None, "outro", "státe-não-ascii", "\u00a0" + STATE, STATE + "\x00"]

        for state in invalid_states:
            params = {"state": state} if state is not None else {}
            with self.subTest(retorno="sucesso", state=state):
                response = await self.callback(code="codigo-ficticio", **params)
                self.assertEqual(response.status_code, 400)
            with self.subTest(retorno="recusa", state=state):
                response = await self.callback(error="access_denied", **params)
                self.assertEqual(response.status_code, 400)
        await asyncio.sleep(0)
        self.assertFalse(waiter.done())

        self.assertEqual((await self.callback(code="codigo-ficticio", state=STATE)).status_code, 303)
        self.assertEqual((await waiter).code, "codigo-ficticio")

    async def test_unknown_provider_error_is_not_echoed(self):
        waiter = await self.start_waiting()
        response = await self.callback(error="erro-inventado-xyz", state=STATE)
        self.assertEqual(response.status_code, 303)
        self.assertNotIn("erro-inventado-xyz", response.text + response.headers["location"])
        with self.assertRaises(mcp_auth.AuthorizationDenied) as caught:
            await waiter
        self.assertEqual(caught.exception.code, "other")
        self.assertNotIn("erro-inventado-xyz", str(caught.exception))

    async def test_response_does_not_echo_values(self):
        waiter = await self.start_waiting()
        response = await self.callback(code="codigo-ficticio", state=STATE)
        for text in (response.text, response.headers["location"]):
            self.assertNotIn("codigo-ficticio", text)
            self.assertNotIn(STATE, text)
        await waiter

    async def test_error_with_missing_or_divergent_state_keeps_attempt(self):
        waiter = await self.start_waiting()

        self.assertEqual((await self.callback(error="access_denied")).status_code, 400)
        self.assertEqual((await self.callback(error="access_denied", state="outro")).status_code, 400)
        await asyncio.sleep(0)
        self.assertFalse(waiter.done())

        self.assertEqual((await self.callback(error="access_denied", state=STATE)).status_code, 303)
        with self.assertRaisesRegex(OAuthFlowError, "access_denied"):
            await waiter

    async def test_missing_parameters_keep_attempt(self):
        waiter = await self.start_waiting()
        self.assertEqual((await self.callback(code="codigo-ficticio")).status_code, 400)
        self.assertEqual((await self.callback(state=STATE)).status_code, 400)
        await asyncio.sleep(0)
        self.assertFalse(waiter.done())
        waiter.cancel()

    async def test_callback_without_attempt_returns_409(self):
        self.assertEqual((await self.callback(code="codigo-ficticio", state=STATE)).status_code, 409)
        self.assertEqual((await self.callback(error="access_denied", state=STATE)).status_code, 409)

    async def test_timeout_releases_attempt_and_late_callback_is_rejected(self):
        waiter = await self.start_waiting(timeout=0.05)
        with self.assertRaisesRegex(OAuthFlowError, "Tempo esgotado"):
            await waiter
        self.assertIsNone(mcp_auth._attempt)
        self.assertEqual((await self.callback(code="codigo-ficticio", state=STATE)).status_code, 409)

    async def test_dev_route_was_removed(self):
        response = await self.http.post("/auth/bling/dev/aguardar", params={"state_esperado": STATE})
        self.assertEqual(response.status_code, 404)


class AttemptLifecycleTests(FlowTestCase):
    async def test_redirect_stores_state_and_opens_browser(self):
        await redirect_to_authorization(AUTH_URL)
        self.assertEqual(mcp_auth._attempt.state, STATE)
        self.browser.assert_awaited_once_with(AUTH_URL)

    async def test_url_without_state_is_rejected(self):
        with self.assertRaises(OAuthFlowError):
            await redirect_to_authorization("https://auth.example.test/authorize?client_id=teste")
        self.assertIsNone(mcp_auth._attempt)
        self.browser.assert_not_awaited()

    async def test_second_attempt_while_pending_is_rejected_and_first_kept(self):
        waiter = await self.start_waiting()
        first = mcp_auth._attempt
        with self.assertRaises(OAuthFlowError):
            await redirect_to_authorization(AUTH_URL.replace(STATE, "outro-state"))
        self.assertIs(mcp_auth._attempt, first)
        waiter.cancel()

    async def test_browser_failure_releases_attempt(self):
        self.browser.side_effect = OAuthFlowError("sem navegador")
        with self.assertRaises(OAuthFlowError):
            await redirect_to_authorization(AUTH_URL)
        self.assertIsNone(mcp_auth._attempt)

        self.browser.side_effect = None
        await redirect_to_authorization(AUTH_URL)
        self.assertIsNotNone(mcp_auth._attempt)

    async def test_cancellation_releases_attempt(self):
        waiter = await self.start_waiting()
        waiter.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await waiter
        self.assertIsNone(mcp_auth._attempt)

    async def test_old_wait_does_not_clear_new_attempt(self):
        waiter = await self.start_waiting()
        self.assertEqual((await self.callback(code="codigo-ficticio", state=STATE)).status_code, 303)

        # A nova tentativa começa antes de a espera antiga executar seu finally.
        await redirect_to_authorization(AUTH_URL.replace(STATE, "novo-state"))
        new_attempt = mcp_auth._attempt
        await waiter
        self.assertIs(mcp_auth._attempt, new_attempt)


class SdkIntegrationTests(FlowTestCase):
    """Usa a etapa de autorização do SDK instalado (método interno), sem rede."""

    def make_provider(self) -> OAuthClientProvider:
        provider = OAuthClientProvider(
            server_url="https://mcp.example.test/mcp",
            client_metadata=OAuthClientMetadata(redirect_uris=["http://127.0.0.1:8000/auth/bling/callback"]),
            storage=InMemoryTokenStorage(),
            redirect_handler=redirect_to_authorization,
            callback_handler=lambda: wait_for_authorization(5),
        )
        provider.context.client_info = OAuthClientInformationFull(
            client_id="cliente-ficticio", redirect_uris=["http://127.0.0.1:8000/auth/bling/callback"]
        )
        provider.context.oauth_metadata = OAuthMetadata(
            issuer="https://auth.example.test",
            authorization_endpoint="https://auth.example.test/authorize",
            token_endpoint="https://auth.example.test/token",
        )
        return provider

    async def sdk_state(self) -> str:
        for _ in range(50):
            if self.browser.await_args is not None:
                url = self.browser.await_args.args[0]
                return parse_qs(urlparse(url).query)["state"][0]
            await asyncio.sleep(0)
        self.fail("O SDK não chamou o redirect_handler.")

    async def test_sdk_receives_code_through_callback_route(self):
        grant = asyncio.create_task(self.make_provider()._perform_authorization_code_grant())
        state = await self.sdk_state()
        self.assertEqual(mcp_auth._attempt.state, state)

        self.assertEqual((await self.callback(code="codigo-ficticio", state="outro")).status_code, 400)
        self.assertEqual((await self.callback(code="codigo-ficticio", state=state)).status_code, 303)
        code, verifier = await grant
        self.assertEqual(code, "codigo-ficticio")
        self.assertTrue(verifier)

    async def test_sdk_still_validates_iss(self):
        grant = asyncio.create_task(self.make_provider()._perform_authorization_code_grant())
        state = await self.sdk_state()
        response = await self.callback(code="codigo-ficticio", state=state, iss="https://outro.example.test")
        self.assertEqual(response.status_code, 303)
        with self.assertRaisesRegex(OAuthFlowError, "iss mismatch"):
            await grant

    async def test_sdk_receives_provider_refusal(self):
        grant = asyncio.create_task(self.make_provider()._perform_authorization_code_grant())
        state = await self.sdk_state()
        self.assertEqual((await self.callback(error="access_denied", state=state)).status_code, 303)
        with self.assertRaisesRegex(OAuthFlowError, "access_denied"):
            await grant


class ConnectionRouteTests(FlowTestCase):
    async def wait_finished(self) -> dict:
        for _ in range(200):
            body = (await self.http.get("/auth/bling/status")).json()
            if body["status"] != "running":
                return body
            await asyncio.sleep(0.01)
        self.fail("A conexão não terminou.")

    async def test_second_connect_while_running_is_rejected(self):
        release = asyncio.Event()

        async def fake_list_tools(_) -> list[Tool]:
            await release.wait()
            return [Tool(name="ferramenta_a", input_schema={"type": "object"})]

        with patch("app.bling_mcp.list_tools", fake_list_tools):
            self.assertEqual((await self.http.post("/auth/bling/connect")).status_code, 202)
            self.assertEqual((await self.http.post("/auth/bling/connect")).status_code, 409)
            release.set()
            body = await self.wait_finished()
        self.assertEqual(body, {"status": "succeeded", "tools": ["ferramenta_a"], "error": None})


if __name__ == "__main__":
    unittest.main()
