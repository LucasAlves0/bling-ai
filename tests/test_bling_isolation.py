"""Duas empresas fictícias, cada uma com a sua conexão, e as permissões que a aplicação aceita do Bling."""

import asyncio
import unittest
import uuid
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlparse

import httpx2
from app_support import BASE, CALLBACK_BASE, COMPANY, OWNER, PERSON, SETTINGS, access_of, session
from bling_support import (
    ACCESS_TOKEN,
    CODE,
    DETAIL_PATH,
    ISSUER,
    PERIOD,
    PROVIDER_TEXT,
    STATUSES_PATH,
    FakeBling,
    McpFlowTestCase,
    SalesBling,
    SalesOrdersTestCase,
    detailed_order,
    module,
    order,
    text_result,
    transition,
)
from connection_store import MemoryConnections
from cryptography.fernet import Fernet
from pydantic import SecretStr

from app.access.context import Identity
from app.access.permissions import Role
from app.access.sessions import Step
from app.bling_mcp import BlingConnection, BlingConnections
from app.config import BlingConfigurationError, BlingSettings, load_bling_settings
from app.integrations.contracts import Authorization, RemoteRevocation
from app.mcp_auth import ConnectionChanged

OTHER = uuid.uuid4()
WHO = {company: Identity(PERSON, company) for company in (COMPANY, OTHER)}
PATHS = ("/pedidos/vendas", "/pedidos/vendas/total", STATUSES_PATH, DETAIL_PATH)


