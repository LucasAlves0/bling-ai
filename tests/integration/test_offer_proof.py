"""Uma sugestão só existe enquanto tudo que a sustentou ainda é verdade (D9-01 a D9-03 da auditoria)."""

import unittest
from datetime import UTC, datetime, timedelta

from access_support import identity
from offer_support import FakeStock
from pos_support import message
from sale_support import CANCELLED, sale
from session_support import ANA
from test_offer_inbox import InboxTestCase

from app.access import links
from app.access.links import PlaceKind
from app.offers import rules
from app.offers.evaluation import StockAnswer
from app.offers.settings import Mode


class WaitingTests(InboxTestCase):
    """D9-01: entre o 204 e a leitura, o que se sabe da venda pode já ser mentira."""

    async def test_an_accepted_event_hides_the_suggestion_before_any_worker(self):
        tab = await self.seller()
        await self.allow(tab)
        await self.sell()
        await self.pusher.deliver()
        push = self.transport.sent[0][1]
        self.assertEqual(len(await self.ids(tab)), 1)
        self.bling.put(sale(status=CANCELLED))
        self.assertEqual(await self.send(message(501, "cancelou", situacao={"id": 12})), 204)
        self.assertEqual(await self.ids(tab), [])
        self.assertFalse(await self.received(tab, push))
        # Esperar não é retirar: se a leitura mostrar que nada mudou, a sugestão continua.
        self.assertEqual(self.query("SELECT withdrawn_at FROM offers"), [(None,)])

    async def test_a_harmless_event_only_hides_it_for_a_moment(self):
        tab = await self.seller()
        await self.sell()
        self.assertEqual(
            await self.send(message(501, "igual", vendedor=None, loja=None, situacao=None, total=None)), 204
        )
        self.assertEqual(await self.ids(tab), [])
        await self.projection.follow(self.event("igual"))
        self.assertEqual(len(await self.ids(tab)), 1)

    async def test_nothing_is_suggested_or_sent_while_an_event_waits(self):
        tab = await self.seller()
        await self.allow(tab)

        async def cancelled():
            self.assertEqual(await self.send(message(501, "cancelou", situacao={"id": 12})), 204)
            # Como se o aviso tivesse chegado antes de a venda existir aqui: só ele prova que há o que ler.
            self.query("UPDATE pos_orders SET waiting_since = NULL")

        self.stock.before = cancelled
        await self.sell()
        self.assertEqual((self.outcomes(), self.offers()), (["venda_mudou"], []))
        self.stock.before = None
        await self.sell(502)
        self.assertEqual(await self.send(message(502, "cancelou-2", situacao={"id": 12})), 204)
        self.query("UPDATE pos_orders SET waiting_since = NULL")
        self.assertEqual(await self.pusher.deliver(), 0)
        self.assertEqual(self.states(), [("created", None)])  # espera a leitura, sem ser descartado

    async def test_an_item_without_a_code_leaves_a_doubt(self):
        tab = await self.seller()
        await self.sell()
        self.query("""UPDATE pos_orders SET items = items || '[{"produto": null, "quantidade": "1"}]'""")
        self.assertEqual(await self.ids(tab), [])


