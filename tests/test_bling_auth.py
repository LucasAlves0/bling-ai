"""A ida ao Bling e a volta, só com dados fictícios e sem rede.

Executar na raiz do repositório:
    .\\.venv\\Scripts\\python.exe -m unittest discover -s tests -v
"""

import asyncio
import unittest
import uuid
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlparse

import httpx
from app_support import BASE, CALLBACK_BASE, app, client
from isolation import block_external_access
from mcp.client.auth import OAuthClientProvider, OAuthFlowError
from mcp.shared.auth import OAuthClientInformationFull, OAuthClientMetadata, OAuthMetadata

from app import mcp_auth
from app.bling_mcp import BlingConnections
from app.config import BlingSettings
from app.mcp_auth import Attempt, StagedTokens, Starter, from_bling

block_external_access()

STATE = "state-ficticio"
AUTH_URL = f"https://auth.bling.com.br/authorize?client_id=teste&state={STATE}"
CALLBACK = f"{CALLBACK_BASE}/auth/bling/callback"
OWNER = Starter(uuid.uuid4(), AsyncMock(return_value=True))


class FlowTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        connections = BlingConnections(BlingSettings(_env_file=None))
        self.pending = connections._pending
        changed = patch.object(app.state, "bling", connections)
        changed.start()
        self.addCleanup(changed.stop)
        self.http = client()
        self.addAsyncCleanup(self.http.aclose)

    async def start_waiting(self, url: str = AUTH_URL) -> asyncio.Task:
        """Faz o papel do SDK: redirect_handler e depois callback_handler."""
        attempt = Attempt(OWNER, self.pending)
        await attempt.show(url)
        waiter = asyncio.create_task(attempt.wait())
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

        response = await self.callback(code="codigo-ficticio", state=STATE, iss="https://auth.bling.com.br")
        self.assertEqual((response.status_code, response.headers["location"]), (303, f"{BASE}/"))
        result = await waiter
        self.assertEqual(
            (result.code, result.state, result.iss), ("codigo-ficticio", STATE, "https://auth.bling.com.br")
        )
        self.assertEqual(self.pending._attempts, [])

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
        with patch.object(mcp_auth, "AUTH_TIMEOUT_SECONDS", 0.05):
            waiter = await self.start_waiting()
            with self.assertRaisesRegex(OAuthFlowError, "Tempo esgotado"):
                await waiter
        self.assertEqual(self.pending._attempts, [])
        self.assertEqual((await self.callback(code="codigo-ficticio", state=STATE)).status_code, 409)

    async def test_dev_route_was_removed(self):
        response = await self.http.post("/auth/bling/dev/aguardar", params={"state_esperado": STATE})
        self.assertEqual(response.status_code, 404)