class TwoCompaniesTests(SalesOrdersTestCase):
    """O mesmo servidor, com cada empresa em um Bling simulado só dela."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.fakes = {COMPANY: self.bling("A", 1), OTHER: self.bling("B", 2)}
        self.sessions = {company: session(company=company) for company in self.fakes}
        original = self.connections.of

        def to_its_own_bling(who: Identity) -> BlingConnection:
            connection = original(who)
            transport = self.fakes[who.company_id].transport()
            connection._hub = SimpleNamespace(**vars(self.connections) | {"transport": transport})
            return connection

        changed = patch.object(self.connections, "of", to_its_own_bling)
        changed.start()
        self.addCleanup(changed.stop)
        self.enter(COMPANY)

    def bling(self, name: str, number: int) -> SalesBling:
        fake = SalesBling()
        fake.result = text_result({"data": [order(number)], "_meta": {"has_more": False}})
        fake.results = {
            "getSalesOrder": text_result({"data": detailed_order(1) | {"numeroLoja": name}}),
            "listStatusModules": text_result({"data": [module(20, "Vendas", "")]}),
            "listStatusModuleTransitions": text_result({"data": [transition((9, "Atendido"), (5, f"Só de {name}"))]}),
        }
        return fake

    def enter(self, company: uuid.UUID) -> None:
        self.reading.return_value = self.sessions[company]

    async def connect_company(self, company: uuid.UUID) -> None:
        self.enter(company)
        self.assertEqual((await self.http.post("/auth/bling/connect")).status_code, 202)
        connection = self.connections.of(WHO[company])
        query = parse_qs(urlparse(await self.authorization_url(connection)).query)
        self.fakes[company].code_challenge = query["code_challenge"][0]
        params = {"code": CODE, "state": query["state"][0], "iss": ISSUER}
        self.assertEqual((await self.http.get(f"{CALLBACK_BASE}/auth/bling/callback", params=params)).status_code, 303)
        await connection._local.task

    async def status(self) -> dict:
        return (await self.http.get("/auth/bling/status")).json()

    async def read_everything(self) -> str:
        answers = [await self.http.get(path, params=PERIOD) for path in PATHS]
        self.assertEqual([answer.status_code for answer in answers], [200] * len(PATHS))
        return "".join(answer.text for answer in answers)

    async def test_connection_of_one_serves_nobody_else(self):
        await self.connect_company(COMPANY)
        self.assertEqual((await self.status())["status"], "succeeded")
        self.enter(OTHER)
        seen = {key: value for key, value in (await self.status()).items() if value}
        self.assertEqual(seen, {"status": "idle", "access": "none"})
        self.assertEqual((await self.http.get("/auth/bling/tools")).status_code, 409)
        for path in PATHS:
            self.assertEqual((await self.http.get(path, params=PERIOD)).status_code, 409, path)
        self.assertEqual((self.fakes[COMPANY].calls, self.fakes[OTHER].mcp_methods), ([], []))

    async def test_each_company_reads_only_its_own_account(self):
        await self.connect_company(COMPANY)
        await self.connect_company(OTHER)
        self.enter(COMPANY)
        mine = await self.read_everything()
        self.enter(OTHER)
        theirs = await self.read_everything()
        self.assertIn("Só de A", mine)
        self.assertNotIn("Só de B", mine)
        self.assertIn("Só de B", theirs)
        self.assertNotIn("Só de A", theirs)

    async def test_company_sent_by_the_browser_is_ignored(self):
        await self.connect_company(OTHER)
        self.enter(COMPANY)
        for name in ("empresa", "company_id", "id_empresa"):
            answer = await self.http.get(
                "/pedidos/vendas", params=PERIOD | {name: str(OTHER)}, headers={f"x-{name}": str(OTHER)}
            )
            self.assertEqual(answer.status_code, 409)
            self.assertEqual((await self.http.get("/auth/bling/status", params={name: str(OTHER)})).json()["tools"], [])
        self.assertEqual(self.fakes[OTHER].calls, [])

    async def test_failure_of_one_does_not_reach_the_other(self):
        await self.connect_company(COMPANY)
        await self.connect_company(OTHER)
        self.fakes[COMPANY].accepted_token = "nenhum"  # noqa: S105 (não é um acesso)
        self.enter(COMPANY)
        self.assertEqual((await self.query()).status_code, 409)
        self.assertEqual((await self.status())["status"], "idle")
        self.enter(OTHER)
        self.assertEqual((await self.query()).status_code, 200)
        self.assertEqual((await self.status())["status"], "succeeded")

    async def test_two_companies_connect_at_the_same_time_and_answers_do_not_cross(self):
        states = {}
        for company in self.fakes:
            self.enter(company)
            self.assertEqual((await self.http.post("/auth/bling/connect")).status_code, 202)
        for company, fake in self.fakes.items():
            connection = self.connections.of(WHO[company])
            query = parse_qs(urlparse(await self.authorization_url(connection)).query)
            fake.code_challenge, states[company] = query["code_challenge"][0], query["state"][0]
            self.enter(company)
            url = await self.authorization_url(connection)
            self.assertEqual((await self.status())["authorization_url"], url)
        callback = f"{CALLBACK_BASE}/auth/bling/callback"
        # A volta de B não conclui a de A, mesmo com A na tela.
        self.enter(COMPANY)
        await self.http.get(callback, params={"code": CODE, "state": states[OTHER], "iss": ISSUER})
        await self.connections.of(WHO[OTHER])._local.task
        self.assertEqual((await self.status())["status"], "running")
        self.assertEqual(self.fakes[COMPANY].token_requests, [])
        await self.http.get(callback, params={"error": "access_denied", "state": states[COMPANY]})
        with self.assertLogs("uvicorn.error", "ERROR"):
            await self.connections.of(WHO[COMPANY])._local.task
        self.assertEqual((await self.status())["status"], "failed")
        self.enter(OTHER)
        self.assertEqual((await self.status())["status"], "succeeded")

    async def test_cancelling_stops_only_the_own_company(self):
        for company in self.fakes:
            self.enter(company)
            await self.http.post("/auth/bling/connect")
        self.enter(COMPANY)
        self.assertEqual((await self.http.post("/auth/bling/cancel")).status_code, 204)
        self.assertEqual((await self.status())["status"], "idle")
        self.assertEqual((await self.http.post("/auth/bling/cancel")).status_code, 409)
        self.assertTrue(self.connections.of(WHO[OTHER]).running)

    async def test_switching_company_during_the_wait_hides_the_result(self):
        await self.connect_company(COMPANY)
        await self.connect_company(OTHER)
        self.enter(COMPANY)
        self.fakes[COMPANY].call_delay = 0.1
        for path in ("/pedidos/vendas", STATUSES_PATH):
            waiting = asyncio.create_task(self.http.get(path, params=PERIOD))
            await asyncio.sleep(0.05)
            self.access.side_effect = None
            self.access.return_value = None  # `session_access`, perguntada pela empresa de antes
            answer = await waiting
            self.assertEqual((answer.status_code, answer.json()["motivo"]), (401, "sessao_encerrada"))
            self.access.side_effect = access_of


class AttemptOwnershipTests(SalesOrdersTestCase):
    async def test_address_is_only_for_the_session_that_asked(self):
        await self.http.post("/auth/bling/connect")
        url = await self.authorization_url()
        answer = await self.http.get("/auth/bling/status")
        self.assertEqual((answer.json()["authorization_url"], answer.headers["cache-control"]), (url, "no-store"))
        started = self.reading.return_value
        for other in (session(), session(role=Role.ADMIN)):  # a mesma pessoa em outra aba, e outra pessoa
            self.reading.return_value = other
            body = (await self.http.get("/auth/bling/status")).json()
            self.assertEqual((body["status"], body["authorization_url"]), ("running", None))
        self.reading.return_value = started
        self.assertEqual((await self.http.post("/auth/bling/cancel")).status_code, 204)
        self.assertIsNone((await self.http.get("/auth/bling/status")).json()["authorization_url"])
        state = parse_qs(urlparse(url).query)["state"][0]
        late = await self.http.get(f"{CALLBACK_BASE}/auth/bling/callback", params={"code": CODE, "state": state})
        self.assertEqual((late.status_code, self.fake.token_requests), (400, []))

    async def test_who_may_start_does_not_depend_on_a_previous_connection(self):
        for role, expected in ((Role.OWNER, 202), (Role.ADMIN, 202), (Role.MANAGER, 403), (Role.SELLER, 403)):
            self.reading.return_value = session(role=role)
            with self.subTest(role=role):
                self.assertEqual((await self.http.post("/auth/bling/connect")).status_code, expected)
                self.assertEqual(
                    (await self.http.post("/auth/bling/cancel")).status_code, 204 if expected == 202 else 403
                )
        self.reading.return_value = session(Step.NONE)
        for path in ("connect", "cancel"):
            self.assertEqual((await self.http.post(f"/auth/bling/{path}")).status_code, 401)

    async def test_cancelling_a_new_attempt_keeps_the_access_in_use(self):
        await self.connect()
        with patch("app.bling_mcp.list_tools", lambda _: asyncio.Event().wait()):
            await self.http.post("/auth/bling/connect")
            await asyncio.sleep(0.05)
            self.assertEqual((await self.http.post("/auth/bling/cancel")).status_code, 204)
        self.assertEqual((await self.http.get("/auth/bling/status")).json()["status"], "succeeded")
        self.assertEqual((await self.query()).status_code, 200)

    async def test_cancelling_works_even_if_the_sdk_hides_it(self):
        """Cancelado enquanto abre a sessão, o SDK responde com outro erro. Não é uma falha: a pessoa desistiu."""

        async def hidden(_):
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                raise RuntimeError("canal fechado") from None

        await self.connect()
        with patch("app.bling_mcp.list_tools", hidden), self.assertNoLogs("uvicorn.error", "ERROR"):
            await self.http.post("/auth/bling/connect")
            await asyncio.sleep(0.2)
            self.assertEqual((await self.http.post("/auth/bling/cancel")).status_code, 204)
        self.assertEqual((await self.http.get("/auth/bling/status")).json()["status"], "succeeded")


class GenerationTests(SalesOrdersTestCase):
    async def replace_with(self, access: Authorization) -> None:
        mine = self.store.companies[COMPANY]
        mine.authorization = replace(access, generation=access.generation + 1, version=0)
        mine.link = replace(mine.link, generation=access.generation + 1)

    async def swap(self) -> None:
        """Outra autorização entra no lugar da atual."""
        await self.replace_with(await self.connection.usable())

    async def test_result_of_a_replaced_connection_is_thrown_away(self):
        await self.connect()
        self.fake.call_delay = 0.1
        waiting = asyncio.create_task(self.query())
        await asyncio.sleep(0.05)
        await self.swap()
        with self.assertLogs("uvicorn.error", "ERROR"):
            answer = await waiting
        self.assertEqual(answer.status_code, 502)
        self.assertIn("mudou durante a consulta", answer.json()["detail"])

    async def test_total_never_mixes_two_connections(self):
        await self.connect()
        self.fake.results = {
            "listStatusModules": text_result({"data": [module(20, "Vendas", "")]}),
            "listStatusModuleTransitions": text_result({"data": [transition((9, "Atendido"), (5, "Aberto"))]}),
        }
        self.fake.pages = [
            text_result({"data": [order(number)], "_meta": {"has_more": number < 3}}) for number in (1, 2, 3)
        ]
        original, pages = BlingConnection.use, []

        async def swapping(connection, *args, **options):
            result = await original(connection, *args, **options)
            pages.append(1)
            if len(pages) == 3:  # módulos, transições e a primeira página
                await self.swap()
            return result

        with patch.object(BlingConnection, "use", swapping), self.assertLogs("uvicorn.error"):
            answer = await self.http.get("/pedidos/vendas/total", params=PERIOD)
        self.assertGreaterEqual(answer.status_code, 500)  # nem mesmo um total parcial
        self.assertNotIn("valor", answer.json())

    async def test_a_late_conclusion_does_not_replace_a_newer_connection(self):
        await self.connect()
        await self.connection.disconnect()
        original = BlingConnection._authorize

        async def slower(connection, attempt):
            result = await original(connection, attempt)
            mine = self.store.companies[COMPANY]
            mine.link = replace(mine.link, generation=mine.link.generation + 1)  # outra terminou antes desta
            return result

        with patch.object(BlingConnection, "_authorize", slower), self.assertLogs("uvicorn.error", "ERROR"):
            await self.start_and_authorize(self.fake)
            body = await self.finished_status()
        self.assertIn("mudou", body["error"]["message"])
        self.assertIsNone(await self.store.load(OWNER))


class RenewalTests(SalesOrdersTestCase):
    async def expired(self) -> Authorization:
        mine = self.store.companies[COMPANY]
        mine.authorization = replace(mine.authorization, expires_at=datetime.now(UTC))
        return mine.authorization

    async def test_simultaneous_queries_renew_once(self):
        await self.connect()
        await self.expired()
        answers = await asyncio.gather(*(self.query() for _ in range(5)))
        self.assertEqual([answer.status_code for answer in answers], [200] * 5)
        self.assertEqual([form["grant_type"] for form in self.fake.token_requests].count("refresh_token"), 1)
        self.assertEqual((await self.connection.usable()).version, 1)

    async def test_only_what_never_left_keeps_the_access(self):
        for response, expected, remains in (
            (httpx2.ConnectError(PROVIDER_TEXT), 502, True),  # não saiu daqui: o código continua valendo
            (httpx2.ConnectTimeout(PROVIDER_TEXT), 502, True),
            (httpx2.ReadTimeout(PROVIDER_TEXT), 409, False),  # daqui em diante, pode ter sido gasto
            (httpx2.Response(503, text=PROVIDER_TEXT), 409, False),
            (httpx2.Response(200, text=PROVIDER_TEXT), 409, False),
            (httpx2.Response(400, json={"error": "invalid_grant"}), 409, False),
        ):
            if await self.store.load(OWNER) is None:  # com um acesso que ainda vale, conectar não pede outro login
                await self.connect()
            await self.expired()
            with self.subTest(response=repr(response)), patch.object(self.fake, "token", side_effect=[response]):
                answer = await self.query()
                self.assertEqual(answer.status_code, expected)
                self.assertNotIn(PROVIDER_TEXT, answer.text)
                self.assertIs(await self.store.load(OWNER) is not None, remains)

    async def test_without_a_refresh_token_nothing_is_sent(self):
        self.fake.token_body = {"access_token": ACCESS_TOKEN, "token_type": "Bearer", "expires_in": 3600}
        await self.connect()
        requests = len(self.fake.token_requests)
        await self.expired()
        self.assertEqual((await self.query()).status_code, 409)
        self.assertEqual(len(self.fake.token_requests), requests)

    async def test_refusal_during_the_query_renews_and_repeats_once(self):
        await self.connect()
        self.fake.accepted_token = "token-renovado-ficticio"  # noqa: S105 (fictício)
        self.assertEqual((await self.query()).status_code, 200)
        self.assertEqual(self.fake.token_requests[-1]["grant_type"], "refresh_token")


class DisconnectTests(SalesOrdersTestCase):
    async def test_disconnecting_is_immediate_and_says_what_is_missing(self):
        self.assertEqual((await self.http.post("/auth/bling/disconnect")).status_code, 409)
        await self.connect()
        with self.assertLogs("uvicorn.error", "WARNING"):  # este Bling não publica onde revogar
            answer = await self.http.post("/auth/bling/disconnect")
        self.assertEqual((answer.status_code, answer.json()), (200, {"remote_revocation": RemoteRevocation.PENDING}))
        body = (await self.http.get("/auth/bling/status")).json()
        self.assertEqual(
            (body["status"], body["access"], body["remote_revocation"], body["tools"]),
            ("idle", "disconnected", "pending", []),
        )
        self.assertEqual((await self.query()).status_code, 409)
        self.assertEqual((await self.http.get("/auth/bling/tools")).status_code, 409)

    async def test_only_who_manages_and_with_a_recent_password(self):
        await self.connect()
        for current, reason in (
            (session(role=Role.MANAGER), "sem_permissao"),
            (session(role=Role.SELLER), "sem_permissao"),
            (session(minutes=11), "confirmar_senha"),
        ):
            self.reading.return_value = current
            answer = await self.http.post("/auth/bling/disconnect")
            self.assertEqual((answer.status_code, answer.json()["motivo"]), (403, reason))
        self.assertIsNotNone(await self.store.load(OWNER))


class ScopeTests(McpFlowTestCase):
    async def outcome(self, fake: FakeBling, scope: str = "read") -> tuple[dict, dict]:
        self.connections.settings = BlingSettings(_env_file=None, scope=scope)
        self.use(fake)
        with self.assertLogs("uvicorn.error"):
            query = await self.start_and_authorize(fake, iss=ISSUER)
            return await self.finished_status(), query

    async def test_only_reading_is_requested_and_accepted(self):
        body, query = await self.outcome(FakeBling())
        self.assertEqual((body["status"], query["scope"]), ("succeeded", ["bling:read"]))
        self.assertEqual((await self.connection.usable()).scopes, {"bling:read"})

    async def test_more_than_requested_is_refused(self):
        fake = FakeBling()
        fake.granted = "bling:read bling:write"
        body, _ = await self.outcome(fake)
        self.assertEqual((body["status"], body["error"]["stage"]), ("failed", "scope"))
        self.assertIsNone(await self.store.load(OWNER))

    async def test_server_without_a_reading_scope_never_reaches_the_person(self):
        fake = self.use(FakeBling())
        for offered in ("bling:write", "tudo"):
            fake.offered = offered
            with self.assertLogs("uvicorn.error", "ERROR"):
                await self.http.post("/auth/bling/connect")
                body = await self.finished_status()
            self.assertEqual((body["error"]["stage"], fake.token_requests), ("scope", []))

    async def test_writing_scope_is_an_explicit_choice(self):
        fake = FakeBling()
        fake.granted = "bling:read bling:write"
        body, query = await self.outcome(fake, "read_write")
        self.assertEqual((body["status"], query["scope"]), ("succeeded", ["bling:read bling:write"]))


class AccountTests(McpFlowTestCase):
    """A conta só é conhecida se o conector a informar. O MCP do Bling não informa: a sonda daqui é fictícia."""

    async def again(self, fake: FakeBling) -> dict:
        if (current := await self.store.load(OWNER)) is not None:
            await self.connection.refused(current)
        with self.assertLogs("uvicorn.error"):
            await self.start_and_authorize(fake, iss=ISSUER)
            return await self.finished_status()

    async def test_another_or_unknown_account_does_not_replace_a_proven_one(self):
        fake = FakeBling()
        probe = AsyncMock(return_value="conta-1")
        self.connections.probe = probe
        self.use(fake)
        body = await self.again(fake)
        self.assertEqual((body["status"], body["account_proven"]), ("succeeded", True))
        self.assertNotIn("conta-1", str(body))
        for other in ("conta-2", None):
            probe.return_value = other
            body = await self.again(fake)
            self.assertEqual(body["status"], "failed")
            self.assertIn("mesma conta", body["error"]["message"])
            self.assertIsNone(await self.store.load(OWNER))
        probe.return_value = "conta-1"
        self.assertEqual((await self.again(fake))["status"], "succeeded")

    async def test_without_proof_every_authorization_is_a_new_generation(self):
        fake = self.use(FakeBling())
        for generation in (1, 2):
            self.assertIs((await self.again(fake))["account_proven"], False)
            self.assertEqual(await self.connection.generation(), generation)


class AuthorizationTests(unittest.TestCase):
    def test_secrets_are_not_in_the_representation(self):
        text = repr(Authorization("seg-1", "seg-2", "seg-3", "https://x", "y", frozenset(), None))
        self.assertNotIn("seg-", text)


class BlingSettingsTests(unittest.TestCase):
    def test_return_address_is_local_or_the_page_itself(self):
        hosted = SETTINGS.model_copy(update={"public_url": "https://loja.example"})
        own = BlingSettings(_env_file=None, callback_url="https://loja.example/auth/bling/callback")
        own.check(hosted)
        BlingSettings(_env_file=None).check(SETTINGS)
        for settings, access in (
            (own, SETTINGS),
            (BlingSettings(_env_file=None), hosted.model_copy(update={"environment": "production"})),
        ):
            with self.assertRaises(BlingConfigurationError):
                settings.check(access)

    def test_other_addresses_are_refused_without_repeating_them(self):
        for value in (
            "http://loja.example/auth/bling/callback",
            f"{BASE}/auth/bling/callback",
            "https://loja.example/outro",
            "https://loja.example/auth/bling/callback?x=1",
        ):
            with (
                patch.dict("os.environ", {"BLING_CALLBACK_URL": value}),
                self.assertRaises(BlingConfigurationError) as caught,
            ):
                load_bling_settings(None)
            self.assertEqual(str(caught.exception), "configuração inválida (BLING_CALLBACK_URL).")

    def test_the_key_is_only_for_this_and_never_shown(self):
        key = Fernet.generate_key().decode()
        same = SETTINGS.model_copy(update={"factor_keys": SecretStr(f"1:{Fernet.generate_key().decode()},2:{key}")})
        settings = BlingSettings(_env_file=None, token_keys=f"7:{key}")
        settings.check(SETTINGS)
        with self.assertRaises(BlingConfigurationError) as caught:
            settings.check(same)
        self.assertNotIn(key, str(caught.exception) + repr(settings))
        for value in ("1:curta", key, f"0:{key}", f"1:{key},1:{key}"):
            with (
                patch.dict("os.environ", {"BLING_TOKEN_KEYS": value}),
                self.assertRaises(BlingConfigurationError) as caught,
            ):
                load_bling_settings(None)
            self.assertEqual(str(caught.exception), "configuração inválida (BLING_TOKEN_KEYS).")

    def test_leftovers_of_the_old_integration_are_ignored(self):
        with patch.dict("os.environ", {"BLING_BASE_URL": "u", "BLING_ACCESS_TOKEN": "t"}):
            self.assertNotIn("'t'", repr(load_bling_settings(None)))


class RegistryTests(unittest.TestCase):
    def test_same_company_same_connection(self):
        connections = BlingConnections(BlingSettings(_env_file=None), MemoryConnections())
        self.assertIs(connections.of(WHO[COMPANY])._local, connections.of(replace(OWNER, user_id=OTHER))._local)
        self.assertIsNot(connections.of(WHO[COMPANY])._local, connections.of(WHO[OTHER])._local)


class ConnectionChangedTests(unittest.TestCase):
    def test_message_tells_what_to_do(self):
        self.assertIn("Repita", str(ConnectionChanged()))


if __name__ == "__main__":
    unittest.main()
