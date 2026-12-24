"""A autorização do Bling no banco: reinício, dois processos, renovação única, revogação e segredos cifrados.

O Bling é simulado e as pessoas são fictícias. Cada `BlingConnections` faz o papel de um processo da API: tem o próprio
pool e a própria memória. Processos de verdade renovando ao mesmo tempo estão no fim.
"""

import asyncio
import json
import unittest
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlparse

import httpx2
from access_support import BRUNO, DAVI, HUGO, identity
from bling_support import CODE, ISSUER, PROVIDER_TEXT, SalesBling, order, text_result
from cryptography.fernet import Fernet
from mcp.client.auth import AuthorizationCodeResult
from session_support import ANA, FABIO, SETTINGS, A, B, SessionTestCase
from sqlalchemy import text
from support import PROJECT, ProcessTestCase, eventually

from app import bling_mcp
from app.access.permissions import Permission
from app.bling_failures import FailureCode, RenewalFailed
from app.bling_mcp import BlingConnection, BlingConnections
from app.config import ApiDatabase, BlingSettings, MigrationDatabase, WorkerDatabase
from app.database.errors import DatabaseError, DatabaseUnavailable
from app.integrations import storage
from app.integrations.codes import Connector
from app.integrations.contracts import (
    AccessState,
    AccountMismatch,
    Authorization,
    ConnectionState,
    RemoteRevocation,
    SecretsUnavailable,
    StarterLost,
    Superseded,
)
from app.integrations.storage import DatabaseConnections
from app.mcp_auth import AuthorizationRequired, ConnectionChanged, Starter
from app.routers.guard import still_allowed
from ops import bling as ops_bling
from ops.server import connect

KEY, NEXT_KEY = (Fernet.generate_key().decode() for _ in range(2))
SECRETS = "acesso-secreto", "renovacao-secreta", "registro-secreto"
PERIOD = {"dataInicial": "2026-12-01", "dataFinal": "2026-12-02", "pagina": 1, "limite": 10}


def settings(*keys: str, **changes) -> BlingSettings:
    text_keys = ",".join(f"{number}:{key}" for number, key in enumerate(keys or (KEY,), 1))
    return BlingSettings(_env_file=None, token_keys=text_keys, **changes)


def access(**changes) -> Authorization:
    first, refresh, client = SECRETS
    return replace(
        Authorization(
            first,
            refresh,
            json.dumps({"client_id": client, "redirect_uris": ["http://127.0.0.1:8000/x"]}),
            f"{ISSUER}/token",
            f"{ISSUER}/mcp",
            frozenset({"bling:read"}),
            datetime.now(UTC) + timedelta(hours=1),
        ),
        **changes,
    )


class RotatingBling(SalesBling):
    """Cada código de renovação serve uma vez, como a RFC 9700 recomenda a clientes públicos."""

    def __init__(self) -> None:
        super().__init__()
        self.valid, self.count, self.reused, self.revoked = "refresh-ficticio", 0, 0, []
        self.revocation: httpx2.Response | Exception | None = httpx2.Response(200)

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/revoke":
            self.revoked.append({key: value[0] for key, value in parse_qs(request.content.decode()).items()})
            if isinstance(self.revocation, Exception):
                raise self.revocation
            return self.revocation
        answer = super().handle(request)
        if request.url.path.endswith("oauth-authorization-server") and self.revocation is not None:
            return httpx2.Response(200, json={**answer.json(), "revocation_endpoint": f"{ISSUER}/revoke"})
        return answer

    def token(self, request: httpx2.Request) -> httpx2.Response:
        form = {key: value[0] for key, value in parse_qs(request.content.decode()).items()}
        if form.get("grant_type") != "refresh_token":
            self.valid = "refresh-ficticio"
            return super().token(request)
        if form["refresh_token"] != self.valid:
            self.reused += 1
            return httpx2.Response(400, json={"error": "invalid_grant"})
        self.count += 1
        self.valid, self.accepted_token = f"refresh-{self.count}", f"acesso-{self.count}"
        body = {"access_token": self.accepted_token, "refresh_token": self.valid, "expires_in": 3600}
        return httpx2.Response(200, json={**body, "token_type": "Bearer"})


