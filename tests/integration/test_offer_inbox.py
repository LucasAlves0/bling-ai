"""A caixa de sugestões e os avisos do navegador, com o banco real: quem vê, até quando, e o que nunca é enviado."""

import asyncio
import base64
import unittest
import uuid
from dataclasses import replace
from decimal import Decimal
from unittest.mock import patch

from access_support import BRUNO, identity
from cryptography.fernet import Fernet
from offer_support import OfferTestCase
from push_support import PUSH, FakeChrome, FakeTransport
from sale_support import DONE, PUMP, SEAL, sale
from session_support import ANA, FABIO, SETTINGS, A, B
from test_links import DEPOSITO
from test_session_routes import Browser

from app.access import computers
from app.config import PosSettings, WorkerDatabase
from app.integrations.secrets import ConnectionKeys
from app.offers import rules
from app.offers.push import Answer, OfferPusher, Outcome
from app.offers.settings import Mode
from app.pos.projection import Projection

INBOX = "/sugestoes"
DEVICE = "/sugestoes/navegador"
UNSAID = dict.fromkeys(("vendedor", "situacao", "total"))  # o aviso não diz, e a leitura do Bling decide


class InboxTestCase(OfferTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.transport = FakeTransport()
        self.serve(**PUSH)
        self.pusher = self.new_pusher()
        self.evaluator = self.new_evaluator(live=True)
        self.projection = Projection(self.open(WorkerDatabase), self.bling, self.evaluator.judge)

    def serve(self, **options) -> None:
        changed = patch.object(self.app.state, "pos", PosSettings(_env_file=None, **options))
        changed.start()
        self.addCleanup(changed.stop)

    def new_pusher(self, keys=None) -> OfferPusher:
        return OfferPusher(self.open(WorkerDatabase), SETTINGS, keys or self.keys, self.transport, live=True)

    async def seller(self) -> Browser:
        """Fábio, no computador autorizado."""
        session, self.token, self.seat_id = await self.prepare(Mode.LIVE)
        return Browser(self.http, session)

    async def inbox(self, tab: Browser) -> dict:
        answer = await tab.get(INBOX)
        self.assertEqual(answer.status_code, 200, answer.text)
        return answer.json()

    async def ids(self, tab: Browser) -> list[str]:
        return [one["id"] for one in (await self.inbox(tab))["sugestoes"]]

    async def sell(self, order: int = 501, **changes) -> None:
        self.bling.put(sale(order, **changes))
        await self.follow(f"ev-{order}-{uuid.uuid4().hex[:6]}", order, **UNSAID)

    def states(self) -> list[tuple[str, str | None]]:
        return self.query("SELECT state, failure FROM offer_pushes ORDER BY id")

    async def allow(self, tab: Browser, chrome: FakeChrome | None = None) -> FakeChrome:
        chrome = chrome or FakeChrome()
        answer = await tab.post(DEVICE, **chrome.subscription)
        self.assertEqual(answer.status_code, 200, answer.text)
        return chrome

    async def received(self, tab: Browser, push: str) -> bool:
        return (await tab.post(f"{DEVICE}/{push}/recebimento")).json()["mostrar"]


class InboxTests(InboxTestCase):
    async def test_the_person_sees_it_only_where_it_was_meant_to_be(self):
        tab = await self.seller()
        view = await self.inbox(tab)
        self.assertEqual((view["modo"], view["computador_autorizado"], view["sugestoes"]), ("live", True, []))
        await self.sell()
        [offer] = (await self.inbox(tab))["sugestoes"]
        self.assertEqual((offer["levou"]["descricao"], offer["sugerido"]["codigo"]), ("Bomba fictícia", "RET-1"))
        self.assertEqual((offer["unidade"], Decimal(offer["disponivel"]), offer["vista_em"]), ("Depósito", 5, None))
        # A mesma pessoa em outro lugar, outra pessoa e outra empresa não veem nada.
        elsewhere = await self.tab(FABIO)
        view = await self.inbox(elsewhere)
        self.assertEqual((view["computador_autorizado"], view["sugestoes"]), (False, []))
        for person, company in ((ANA, A), (BRUNO, A), (FABIO, B)):
            self.assertEqual(await self.ids(await self.tab(person, company)), [])
        # Chegar não é ser vista, e só quem a recebeu pode dizer que viu.
        seen = "SELECT delivered_at IS NOT NULL, seen_at IS NOT NULL FROM offers"
        self.assertEqual(self.query(seen), [(True, False)])
        await elsewhere.post(f"{INBOX}/vistas", ids=[offer["id"]])
        self.assertEqual(self.query(seen), [(True, False)])
        await tab.post(f"{INBOX}/vistas", ids=[offer["id"], str(uuid.uuid4())])
        first = self.value("SELECT seen_at FROM offers")
        await tab.post(f"{INBOX}/vistas", ids=[offer["id"]])
        self.assertEqual((self.value("SELECT seen_at FROM offers"), await self.ids(tab)), (first, [offer["id"]]))

    async def test_what_changed_takes_it_away_for_good(self):
        tab = await self.seller()
        changes = {
            "venda_nao_aberta": lambda n: self.sell(n, status=DONE),
            "produto_y_ja_incluido": lambda n: self.sell(n, items=(PUMP, SEAL), total=Decimal("170.5")),
            "sem_o_produto_x": lambda n: self.sell(n, items=(replace(SEAL, product="40"),)),
        }
        for number, (reason, change) in enumerate(changes.items(), 601):
            with self.subTest(reason=reason):
                await self.sell(number)
                self.assertEqual(len(await self.ids(tab)), 1)
                await change(number)
                self.assertEqual(await self.ids(tab), [])
                self.assertEqual(self.value("SELECT withdrawal FROM offers ORDER BY id DESC LIMIT 1"), reason)
                await self.sell(number)  # a venda volta ao que era, e a sugestão, não
                self.assertEqual(await self.ids(tab), [])
        await self.sell(701)
        await rules.pause(self.database, identity(ANA), self.rule, 2, True)
        self.assertEqual(await self.ids(tab), [])
        await rules.pause(self.database, identity(ANA), self.rule, 3, False)
        self.assertEqual(await self.ids(tab), [])
        await self.sell(702)
        self.assertEqual(len(await self.ids(tab)), 1)
        await self.turn(Mode.SHADOW)
        self.assertEqual(await self.ids(tab), [])

    async def test_time_the_server_and_the_computer_also_decide(self):
        tab = await self.seller()
        await self.sell()
        self.assertEqual(len(await self.ids(tab)), 1)
        self.serve(events=True)  # a chave do servidor foi desligada
        view = await self.inbox(tab)
        self.assertEqual((view["avisos_liberados"], view["sugestoes"]), (False, []))
        self.serve(**PUSH)
        self.assertEqual(len(await self.ids(tab)), 1)
        # Dois computadores com a pessoa dentro: não se sabe onde ela está, e nada é mostrado até sobrar um.
        _, _, other = await self.computer()
        self.assertEqual(await self.ids(tab), [])
        await computers.remove_computer(self.database, identity(ANA), other)
        self.assertEqual(len(await self.ids(tab)), 1)
        self.query("UPDATE offers SET expires_at = now()")
        self.assertEqual(await self.ids(tab), [])
        self.assertEqual((await tab.post(f"{INBOX}/vistas", ids=[str(uuid.uuid4())])).status_code, 200)
        self.assertEqual(self.query("SELECT seen_at FROM offers"), [(None,)])

    async def test_who_pauses_receives_nothing_until_coming_back(self):
        tab = await self.seller()
        self.assertEqual((await tab.post(f"{INBOX}/pausa", pausada=True)).status_code, 200)
        self.assertTrue((await self.inbox(tab))["pausada"])
        await self.sell()
        self.assertEqual((self.outcomes(), self.offers()), (["pessoa_pausou"], []))
        await tab.post(f"{INBOX}/pausa", pausada=False)
        await self.sell(502)
        self.assertEqual(len(await self.ids(tab)), 1)
        await tab.post(f"{INBOX}/pausa", pausada=True)
        self.assertEqual(await self.ids(tab), [])

    async def test_leaving_closes_the_inbox(self):
        tab = await self.seller()
        await self.sell()
        code = tab.code
        await tab.post("/sessao/saida")
        self.assertEqual((await Browser(self.http, code).get(INBOX)).status_code, 401)
        # Voltar ao mesmo computador, sem se apresentar, não basta; apresentado, a sugestão ainda vale.
        again = await self.enter(FABIO, A)
        self.assertEqual(await self.ids(Browser(self.http, again)), [])
        await self.present(again, self.token)
        self.assertEqual(len(await self.ids(Browser(self.http, again))), 1)


class PushTests(InboxTestCase):
    async def test_once_with_nothing_inside_and_each_stage_apart(self):
        tab = await self.seller()
        chrome = await self.allow(tab)
        self.assertTrue((await self.inbox(tab))["navegador"]["ligados"])
        await self.sell()
        await asyncio.gather(*(self.new_pusher().deliver() for _ in range(4)))
        [(address, push, seconds)] = self.transport.sent
        self.assertEqual((address, self.states()), (chrome.endpoint, [("accepted", None)]))
        self.assertTrue(200 < seconds <= 300)  # o que resta da prova do estoque
        self.assertEqual(self.query("SELECT delivered_at, seen_at FROM offers"), [(None, None)])
        # Outra pessoa, a mesma em outro lugar, e só então quem devia receber.
        for other in (await self.tab(BRUNO), await self.tab(FABIO)):
            self.assertFalse(await self.received(other, push))
        self.assertEqual(self.states(), [("accepted", None)])
        self.assertTrue(await self.received(tab, push))
        self.assertEqual(self.states(), [("received", None)])
        self.assertIsNone(self.value("SELECT seen_at FROM offers"))
        await tab.post(f"{INBOX}/vistas", ids=await self.ids(tab))
        self.assertFalse(await self.received(tab, push))  # já viu na página
        self.assertFalse(await self.received(tab, str(uuid.uuid4())))
        # O endereço do navegador não fica à vista em lugar nenhum.
        [(sealed, digest)] = self.query("SELECT sealed, endpoint_hash FROM push_subscriptions")
        # O texto cifrado é aleatório, e três letras aparecem nele por acaso. O endereço inteiro, não.
        kept = bytes(sealed) + base64.urlsafe_b64decode(bytes(sealed)) + bytes(digest)
        self.assertNotIn(b"fcm.googleapis.com", kept)

    async def test_what_is_no_longer_true_is_not_sent_or_shown(self):
        tab = await self.seller()
        await self.allow(tab)
        await self.sell()
        await self.sell(status=DONE)
        await self.pusher.deliver()
        self.assertEqual((self.transport.sent, self.states()), ([], [("withdrawn", "venda_nao_aberta")]))
        # Mudou depois do envio: o navegador pergunta, e a resposta é não.
        await self.sell(502)
        await self.pusher.deliver()
        await rules.pause(self.database, identity(ANA), self.rule, 2, True)
        self.assertFalse(await self.received(tab, self.transport.sent[-1][1]))
        # A venda está sendo lida de novo: o aviso espera, e não é gasto.
        await rules.pause(self.database, identity(ANA), self.rule, 3, False)
        self.quiet()
        await self.sell(503)
        self.query("UPDATE pos_orders SET waiting_since = now() WHERE order_ref = '503'")
        self.assertEqual(await self.pusher.deliver(), 0)
        self.assertEqual(self.states()[-1], ("created", None))
        self.query("UPDATE offers SET expires_at = now()")
        await self.pusher.deliver()
        self.assertEqual((self.states()[-1], len(self.transport.sent)), (("expired", None), 1))

    def quiet(self) -> None:
        """Como se o último aviso tivesse saído há mais tempo."""
        self.query("UPDATE offer_pushes SET sent_at = sent_at - interval '2 minutes', claimed_at = NULL")

    async def test_a_failure_is_retried_a_little_and_never_twice_at_once(self):
        tab = await self.seller()
        await self.allow(tab)
        await self.sell()
        self.transport.answers = [Answer(Outcome.RETRY, "servico_ocupado")] * 3
        await self.pusher.deliver()
        self.assertEqual(self.states(), [("created", "servico_ocupado")])
        self.assertEqual(await self.pusher.deliver(), 0)  # ainda não é hora
        for _ in range(3):
            self.query("UPDATE offer_pushes SET claimed_at = claimed_at - interval '20 seconds'")
            await self.pusher.deliver()
        self.assertEqual((self.states(), len(self.transport.sent)), ([("failed", "servico_ocupado")], 3))

    async def test_a_browser_that_is_gone_is_forgotten(self):
        tab = await self.seller()
        await self.allow(tab)
        await self.sell()
        self.transport.answers = [Answer(Outcome.GONE, "inscricao_encerrada")]
        await self.pusher.deliver()
        self.assertEqual(self.states(), [("failed", "inscricao_encerrada")])
        ended = "SELECT end_reason, sealed FROM push_subscriptions ORDER BY created_at"
        self.assertEqual(self.query(ended), [("gone", None)])
        self.assertFalse((await self.inbox(tab))["navegador"]["ligados"])
        # Sem a chave que abre o endereço, ele também não serve mais.
        await self.allow(tab)
        self.quiet()
        await self.sell(502)
        with self.assertLogs("uvicorn.error", "ERROR"):
            await self.new_pusher(ConnectionKeys({1: Fernet(Fernet.generate_key())})).deliver()
        self.assertEqual(self.query(ended)[-1], ("unreadable", None))
        self.assertEqual(len(self.transport.sent), 1)

    async def test_a_browser_warns_one_person_and_coming_back_needs_asking_again(self):
        tab = await self.seller()
        chrome = await self.allow(tab)
        # Outra pessoa liga os avisos no mesmo navegador.
        session, _, _ = await self.computer(BRUNO, await self.unit_of_bruno())
        await self.allow(Browser(self.http, session), chrome)
        self.assertFalse((await self.inbox(tab))["navegador"]["ligados"])
        await self.sell()
        await self.pusher.deliver()
        self.assertEqual((self.transport.sent, self.states()), ([], []))
        # O computador retirado leva junto a inscrição. Autorizado de novo, os avisos continuam desligados.
        await self.allow(tab, FakeChrome("navegador-2"))
        await computers.remove_computer(self.database, identity(ANA), self.seat_id)
        reasons = "SELECT end_reason FROM push_subscriptions WHERE user_id = %s ORDER BY created_at"
        self.assertEqual(self.query(reasons, FABIO), [("replaced",), ("computer_ended",)])
        session, _, _ = await self.computer(FABIO, DEPOSITO)
        view = await self.inbox(Browser(self.http, session))
        self.assertEqual((view["computador_autorizado"], view["navegador"]["ligados"]), (True, False))

    async def unit_of_bruno(self):
        return self.value("SELECT unit_id FROM unit_memberships WHERE user_id = %s AND company_id = %s", BRUNO, A)

    async def test_turning_off_cancels_what_was_waiting(self):
        tab = await self.seller()
        await self.allow(tab)
        await self.sell()
        self.assertEqual((await tab.post(f"{DEVICE}/desligamento")).status_code, 200)
        await self.pusher.deliver()
        self.assertEqual((self.transport.sent, self.states()), ([], [("unsubscribed", None)]))
        self.assertEqual(len(await self.ids(tab)), 1)  # a caixa continua

    async def test_a_person_is_not_rung_all_the_time(self):
        tab = await self.seller()
        await self.allow(tab)
        for number in (501, 502, 503):
            await self.sell(number)
            await self.pusher.deliver()
        self.assertEqual([state for state, _ in self.states()], ["accepted", "skipped", "skipped"])
        self.assertEqual(len(await self.ids(tab)), 3)

    async def test_it_needs_the_server_the_computer_and_a_real_browser(self):
        tab = await self.seller()
        chrome = FakeChrome().subscription
        self.assertEqual((await (await self.tab(FABIO)).post(DEVICE, **chrome)).status_code, 422)
        self.assertEqual((await tab.post(DEVICE, **(chrome | {"endereco": "https://127.0.0.1/x"}))).status_code, 422)
        self.serve(events=True, offers=True)
        self.assertEqual((await tab.post(DEVICE, **chrome)).status_code, 409)
        view = (await self.inbox(tab))["navegador"]
        self.assertEqual(view, {"liberados": False, "chave": None, "ligados": False})
        self.assertEqual(self.query("SELECT 1 FROM push_subscriptions"), [])
        self.assertEqual(await OfferPusher(self.database, SETTINGS, self.keys, None).deliver(), 0)

    async def test_the_suggestion_leaves_with_the_decision(self):
        tab = await self.seller()
        await self.allow(tab)
        self.evaluator._pusher = self.pusher
        await self.sell()
        self.assertEqual((len(self.transport.sent), self.states()), (1, [("accepted", None)]))

    async def test_no_role_reads_the_tables(self):
        for role in ("bling_ai_api", "bling_ai_worker"):
            for table in ("offer_preferences", "push_subscriptions", "offer_pushes"):
                self.assertFalse(self.value("SELECT has_table_privilege(%s, %s, 'SELECT')", role, table))


if __name__ == "__main__":
    unittest.main()