class EpochTests(InboxTestCase):
    """D9-02: o que foi avaliado em um modo, ou antes de uma pausa, não vale depois dela."""

    async def test_what_was_judged_in_silence_never_becomes_a_warning(self):
        await self.prepare(Mode.SHADOW)

        async def go_live():
            await self.turn(Mode.LIVE)

        async def off_and_on():
            await self.turn(Mode.OFF)
            await self.turn(Mode.LIVE)

        for number, change in ((501, go_live), (502, off_and_on)):
            with self.subTest(change=change.__name__):
                self.stock.before = change
                await self.sell(number)
        self.assertEqual((self.outcomes(), self.offers()), (["modo_mudou"] * 2, []))

    async def test_a_decision_asked_in_silence_is_not_taken_live(self):
        await self.prepare(Mode.SHADOW)
        self.projection = type(self.projection)(self.projection._database, self.bling)
        await self.sell()
        await self.turn(Mode.LIVE)
        self.assertEqual(await self.evaluator.catch_up(), 0)
        self.assertEqual((self.outcomes(), self.stock.asked), (["antes_do_modo"], []))

    async def test_a_pause_nobody_noticed_still_ends_it(self):
        tab = await self.seller()
        await self.sell(501)
        await rules.pause(self.database, identity(ANA), self.rule, 2, True)
        await rules.pause(self.database, identity(ANA), self.rule, 3, False)
        self.assertEqual(await self.ids(tab), [])
        self.assertEqual(self.value("SELECT withdrawal FROM offers"), "regra_mudou")
        await self.sell(502)
        await self.turn(Mode.OFF)
        await self.turn(Mode.LIVE)
        self.assertEqual(await self.ids(tab), [])

    async def test_a_pause_during_the_question_also_counts(self):
        await self.prepare()

        async def blink():
            await rules.pause(self.database, identity(ANA), self.rule, 2, True)
            await rules.pause(self.database, identity(ANA), self.rule, 3, False)

        self.stock.before = blink
        await self.sell()
        self.assertEqual((self.outcomes(), self.offers()), (["regra_mudou"], []))

    async def test_new_business_rules_end_what_the_old_ones_said(self):
        tab = await self.seller()
        await self.sell(501)
        self.publish_rules()
        self.assertEqual(await self.ids(tab), [])
        self.assertEqual(self.value("SELECT withdrawal FROM offers"), "regras_mudaram")

        async def publish():
            self.publish_rules()

        self.stock.before = publish
        await self.sell(502)
        self.assertEqual(self.outcomes()[-1], "regras_mudaram")


class OldStock(FakeStock):
    age = timedelta(minutes=5, seconds=1)

    async def available(self, place, products, deposits):
        answer = await super().available(place, products, deposits)
        return StockAnswer(answer.amounts, answer.read_at - self.age)


class StockTests(InboxTestCase):
    """D9-03: a prova do estoque é destes depósitos, desta unidade, há poucos minutos."""

    async def test_a_deposit_that_changed_meanwhile_proves_nothing(self):
        tab = await self.seller()

        async def unlink():
            await links.unlink_place(self.database, identity(ANA), PlaceKind.DEPOSIT, self.deposit)

        self.stock.before = unlink
        await self.sell(501)
        self.assertEqual((self.outcomes(), self.offers()), (["estoque_mudou"], []))
        self.stock.before = None
        self.deposit = await self.store(external="10", kind=PlaceKind.DEPOSIT)
        await self.sell(502)
        self.assertEqual(len(await self.ids(tab)), 1)
        await self.store(external="11", kind=PlaceKind.DEPOSIT)  # a unidade ganhou outro, que ninguém consultou
        self.assertEqual(await self.ids(tab), [])
        self.assertEqual(self.value("SELECT withdrawal FROM offers"), "estoque_mudou")

    async def test_an_old_answer_is_no_answer(self):
        await self.prepare()
        self.evaluator = self.new_evaluator(live=True, stock=OldStock())
        self.projection = type(self.projection)(self.projection._database, self.bling, self.evaluator.judge)
        await self.sell()
        self.assertEqual((self.outcomes(), self.offers()), (["estoque_antigo"], []))

    async def test_the_suggestion_lasts_no_longer_than_its_proof(self):
        await self.prepare(Mode.LIVE)
        await self.sell()
        proof, ends = self.query(
            "SELECT d.stock_at, o.expires_at FROM offers o JOIN offer_decisions d ON d.id = o.decision_id"
        )[0]
        self.assertEqual(ends - proof, timedelta(minutes=5))
        self.assertLess(proof, datetime.now(UTC) + timedelta(seconds=5))


if __name__ == "__main__":
    unittest.main()