class StorageTestCase(SessionTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.store = self.new_store()
        self.sessions: dict[tuple, uuid.UUID] = {}

    def new_store(self, *keys: str, connector: Connector = Connector.BLING_MCP) -> DatabaseConnections:
        database = self.open(ApiDatabase)
        return DatabaseConnections(lambda: database, SETTINGS, settings(*keys).keys(), connector)

    async def session_of(self, person=ANA, company=A) -> uuid.UUID:
        return (await self.read(await self.enter(person, company))).session_id

    async def save(self, who=None, value: Authorization | None = None, store=None) -> Authorization:
        who, store, attempt = who or identity(ANA), store or self.store, uuid.uuid4()
        session = await self.session_of(who.user_id, who.company_id)
        self.assertTrue(await store.begin(who, session, attempt))
        return await store.save(who, attempt, value or access())

    def expire(self, company=A) -> None:
        self.query("UPDATE bling_connections SET expires_at = now() WHERE company_id = %s", company)


class SecretTests(StorageTestCase):
    async def test_what_goes_in_comes_back_and_nothing_is_readable(self):
        saved = await self.save()
        self.assertEqual((saved.generation, saved.version), (1, 0))
        self.assertEqual(await self.store.load(identity(HUGO)), saved)  # da empresa, e não de quem conectou
        everything = "".join(
            self.value(f"SELECT coalesce(string_agg(t::text, ''), '') FROM {table} t")  # noqa: S608 (lista fixa)
            + self.value(f"SELECT coalesce(string_agg(encode(t::text::bytea, 'escape'), ''), '') FROM {table} t")  # noqa: S608
            for table in ("bling_connections", "bling_attempts", "audit_events", "account_events")
        )
        rows = self.query("SELECT access, refresh, client FROM bling_credentials")
        for secret in (*SECRETS, KEY):
            self.assertNotIn(secret, everything)
            self.assertFalse(any(secret.encode() in bytes(column) for column in rows[0]))
        for view in (repr(saved), repr(await self.store.link(identity(ANA)))):
            self.assertFalse(any(secret in view for secret in SECRETS))
        self.assertEqual(
            self.query("SELECT action, outcome, actor_id FROM audit_events WHERE resource_type = 'connection'"),
            [("connection.established", "succeeded", ANA)],
        )

    async def test_a_secret_only_opens_where_it_belongs(self):
        await self.save()
        await self.save(identity(DAVI, B), access(access_token="de-b"))
        kept = self.query("SELECT company_id, access, refresh, client FROM bling_credentials ORDER BY company_id")
        restore = "UPDATE bling_credentials SET access = %s, refresh = %s, client = %s WHERE company_id = %s"
        other = "(SELECT o.{0} FROM bling_credentials o WHERE o.company_id <> bling_credentials.company_id)"
        for change in (
            *(f"{column} = {other.format(column)}" for column in ("access", "refresh", "client")),
            "access = refresh",
            "refresh = access",
            "client = access",
            "access = set_byte(access, 40, (get_byte(access, 40) + 1) %% 256)",
            "key_version = 2",
        ):
            with self.subTest(change=change), self.assertLogs("uvicorn.error", "ERROR") as logs:
                self.query(f"UPDATE bling_credentials SET {change} WHERE company_id = '{A}'")  # noqa: S608 (lista fixa)
                with self.assertRaises(SecretsUnavailable) as caught:
                    await self.store.load(identity(ANA))
            for secret in SECRETS:
                self.assertNotIn(secret, str(caught.exception) + "".join(logs.output))
            self.assertEqual((await self.store.load(identity(DAVI, B))).access_token, "de-b")
            self.query("UPDATE bling_credentials SET key_version = 1")
            for company, *columns in kept:
                self.query(restore, *columns, company)
        # A conta também faz parte: outra no lugar dela invalida o segredo.
        self.query("UPDATE bling_connections SET account_id = 'outra' WHERE company_id = %s", A)
        with self.assertRaises(SecretsUnavailable), self.assertLogs("uvicorn.error", "ERROR"):
            await self.store.load(identity(ANA))

    async def test_without_the_key_nothing_works_and_nothing_is_lost(self):
        saved = await self.save()
        keyless = DatabaseConnections(self.store._find_database, SETTINGS, BlingSettings(_env_file=None).keys())
        hub = BlingConnections(settings(), keyless)
        with self.assertLogs("uvicorn.error", "ERROR"):
            view = await hub.of(identity(ANA)).view()
            with self.assertRaises(SecretsUnavailable):
                await keyless.begin(identity(ANA), await self.session_of(), uuid.uuid4())
            with self.assertRaises(SecretsUnavailable):
                await keyless.renew(identity(ANA), saved, AsyncMock(side_effect=AssertionError("não pode renovar")))
        self.assertEqual((view.state, view.access), (ConnectionState.FAILED, AccessState.UNAVAILABLE))
        self.assertEqual(await self.store.load(identity(ANA)), saved)  # a chave voltou, e o acesso também

    async def test_rotation_keeps_everybody_connected(self):
        saved = await self.save()
        await self.save(identity(DAVI, B))
        both = self.new_store(KEY, NEXT_KEY)
        self.assertEqual(await both.load(identity(ANA)), saved)
        await both.renew(identity(ANA), saved, AsyncMock(return_value=access(access_token="novo")))
        versions = "SELECT key_version FROM bling_credentials ORDER BY (company_id = %s) DESC"
        self.assertEqual(self.query(versions, A), [(2,), (1,)])  # uma renovação já usa a mais nova
        keys = settings(KEY, NEXT_KEY).keys()
        with connect(self.settings(MigrationDatabase)) as connection:
            self.assertEqual(ops_bling.check(connection, settings(KEY).keys()), {1: (1, 1), 2: (1, 0)})
            with self.assertRaises(SecretsUnavailable), self.assertLogs("uvicorn.error"):
                ops_bling.rekey(connection, ops_bling.ConnectionKeys({3: Fernet(NEXT_KEY)}))
            self.assertEqual((ops_bling.rekey(connection, keys), ops_bling.rekey(connection, keys)), (1, 0))
        only = DatabaseConnections(self.store._find_database, SETTINGS, ops_bling.ConnectionKeys({2: Fernet(NEXT_KEY)}))
        self.assertEqual((await only.load(identity(ANA))).access_token, "novo")
        self.assertEqual((await only.load(identity(DAVI, B))).access_token, SECRETS[0])


class IsolationTests(StorageTestCase):
    async def test_the_database_shows_only_the_own_company(self):
        await self.save()
        await self.save(identity(DAVI, B))
        for table in ("bling_connections", "bling_credentials"):
            count = text(f"SELECT array_agg(company_id) FROM {table}")  # noqa: S608 (lista fixa)
            for person, company, expected in ((ANA, A, [A]), (DAVI, B, [B]), (ANA, B, None), (None, None, None)):
                async with self.raw(person, company) as session:
                    self.assertEqual(await session.scalar(count), expected)
        for statement in (
            "UPDATE bling_connections SET status = 'active'",
            "DELETE FROM bling_credentials",
            "INSERT INTO bling_connections DEFAULT VALUES",
            "SELECT id FROM bling_attempts",
            "SELECT require_bling_manager()",
        ):
            with self.subTest(statement=statement), self.assertRaises(DatabaseError):
                async with self.raw(ANA, A) as session:
                    await session.execute(text(statement))
        for statement in ("SELECT status FROM bling_connections", "SELECT disconnect_bling('bling_mcp')"):
            with self.subTest(statement=statement), self.assertRaises(DatabaseError):
                async with self.open(WorkerDatabase).transaction() as session:
                    await session.execute(text(statement))

    async def test_a_connector_does_not_use_the_access_of_another(self):
        rest = self.new_store(connector=Connector.BLING_REST)
        mine = await self.save()
        self.assertEqual((await rest.link(identity(ANA)), await rest.load(identity(ANA))), (None, None))
        theirs = await self.save(value=access(access_token="de-rest"), store=rest)
        await rest.withdraw(identity(ANA))
        self.assertEqual((theirs.generation, await self.store.load(identity(ANA))), (1, mine))

    async def test_only_who_manages_the_company_connects_or_disconnects(self):
        await self.save()
        for person in (BRUNO, FABIO):
            who, session = identity(person), await self.session_of(person)
            for call in (
                self.store.begin(who, session, uuid.uuid4()),
                self.store.cancel(who),
                self.store.attempt(who, session),
                self.store.withdraw(who),
            ):
                with self.assertRaises(DatabaseError):
                    await call
        self.assertTrue((await self.store.link(identity(ANA))).active)
        denied = "SELECT outcome FROM audit_events WHERE action = 'connection.revoked'"
        self.assertEqual(self.query(denied), [("failed",)] * 2)


class RenewalTests(StorageTestCase):
    async def test_two_processes_renew_once_and_both_receive_the_result(self):
        for who in (identity(ANA), identity(DAVI, B)):
            await self.save(who)
        calls = []

        async def renewal(current: Authorization) -> Authorization:
            calls.append(current.refresh_token)
            await asyncio.sleep(0.2)
            return access(access_token=f"novo-{len(calls)}", refresh_token="girou")

        stores = [self.store, self.new_store()]
        for who in (identity(ANA), identity(DAVI, B)):
            calls.clear()
            used = await self.store.load(who)
            found = await asyncio.gather(*(store.renew(who, used, renewal) for store in stores * 3))
            self.assertEqual(calls, [SECRETS[1]])
            self.assertEqual({(one.access_token, one.version, one.generation) for one in found}, {("novo-1", 1, 1)})
            self.assertEqual(await stores[1].load(who), found[0])

    async def test_a_late_renewal_does_not_undo_what_came_after(self):
        """O processo ficou parado durante a renovação. Enquanto isso, a empresa mudou a conexão."""

        async def take_over() -> None:
            self.query("UPDATE bling_connections SET renewal_until = now() - interval '1 second'")
            current = await self.store.load(identity(ANA))
            await self.new_store().renew(identity(ANA), current, AsyncMock(return_value=access(access_token="outro")))

        async def reconnect() -> None:
            await self.save(value=access(access_token="reconectado"))

        async def disconnect() -> None:
            await self.store.withdraw(identity(ANA))

        for change, remains in ((take_over, "outro"), (reconnect, "reconectado"), (disconnect, None)):
            await self.save()
            used = await self.store.load(identity(ANA))

            async def slow(_, change=change):
                await change()
                return access(access_token="atrasado")

            with self.subTest(change=change.__name__), self.assertRaises(Superseded):
                await self.store.renew(identity(ANA), used, slow)
            now = await self.store.load(identity(ANA))
            self.assertEqual(now and now.access_token, remains)
            with self.assertRaises(Superseded):  # nem usando de novo o que tinha em mãos
                if remains == "outro":
                    raise Superseded()  # a mesma geração: recebe a renovada, conferida acima
                await self.store.renew(identity(ANA), used, AsyncMock())

    async def test_failure_gives_the_turn_back_and_a_refusal_ends_the_access(self):
        saved = await self.save()
        with self.assertRaises(RenewalFailed):
            await self.store.renew(identity(ANA), saved, AsyncMock(side_effect=RenewalFailed()))
        self.assertEqual(await self.store.load(identity(ANA)), saved)
        self.assertEqual(self.query("SELECT renewal_id, renewal_until FROM bling_connections"), [(None, None)])
        with self.assertRaises(AuthorizationRequired):
            await self.store.renew(identity(ANA), saved, AsyncMock(side_effect=AuthorizationRequired()))
        self.assertIsNone(await self.store.load(identity(ANA)))
        self.assertEqual(self.value("SELECT count(*) FROM bling_credentials"), 0)
        self.assertEqual(self.query("SELECT status, generation FROM bling_connections"), [("reconnect", 1)])

    async def test_an_abandoned_renewal_is_taken_over(self):
        saved = await self.save()
        start = (
            "UPDATE bling_connections SET renewal_id = gen_random_uuid(), renewal_until = now() + interval '1 second'"
        )
        self.query(start)  # como um processo morto no meio
        renewed = await self.store.renew(identity(ANA), saved, AsyncMock(return_value=access(access_token="novo")))
        self.assertEqual((renewed.access_token, renewed.version), ("novo", 1))

    async def test_a_new_code_is_not_lost_by_who_gave_up_or_was_dismissed(self):
        """O Bling já trocou o código: quem começou pode ir embora, mas a empresa não pode perdê-lo."""
        saved, asked, released = await self.save(), asyncio.Event(), asyncio.Event()

        async def renewal(_):
            asked.set()
            await released.wait()
            return access(access_token="novo")

        waiting = asyncio.create_task(self.store.renew(identity(HUGO), saved, renewal))
        await asked.wait()
        waiting.cancel()
        self.query("UPDATE company_memberships SET deactivated_at = now() WHERE user_id = %s", HUGO)
        released.set()
        await self.store.close()
        self.assertEqual((await self.store.load(identity(ANA))).access_token, "novo")

    async def test_a_database_failure_after_the_exchange_is_retried(self):
        saved, real, failures = await self.save(), self.store._tell, iter((True, True, False))

        async def unstable(call, **values):
            if call.startswith("finish") and next(failures):
                raise DatabaseUnavailable()
            return await real(call, **values)

        with patch.object(self.store, "_tell", unstable), patch.object(storage.asyncio, "sleep", AsyncMock()):
            await self.store.renew(identity(ANA), saved, AsyncMock(return_value=access(access_token="novo")))
        self.assertEqual((await self.store.load(identity(ANA))).access_token, "novo")


class AttemptTests(StorageTestCase):
    async def begin(self, person=ANA, store=None) -> uuid.UUID | None:
        attempt = uuid.uuid4()
        session = self.session = await self.session_of(person)
        return attempt if await (store or self.store).begin(identity(person), session, attempt) else None

    async def test_answer_reaches_the_attempt_once_from_any_process(self):
        other, who = self.new_store(), identity(ANA)
        attempt = await self.begin()
        self.assertTrue(await self.store.show(who, attempt, "estado", "https://bling.com.br/?state=estado"))
        view = await other.attempt(who, self.session)
        self.assertEqual((view.running, view.url), (True, "https://bling.com.br/?state=estado"))
        self.assertIsNone((await other.attempt(identity(HUGO), await self.session_of(HUGO))).url)
        answer = AuthorizationCodeResult(code="codigo-secreto", state="estado", iss=ISSUER)
        self.assertIsNone(await other.answer("outro", answer))
        self.assertEqual(await other.answer("estado", answer), attempt)
        self.assertNotIn(b"codigo-secreto", bytes(self.value("SELECT answer FROM bling_attempts")))
        self.assertIsNone(await other.answer("estado", answer))
        self.assertIsNone((await other.attempt(who, self.session)).url)
        self.assertEqual((await self.store.follow(who, attempt)).answer, answer)
        self.assertEqual((await self.store.follow(who, attempt)).answer, None)
        self.assertIsNone(await other.answer("estado", answer))  # recolhido, continua sendo de uso único
        self.assertIsNone(self.value("SELECT answer FROM bling_attempts"))

    async def test_an_attempt_without_signal_gives_way(self):
        first = await self.begin()
        self.assertIsNone(await self.begin(HUGO))
        self.query("UPDATE bling_attempts SET seen_at = now() - interval '20 seconds'")
        view = await self.store.attempt(identity(HUGO), None)
        self.assertEqual((view.running, view.failure), (False, FailureCode.INTERRUPTED))
        second = await self.begin(HUGO)
        self.assertIsNotNone(second)
        self.assertFalse((await self.store.follow(identity(ANA), first)).alive)
        self.assertFalse(await self.store.show(identity(ANA), first, "x", "https://bling.com.br/"))
        with self.assertRaises(Superseded):  # o processo voltou, com um acesso que ninguém mais espera
            await self.store.save(identity(ANA), first, access())
        await self.store.end(first, FailureCode.NETWORK)
        self.assertTrue((await self.store.attempt(identity(HUGO), None)).running)

    async def test_only_one_starts_even_at_the_same_moment(self):
        who, session, stores = identity(ANA), await self.session_of(), [self.store, self.new_store()]
        for _ in range(3):
            started = await asyncio.gather(*(store.begin(who, session, uuid.uuid4()) for store in stores * 3))
            self.assertEqual(sorted(started), [False] * 5 + [True])
            self.assertTrue(await self.store.cancel(who))

    async def test_who_left_gives_way_and_the_late_answer_is_useless(self):
        attempt = await self.begin()
        await self.store.show(identity(ANA), attempt, "antigo", "https://bling.com.br/?state=antigo")
        self.assertIsNone(await self.begin(HUGO))
        self.query("UPDATE sessions SET ended_at = now(), end_reason = 'signed_out' WHERE user_id = %s", ANA)
        view = await self.store.attempt(identity(HUGO), None)
        self.assertEqual((view.running, view.failure), (False, FailureCode.NOT_ALLOWED))
        self.assertIsNotNone(await self.begin(HUGO))
        answer = AuthorizationCodeResult(code="codigo-secreto", state="antigo", iss=ISSUER)
        self.assertIsNone(await self.store.answer("antigo", answer))
        self.assertTrue((await self.store.attempt(identity(HUGO), self.session)).running)

    async def test_an_attempt_expires(self):
        attempt = await self.begin()
        self.query("UPDATE bling_attempts SET expires_at = now()")
        self.assertEqual((await self.store.attempt(identity(ANA), None)).failure, FailureCode.EXPIRED)
        with self.assertRaises(Superseded):
            await self.store.save(identity(ANA), attempt, access())

    async def test_losing_the_right_at_the_last_moment_saves_nothing(self):
        member = "UPDATE company_memberships SET {} WHERE user_id = %s AND company_id = %s"
        cases = {
            "sessão encerrada": lambda: self.query("UPDATE sessions SET ended_at = now(), end_reason = 'signed_out'"),
            "virou gerente": lambda: self.query(member.format("role = 'manager'"), HUGO, A),
            "desligada": lambda: self.query(member.format("deactivated_at = now()"), HUGO, A),
        }
        for name, change in cases.items():
            attempt = await self.begin(HUGO)
            change()
            with self.subTest(change=name), self.assertRaises((StarterLost, DatabaseError, Exception)):
                await self.store.save(identity(HUGO), attempt, access())
            self.assertEqual(self.value("SELECT count(*) FROM bling_connections"), 0)
            self.query(member.format("role = 'admin', deactivated_at = NULL"), HUGO, A)
            self.query("UPDATE bling_attempts SET ended_at = now()")
            self.backdate_links()

    async def test_disconnecting_ends_what_was_in_progress(self):
        await self.save()
        attempt = await self.begin(HUGO)
        await self.store.withdraw(identity(ANA))
        self.assertFalse((await self.store.follow(identity(HUGO), attempt)).alive)
        with self.assertRaises(Superseded):
            await self.store.save(identity(HUGO), attempt, access())
        self.assertIsNone(await self.store.load(identity(ANA)))

    async def test_another_account_needs_an_explicit_disconnection(self):
        await self.save(value=access(account_id="conta-1"))
        for other in ("conta-2", None):
            with self.subTest(other=other), self.assertRaises(AccountMismatch):
                await self.save(value=access(account_id=other))
            await self.store.cancel(identity(ANA))
        self.assertEqual((await self.save(value=access(account_id="conta-1"))).generation, 2)
        await self.store.withdraw(identity(ANA))
        self.assertEqual((await self.save(value=access(account_id="conta-2"))).generation, 4)

    async def test_failures_in_the_database_are_the_ones_in_the_code(self):
        await self.begin()
        for code in FailureCode:
            self.query("UPDATE bling_attempts SET failure = %s", code.value)
        with self.assertRaises(Exception):  # noqa: B017 (a regra do banco)
            self.query("UPDATE bling_attempts SET failure = 'texto livre'")


class TwoProcessesTests(StorageTestCase):
    """A conexão inteira, com o Bling simulado e dois `BlingConnections` que só dividem o banco."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.fake = RotatingBling()
        self.fake.result = text_result({"data": [order(1)], "_meta": {"has_more": False}})
        faster = patch.object(bling_mcp, "FOLLOW_SECONDS", 0.05)
        faster.start()
        self.addCleanup(faster.stop)
        self.first, self.second = self.process(), self.process()

    def process(self) -> BlingConnections:
        hub = BlingConnections(settings(), self.new_store(), transport=self.fake.transport())
        self.addAsyncCleanup(hub.close)
        return hub

    async def start(self, hub: BlingConnections, person=ANA, company=A) -> tuple[BlingConnection, uuid.UUID]:
        current = await self.read(await self.enter(person, company))

        async def allowed() -> bool:
            return await still_allowed(self.database, SETTINGS, current, Permission.MANAGE_BLING)

        connection = hub.of(current.identity())
        self.assertTrue(await connection.start(Starter(current.session_id, allowed)))
        return connection, current.session_id

    async def address(self, connection: BlingConnection, session: uuid.UUID) -> dict[str, str]:
        for _ in range(200):
            if url := (await connection.view(session)).authorization_url:
                query = {key: value[0] for key, value in parse_qs(urlparse(url).query).items()}
                self.fake.code_challenge = query["code_challenge"]
                return query
            await asyncio.sleep(0.02)
        self.fail("O endereço não apareceu.")

    async def connect(self, person=ANA, company=A) -> BlingConnection:
        connection, session = await self.start(self.first, person, company)
        state = (await self.address(connection, session))["state"]
        self.assertTrue(await self.first.deliver(state, AuthorizationCodeResult(code=CODE, state=state, iss=ISSUER)))
        await connection._local.task
        return connection

    async def orders(self, hub: BlingConnections, who=None) -> str:
        reading = hub.of(who or identity(ANA)).reading()
        return (await reading.call_read_tool("listSalesOrders", PERIOD)).content[0].text

    async def test_who_restarts_continues_connected(self):
        await self.connect()
        await self.first.close()
        logins = len(self.fake.registrations)
        fresh = self.process()
        self.assertIn('"numero": 1', await self.orders(fresh))
        view = await fresh.of(identity(HUGO)).view()
        self.assertEqual((view.state, view.access), (ConnectionState.SUCCEEDED, AccessState.VALID))
        self.assertEqual(len(self.fake.registrations), logins)

    async def test_the_answer_may_arrive_at_another_process(self):
        connection, session = await self.start(self.first)
        state = (await self.address(self.second.of(identity(ANA)), session))["state"]
        self.assertTrue(await self.second.deliver(state, AuthorizationCodeResult(code=CODE, state=state, iss=ISSUER)))
        await asyncio.wait_for(connection._local.task, 20)
        self.assertIn('"numero": 1', await self.orders(self.second))
        self.assertFalse(await self.first.deliver(state, AuthorizationCodeResult(code=CODE, state=state, iss=ISSUER)))

    async def test_another_process_can_cancel_and_the_code_is_never_exchanged(self):
        connection, session = await self.start(self.first)
        state = (await self.address(connection, session))["state"]
        self.assertTrue(await self.second.of(identity(HUGO)).cancel())
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(connection._local.task, 20)
        self.assertFalse(await self.first.deliver(state, AuthorizationCodeResult(code=CODE, state=state, iss=ISSUER)))
        self.assertEqual(self.fake.token_requests, [])
        self.assertIs((await connection.view()).state, ConnectionState.IDLE)

    async def test_stopping_the_process_tells_that_the_attempt_ended(self):
        await self.start(self.first)
        await self.first.close()
        view = await self.second.of(identity(ANA)).view()
        self.assertEqual((view.state, view.error.code), (ConnectionState.FAILED, FailureCode.INTERRUPTED))

    async def test_a_pause_seen_by_one_process_is_obeyed_by_the_other(self):
        await self.connect()
        healthy = self.fake.mcp

        def refusing(request: httpx2.Request) -> httpx2.Response:
            if b"tools/call" in request.content:
                return httpx2.Response(429, text=PROVIDER_TEXT, headers={"retry-after": "9"})
            return healthy(request)

        with patch.object(self.fake, "mcp", refusing), self.assertRaises(Exception):  # noqa: B017
            await self.orders(self.first)
        waited: list[float] = []

        async def wait(seconds: float) -> None:
            waited.append(seconds)

        self.second.pace.sleep = wait
        self.assertIn('"numero": 1', await self.orders(self.second))
        self.assertTrue(6 < waited[0] <= 9, waited)
        view = await self.first.of(identity(HUGO)).view()
        self.assertEqual((view.health.failure, view.health.attempts), (FailureCode.LIMITED, 1))
        self.assertGreater(view.health.answered_at, view.health.failed_at)
        self.assertIsNotNone(view.health.limited_at)
        kept = self.value("SELECT string_agg(h::text, '') FROM bling_health h")
        for secret in (*SECRETS, PROVIDER_TEXT, PERIOD["dataInicial"]):
            self.assertNotIn(secret, kept)

    async def test_the_company_of_the_other_account_is_not_slowed(self):
        await self.connect()
        await self.connect(DAVI, B)
        await self.first.store.hold(identity(ANA), 60)
        waited: list[float] = []

        async def wait(seconds: float) -> None:
            waited.append(seconds)

        self.second.pace.sleep = wait
        self.fake.accepted_token = "token-ficticio"
        await self.orders(self.second, identity(DAVI, B))
        self.assertEqual(waited, [])

    async def test_rotating_codes_survive_many_queries_in_two_processes(self):
        await self.connect()
        await self.connect(DAVI, B)
        self.fake.valid = "refresh-ficticio"
        for turn in range(1, 3):
            self.expire()
            await asyncio.gather(*(self.orders(hub) for hub in (self.first, self.second) * 4))
            self.assertEqual((self.fake.count, self.fake.reused), (turn, 0))
        self.assertEqual((await self.store.load(identity(ANA))).version, 2)
        self.assertEqual((await self.store.load(identity(DAVI, B))).version, 0)  # B não foi tocada

    async def test_disconnecting_stops_everybody_at_once(self):
        await self.connect()
        self.fake.call_delay = 0.4
        running = asyncio.create_task(self.orders(self.second))
        await asyncio.sleep(0.2)
        self.assertIs(await self.first.of(identity(HUGO)).disconnect(), RemoteRevocation.DONE)
        with self.assertRaises(ConnectionChanged):  # o que o Bling ainda respondeu não é entregue
            await running
        with self.assertRaises(AuthorizationRequired):
            await self.orders(self.second)
        self.assertEqual(
            self.fake.revoked,
            [{"token": "refresh-ficticio", "token_type_hint": "refresh_token", "client_id": "cliente-ficticio"}],
        )
        view = await self.second.of(identity(ANA)).view()
        self.assertEqual(
            (view.state, view.access, view.remote_revocation),
            (ConnectionState.IDLE, AccessState.DISCONNECTED, RemoteRevocation.DONE),
        )
        self.assertIsNone(await self.first.of(identity(ANA)).disconnect())
        trail = "SELECT action, outcome, actor_id FROM audit_events WHERE action = 'connection.revoked'"
        self.assertEqual(self.query(trail), [("connection.revoked", "succeeded", HUGO)])
        self.assertEqual(self.value("SELECT count(*) FROM bling_credentials"), 0)
        await self.connect()  # e conectar de novo é uma geração nova
        self.assertEqual((await self.store.load(identity(ANA))).generation, 3)

    async def test_the_other_side_may_not_confirm(self):
        for revocation in (httpx2.Response(503), httpx2.ConnectError("detalhe"), None):
            self.fake.revocation = revocation
            await self.connect()
            with self.subTest(revocation=repr(revocation)), self.assertLogs("uvicorn.error", "WARNING") as logs:
                self.assertIs(await self.first.of(identity(ANA)).disconnect(), RemoteRevocation.PENDING)
            self.assertNotIn("refresh", "".join(logs.output))
            view = await self.second.of(identity(ANA)).view()
            self.assertEqual(
                (view.access, view.remote_revocation), (AccessState.DISCONNECTED, RemoteRevocation.PENDING)
            )
            with self.assertRaises(AuthorizationRequired):
                await self.orders(self.second)

    async def test_leaving_does_not_disconnect_the_company(self):
        await self.connect()
        self.query("UPDATE sessions SET ended_at = now(), end_reason = 'signed_out'")
        self.query("UPDATE company_memberships SET role = 'manager' WHERE user_id = %s AND company_id = %s", HUGO, A)
        self.assertIn('"numero": 1', await self.orders(self.second))


# Um processo da API reduzido à renovação. Os dois partem do mesmo acesso vencido, ao mesmo tempo.
RENEWER = """
import asyncio, pathlib, sys, uuid
from dataclasses import replace
from app.access.context import Identity
from app.config import ApiDatabase, load_access_settings, load_bling_settings, require_database_settings
from app.database.engine import Database
from app.integrations.storage import DatabaseConnections
from app.runtime import run

async def main():
    database = Database(require_database_settings(ApiDatabase))
    store = DatabaseConnections(lambda: database, load_access_settings(), load_bling_settings().keys())
    who = Identity(uuid.UUID(sys.argv[1]), uuid.UUID(sys.argv[2]))
    async def renewal(current):
        print("renovou", flush=True)
        await asyncio.sleep(1)
        return replace(current, access_token="novo", refresh_token="girou")
    used = await store.load(who)
    print("pronto", flush=True)
    while not pathlib.Path("agora").exists():
        await asyncio.sleep(0.01)
    print("versao", (await store.renew(who, used, renewal)).version, flush=True)
    await database.close()

run(main())
"""


class RenewalProcessTests(ProcessTestCase, StorageTestCase):
    async def test_two_real_processes_renew_once(self):
        await self.save()
        self.environment["BLING_TOKEN_KEYS"] = f"1:{KEY}"
        (self.folder / "renovador.py").write_text(RENEWER, encoding="utf-8")
        started = [self.start("renovador", str(ANA), str(A)) for _ in range(2)]
        await eventually(lambda: all("pronto" in log() for _, log in started))
        (self.folder / "agora").touch()
        for process, log in started:
            self.assertEqual(process.wait(30), 0, log())
            self.assertIn("versao 1", log())
        self.assertEqual("".join(log() for _, log in started).count("renovou"), 1)
        self.assertEqual((await self.store.load(identity(ANA))).access_token, "novo")

    async def test_commands_never_show_a_secret(self):
        command = ("ops.bling", "--project", PROJECT)
        shown = [self.run_command(*command, "check")]
        self.assertIn("Nenhuma empresa", shown[0])
        self.environment["BLING_TOKEN_KEYS"] = f"1:{KEY}"
        self.assertRegex(self.run_command(*command, "new-key"), r"2:[\w-]{43}=")
        await self.save()
        shown.append(self.run_command(*command, "check"))
        self.assertIn("1 de 1", shown[-1])
        self.environment["BLING_TOKEN_KEYS"] = f"1:{KEY},2:{NEXT_KEY}"
        shown.append(self.run_command(*command, "rekey"))
        self.assertIn("1 conexões passaram para a chave da versão 2", shown[-1])
        for keys in ("", f"1:{KEY}", f"2:{KEY}", "2:invalida"):
            self.environment["BLING_TOKEN_KEYS"] = keys
            for name in ("check", "rekey"):
                shown.append(self.run_command(*command, name, success=False))
        for text_shown in shown:
            self.assertNotIn("Traceback", text_shown)
            for secret in (*SECRETS, KEY, NEXT_KEY, "invalida"):
                self.assertNotIn(secret, text_shown.replace("configuração inválida", ""))


if __name__ == "__main__":
    unittest.main()