class AttemptLifecycleTests(FlowTestCase):
    async def test_only_an_address_of_bling_is_shown(self):
        """O endereço vem do que o servidor anunciou: outro levaria a pessoa a uma página que imita o Bling."""
        for url in (
            "https://auth.bling.com.br/authorize?client_id=teste",
            f"{AUTH_URL}&state=outro",
            f"http://auth.bling.com.br/authorize?state={STATE}",
            f"https://bling.com.br.externo.example/authorize?state={STATE}",
            f"https://naobling.com.br/authorize?state={STATE}",
            f"https://bling.com.br@externo.example/authorize?state={STATE}",
            f"javascript:alert(1)?state={STATE}",
        ):
            attempt = Attempt(OWNER, self.pending)
            with self.subTest(url=url), self.assertRaises(mcp_auth.InvalidAuthorizationUrl):
                await attempt.show(url)
            self.assertEqual((attempt.url, self.pending._attempts), (None, []))
        self.assertTrue(from_bling("https://bling.com.br/x"))

    async def test_address_disappears_with_the_answer(self):
        attempt = Attempt(OWNER, self.pending)
        await attempt.show(AUTH_URL)
        self.assertEqual(attempt.url, AUTH_URL)
        waiter = asyncio.create_task(attempt.wait())
        await asyncio.sleep(0)
        await self.callback(code="codigo-ficticio", state=STATE)
        self.assertIsNone(attempt.url)
        await waiter

    async def test_same_answer_serves_once_even_before_it_is_read(self):
        waiter = await self.start_waiting()
        answers = [(await self.callback(code="codigo-ficticio", state=STATE)).status_code for _ in range(2)]
        self.assertEqual(answers, [303, 409])
        await waiter

    async def test_answers_of_two_companies_do_not_cross(self):
        first = await self.start_waiting()
        second = await self.start_waiting(AUTH_URL.replace(STATE, "outro-state"))
        self.assertEqual((await self.callback(code="codigo-2", state="outro-state")).status_code, 303)
        self.assertEqual((await second).code, "codigo-2")
        self.assertFalse(first.done())
        self.assertEqual((await self.callback(error="access_denied", state=STATE)).status_code, 303)
        with self.assertRaises(mcp_auth.AuthorizationDenied):
            await first

    async def test_cancellation_releases_attempt(self):
        waiter = await self.start_waiting()
        waiter.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await waiter
        self.assertEqual(self.pending._attempts, [])

    async def test_waiting_without_an_address_fails_at_once(self):
        with self.assertRaises(OAuthFlowError):
            await Attempt(OWNER, self.pending).wait()


class SdkIntegrationTests(FlowTestCase):
    """Usa a etapa de autorização do SDK instalado (método interno), sem rede."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.attempt = Attempt(OWNER, self.pending)

    def make_provider(self) -> OAuthClientProvider:
        provider = OAuthClientProvider(
            server_url="https://mcp.example.test/mcp",
            client_metadata=OAuthClientMetadata(redirect_uris=["http://127.0.0.1:8000/auth/bling/callback"]),
            storage=StagedTokens(),
            redirect_handler=self.attempt.show,
            callback_handler=self.attempt.wait,
        )
        provider.context.client_info = OAuthClientInformationFull(
            client_id="cliente-ficticio", redirect_uris=["http://127.0.0.1:8000/auth/bling/callback"]
        )
        provider.context.oauth_metadata = OAuthMetadata(
            issuer="https://auth.bling.com.br",
            authorization_endpoint="https://auth.bling.com.br/authorize",
            token_endpoint="https://auth.bling.com.br/token",
        )
        return provider

    async def sdk_state(self) -> str:
        for _ in range(50):
            if self.attempt.url is not None:
                return parse_qs(urlparse(self.attempt.url).query)["state"][0]
            await asyncio.sleep(0)
        self.fail("O SDK não chamou o redirect_handler.")

    async def test_sdk_receives_code_through_callback_route(self):
        grant = asyncio.create_task(self.make_provider()._perform_authorization_code_grant())
        state = await self.sdk_state()
        self.assertEqual(self.attempt.state, state)

        self.assertEqual((await self.callback(code="codigo-ficticio", state="outro")).status_code, 400)
        self.assertEqual((await self.callback(code="codigo-ficticio", state=state)).status_code, 303)
        code, verifier = await grant
        self.assertEqual(code, "codigo-ficticio")
        self.assertTrue(verifier)

    async def test_sdk_still_validates_iss(self):
        grant = asyncio.create_task(self.make_provider()._perform_authorization_code_grant())
        state = await self.sdk_state()
        response = await self.callback(code="codigo-ficticio", state=state, iss="https://outro.bling.com.br")
        self.assertEqual(response.status_code, 303)
        with self.assertRaisesRegex(OAuthFlowError, "iss mismatch"):
            await grant

    async def test_sdk_receives_provider_refusal(self):
        grant = asyncio.create_task(self.make_provider()._perform_authorization_code_grant())
        state = await self.sdk_state()
        self.assertEqual((await self.callback(error="access_denied", state=state)).status_code, 303)
        with self.assertRaisesRegex(OAuthFlowError, "access_denied"):
            await grant


if __name__ == "__main__":
    unittest.main()
