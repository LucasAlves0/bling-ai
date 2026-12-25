"""O que não se sabe da conexão nunca vira uma certeza: renovação sem resposta, espera longa e pausa do Bling.

Cada caso veio de um achado da revisão da entrega 6 (D6-01 a D6-06). O Bling é simulado, e as esperas são controladas
pelo teste: nenhum resultado depende da velocidade da máquina.
"""

import asyncio
import unittest
from unittest.mock import AsyncMock, patch

import httpx2
import test_bling_storage as storage_tests  # pelo módulo: importar a classe repetiria os testes dela
import test_session_routes as route_tests
from access_support import DAVI, HUGO, identity
from session_support import ANA, FABIO, A, B

from app.bling_failures import FailureCode, RenewalFailed
from app.integrations.contracts import AccessState, RemoteRevocation
from app.integrations.resilience import BlingLimited
from app.mcp_auth import AuthorizationRequired, ConnectionChanged


class Barrier:
    """Para uma requisição no Bling até o teste mandar seguir."""

    def __init__(self) -> None:
        self.reached, self.released = asyncio.Event(), asyncio.Event()

    async def __call__(self) -> None:
        self.reached.set()
        await self.released.wait()


class DoubtTestCase(storage_tests.TwoProcessesTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.before: dict[str, object] = {}  # por caminho: o que fazer antes de responder
        self.after: dict[str, object] = {}  # depois de o Bling já ter feito a parte dele

        async def handle(request: httpx2.Request) -> httpx2.Response:
            if action := self.before.get(request.url.path):
                await action()
            answer = self.fake.handle(request)
            if action := self.after.get(request.url.path):
                await action()
            return answer

        for hub in (self.first, self.second):
            hub.transport = httpx2.MockTransport(handle)

    @property
    def renewals(self) -> int:
        """Quantas vezes um código de renovação foi enviado, aceito ou não."""
        return self.fake.count + self.fake.reused

    async def again(self) -> None:
        """Outra autorização. Com a anterior ainda valendo, conectar não pediria um login."""
        await self.first.store.withdraw(identity(ANA))
        await self.connect()

    def waiting(self, hub, action) -> list[float]:
        """A primeira espera do processo é onde o resto acontece."""
        waited: list[float] = []

        async def wait(seconds: float) -> None:
            waited.append(seconds)
            if len(waited) == 1:
                await action()

        hub.pace.sleep = wait
        return waited


class UncertainRenewalTests(DoubtTestCase):
    """D6-01: o código pode ter sido gasto. Usá-lo de novo é o que faz um servidor rigoroso cortar o acesso."""

    async def lose(self) -> None:
        raise httpx2.ReadTimeout("detalhe do provedor")

    async def test_a_lost_answer_never_sends_the_same_code_again(self):
        await self.connect()
        await self.connect(DAVI, B)
        self.fake.valid = "refresh-ficticio"
        self.expire()
        self.after["/token"] = self.lose
        with self.assertRaises(AuthorizationRequired):
            await self.orders(self.first)
        self.after.clear()
        for hub in (self.first, self.second):
            with self.assertRaises(AuthorizationRequired):
                await self.orders(hub)
        self.assertEqual((self.renewals, self.fake.reused), (1, 0))
        view = await self.second.of(identity(HUGO)).view()
        self.assertEqual((view.access, view.health.failure), (AccessState.RECONNECT, FailureCode.RENEWAL_LOST))
        self.assertEqual(self.value("SELECT count(*) FROM bling_credentials WHERE company_id = %s", A), 0)
        self.fake.accepted_token = "token-ficticio"
        self.assertIn('"numero": 1', await self.orders(self.second, identity(DAVI, B)))
        await self.connect()  # a saída é conectar de novo, e nada do que passou atrapalha
        self.assertIn('"numero": 1', await self.orders(self.second))

    async def test_an_error_without_a_refusal_is_also_a_doubt(self):
        for status, body in ((500, "x"), (200, "x"), (302, "")):
            await self.connect()
            self.expire()
            answer = httpx2.Response(status, text=body)
            with (
                self.subTest(status=status),
                patch.object(self.fake, "token", lambda _, answer=answer: answer),
                self.assertRaises(AuthorizationRequired),
            ):
                await self.orders(self.first)
            self.assertIs((await self.first.of(identity(ANA)).view()).access, AccessState.RECONNECT)

    async def test_what_never_left_can_be_tried_again(self):
        """Sem conexão com o Bling, o código não chegou lá: a empresa não precisa conectar de novo."""

        async def unreachable() -> None:
            raise httpx2.ConnectError("detalhe do provedor")

        await self.connect()
        self.expire()
        self.before["/token"] = unreachable
        with self.assertRaises(RenewalFailed):
            await self.orders(self.first)
        self.assertEqual(self.renewals, 0)
        self.before.clear()
        self.assertIn('"numero": 1', await self.orders(self.second))
        self.assertEqual((self.renewals, self.fake.reused), (1, 0))

    async def test_who_stopped_in_the_middle_leaves_a_doubt_and_not_the_turn(self):
        saved = await self.save()
        self.query(
            "UPDATE bling_connections SET renewal_id = gen_random_uuid(), renewal_until = now() - interval '1 second'"
        )
        renewal = AsyncMock(side_effect=AssertionError("o código pode já ter sido gasto"))
        stores = [self.store, self.new_store()] * 3
        results = await asyncio.gather(
            *(store.renew(identity(ANA), saved, renewal) for store in stores), return_exceptions=True
        )
        self.assertEqual(renewal.await_count, 0)
        self.assertTrue(all(isinstance(result, Exception) for result in results), results)
        self.assertEqual(self.query("SELECT status, generation FROM bling_connections"), [("reconnect", 1)])
        self.assertIsNone(await self.store.load(identity(ANA)))

    async def test_the_late_answer_of_who_stopped_is_not_kept(self):
        saved = await self.save()

        async def slow(_):
            self.query("UPDATE bling_connections SET renewal_until = now() - interval '1 second'")
            with self.assertRaises(AuthorizationRequired):
                await self.new_store().renew(identity(ANA), saved, AsyncMock())
            return storage_tests.access(access_token="atrasado")

        with self.assertRaises(Exception):  # noqa: B017 (o que importa é não guardar)
            await self.store.renew(identity(ANA), saved, slow)
        self.assertEqual(self.value("SELECT count(*) FROM bling_credentials"), 0)


class DisconnectDuringRenewalTests(DoubtTestCase):
    """D6-02: a resposta sobre o código antigo não diz nada do novo, que nasceu no meio da desconexão."""

    async def disconnect_in_the_middle(self) -> asyncio.Task:
        await self.connect()
        self.expire()
        self.after["/token"] = self.barrier = Barrier()
        renewing = asyncio.create_task(self.orders(self.second))
        await self.barrier.reached.wait()  # o Bling já trocou o código, e a resposta ainda não chegou
        with self.assertLogs("uvicorn.error", "WARNING"):
            self.assertIs(await self.first.of(identity(HUGO)).disconnect(), RemoteRevocation.PENDING)
        with self.assertRaises(AuthorizationRequired):  # aqui já vale
            await self.orders(self.first)
        return renewing

    async def remote(self) -> RemoteRevocation | None:
        return (await self.first.of(identity(ANA)).view()).remote_revocation

    async def test_the_new_code_is_ended_too_before_saying_it_is_done(self):
        renewing = await self.disconnect_in_the_middle()
        self.assertIs(await self.remote(), RemoteRevocation.PENDING)
        self.barrier.released.set()
        with self.assertRaises(ConnectionChanged):
            await renewing
        self.assertEqual([sent["token"] for sent in self.fake.revoked], ["refresh-ficticio", "refresh-1"])
        self.assertIs(await self.remote(), RemoteRevocation.DONE)
        self.assertEqual(self.value("SELECT count(*) FROM bling_credentials"), 0)

    async def test_without_the_confirmation_of_the_new_code_it_stays_pending(self):
        renewing = await self.disconnect_in_the_middle()
        self.fake.revocation = httpx2.Response(503)
        self.barrier.released.set()
        with self.assertRaises(ConnectionChanged):
            await renewing
        self.assertEqual(len(self.fake.revoked), 2)
        self.assertIs(await self.remote(), RemoteRevocation.PENDING)

    async def test_a_new_connection_is_not_marked_by_the_code_of_the_old_one(self):
        renewing = await self.disconnect_in_the_middle()
        self.after.clear()
        await self.connect()
        self.fake.revoked.clear()
        self.barrier.released.set()
        with self.assertRaises(ConnectionChanged):
            await renewing
        self.assertEqual([sent["token"] for sent in self.fake.revoked], ["refresh-1"])  # o que ninguém guardou
        self.assertIsNone(await self.remote())
        self.assertTrue((await self.store.link(identity(ANA))).active)


class WaitingTests(DoubtTestCase):
    """D6-05 e D6-06: entre reservar a vez e usá-la, tudo pode ter mudado."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.connect()
        self.queue(5)
        self.fake.mcp_methods.clear()

    def queue(self, seconds: int) -> None:
        """Quanto falta para a próxima vez da empresa A, sem nenhuma pausa pedida."""
        self.query(
            "INSERT INTO bling_turns (queue, lane, next_at) VALUES (%s, 'common', now() + make_interval(secs => %s)) "
            "ON CONFLICT (queue, lane) DO UPDATE SET next_at = excluded.next_at, held_until = NULL",
            f"company:{A}",
            seconds,
        )

    async def test_nothing_is_asked_with_the_access_of_before(self):
        async def disconnect() -> None:
            await self.first.of(identity(HUGO)).disconnect()

        async def reconnect() -> None:
            await self.again()
            self.fake.mcp_methods.clear()

        for change, error in ((disconnect, AuthorizationRequired), (reconnect, ConnectionChanged)):
            await self.again()
            self.queue(5)
            self.fake.mcp_methods.clear()
            waited = self.waiting(self.second, change)
            with self.subTest(change=change.__name__), self.assertRaises((error, ConnectionChanged)):
                await self.orders(self.second)
            self.assertEqual((len(waited), self.fake.mcp_methods), (1, []))

    async def test_who_lost_the_access_while_waiting_asks_nothing(self):
        async def dismissed() -> None:
            self.query("UPDATE company_memberships SET deactivated_at = now() WHERE user_id = %s", HUGO)

        self.waiting(self.second, dismissed)
        with self.assertRaises(Exception):  # noqa: B017 (a recusa é testada nas rotas)
            await self.orders(self.second, identity(HUGO))
        self.assertEqual(self.fake.mcp_methods, [])

    async def test_a_pause_reaches_who_already_had_a_turn(self):
        """A vez foi dada antes da pausa e chegaria no meio dela."""
        calls: list[int] = []

        async def paused() -> None:
            await self.first.store.hold(identity(ANA), 1, 9)
            self.assertEqual(self.fake.mcp_methods, [])

        waited = self.waiting(self.second, paused)
        real = self.second.store.turn

        async def turn(who, lane):
            calls.append(1)
            return await real(who, lane)

        with patch.object(self.second.store, "turn", turn):
            self.queue(1)
            # O relógio do banco não anda com a espera simulada: na segunda vez, a pausa precisa ter acabado.
            sleep = self.second.pace.sleep

            async def then_time_passes(seconds: float) -> None:
                await sleep(seconds)
                if len(waited) == 2:
                    self.query("UPDATE bling_turns SET next_at = now(), held_until = now() - interval '1 second'")

            self.second.pace.sleep = then_time_passes
            await self.orders(self.second)
        self.assertLessEqual(waited[0], 1)
        self.assertGreater(waited[1], 7)
        self.assertEqual(len(calls), 2)

    async def test_a_long_pause_is_kept_whole_and_told(self):
        for asked in (300.0, 3600.0):
            await self.first.store.hold(identity(ANA), 1, asked)
            for hub in (self.first, self.second):
                with self.subTest(asked=asked), self.assertRaises(BlingLimited) as caught:
                    await self.orders(hub)
                self.assertTrue(asked - 5 < caught.exception.seconds <= asked + 1, caught.exception.seconds)
        self.assertEqual(self.fake.mcp_methods, [])

    async def test_a_pause_asked_to_the_old_connection_does_not_stop_the_new_one(self):
        self.queue(0)
        answered = Barrier()

        async def mcp() -> None:
            if not answered.reached.is_set():
                await answered()

        self.before["/mcp"] = mcp
        late = asyncio.create_task(self.orders(self.second))
        await answered.reached.wait()
        self.before.clear()
        await self.again()
        refused = httpx2.Response(429, headers={"retry-after": "300"})
        with patch.object(self.fake, "mcp", lambda _: refused):
            answered.released.set()
            with self.assertRaises(BlingLimited):
                await late
        self.query("UPDATE bling_turns SET next_at = now()")
        self.assertIn('"numero": 1', await self.orders(self.first))

    async def test_a_seller_who_asks_does_not_change_the_pace_of_another_company(self):
        await self.first.store.hold(identity(FABIO), 1, 60)
        await self.connect(DAVI, B)
        self.fake.accepted_token = "token-ficticio"
        self.assertIn('"numero": 1', await self.orders(self.second, identity(DAVI, B)))


class LateAdministrativeAnswerTests(route_tests.SessionRouteTestCase):
    """D6-07 e D6-06, pelas rotas: a sessão é conferida antes de consultar e de novo antes de responder."""

    _owner = route_tests.ConnectionOwnerTests
    address, answer, task, connect = _owner.address, _owner.answer, _owner.task, _owner.connect

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.fake = storage_tests.RotatingBling()
        self.held: dict[str, Barrier] = {}

        async def handle(request: httpx2.Request) -> httpx2.Response:
            if barrier := self.held.get(request.url.path):
                await barrier()
            return self.fake.handle(request)

        self.connections.transport = httpx2.MockTransport(handle)
        self.join(ANA, B, "owner")
        self.backdate_links()
        self.ana = await self.signed_in(ANA, A)
        await self.connect(self.ana)

    async def leave_company(self) -> None:
        self.assertEqual((await self.ana.post("/sessao/empresa", empresa=str(B))).status_code, 200)

    async def sign_out(self) -> None:
        await self.ana.post("/sessao/saida")

    async def expire_session(self) -> None:
        self.age(self.ana.code, idle=31, total=31)

    async def lose_the_role(self) -> None:
        self.query("UPDATE company_memberships SET role = 'manager' WHERE user_id = %s AND company_id = %s", ANA, A)

    async def test_what_was_asked_in_another_session_is_not_shown(self):
        self.query(
            "UPDATE company_memberships SET role = 'owner' WHERE user_id = %s AND company_id = %s", HUGO, A
        )  # para Ana poder perder o perfil
        for path, blocked in (("/integracoes/bling/verificacao", "/mcp"), ("/auth/bling/disconnect", "/revoke")):
            for change in (self.leave_company, self.sign_out, self.expire_session, self.lose_the_role):
                self.query("UPDATE company_memberships SET role = 'owner' WHERE user_id = %s", ANA)
                self.backdate_links()
                self.ana = await self.signed_in(ANA, A)
                await self.connections.store.withdraw(identity(ANA))
                await self.connect(self.ana)
                barrier = self.held[blocked] = Barrier()
                asked = asyncio.create_task(self.tab(self.ana.code).post(path))
                await barrier.reached.wait()
                await change()
                self.held.clear()
                barrier.released.set()
                late = await asked
                with self.subTest(path=path, change=change.__name__):
                    self.assertIn(late.status_code, (401, 403), late.text)
                    self.assertEqual(set(late.json()), {"detail", "motivo"})

    async def test_who_left_while_waiting_asks_nothing(self):
        path = route_tests.ORDERS
        for change in (self.leave_company, self.sign_out, self.expire_session):
            self.ana = await self.signed_in(ANA, A)
            old, waited = self.tab(self.ana.code), []

            async def wait(seconds: float, change=change, waited=waited) -> None:
                if not waited:
                    waited.append(seconds)
                    await change()

            self.connections.pace.sleep = wait
            self.query("UPDATE bling_turns SET next_at = now() + interval '5 seconds'")
            if not self.value("SELECT count(*) FROM bling_turns"):
                self.query(
                    "INSERT INTO bling_turns (queue, lane, next_at) VALUES (%s, 'common', now() + '5 s')",
                    f"company:{A}",
                )
            self.fake.mcp_methods.clear()
            late = await old.get(path)
            with self.subTest(change=change.__name__):
                self.assertEqual((len(waited), self.fake.mcp_methods), (1, []))
                self.assertIn(late.status_code, (401, 403), late.text)


if __name__ == "__main__":
    unittest.main()
