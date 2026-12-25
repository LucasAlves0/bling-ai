"""De quem é um resultado e em que ordem as coisas aconteceram (D9-05 e D9-06 da auditoria)."""

import unittest
from dataclasses import replace

from access_support import BRUNO, identity
from pos_support import message
from sale_support import DONE, SEAL, sale
from session_support import ANA, FABIO, A
from test_links import DEPOSITO, NORTE
from test_offer_inbox import INBOX, UNSAID, Browser
from test_offer_results import BOTH, ResultsTestCase

from app.access import links
from app.access.links import PlaceKind
from app.offers.results import Ending


class ScopeTests(ResultsTestCase):
    """D9-05: o que a venda virou em outra unidade não é resultado desta, nem assunto de quem a gerencia."""

    def manage(self, unit) -> None:
        self.query("DELETE FROM unit_memberships WHERE user_id = %s AND company_id = %s", BRUNO, A)
        self.query("INSERT INTO unit_memberships (company_id, user_id, unit_id) VALUES (%s, %s, %s)", A, BRUNO, unit)

    async def moved(self) -> None:
        self.manage(DEPOSITO)
        found = await self.results(BRUNO)
        [entry] = found["historico"]
        self.assertEqual((found["totais"]["emitidas"], found["totais"]["vistas"]), (1, 1))  # a história continua dela
        self.assertEqual((entry["desfecho"], entry["unidade"]), ("mudou_de_unidade", "Depósito"))
        self.assertEqual((found["totais"]["comparaveis"], found["totais"]["incluidas_depois"]), (0, 0))

    async def test_a_sale_that_went_to_another_store(self):
        await self.suggested()
        await self.store(external="102", place=NORTE)
        self.bling.put(sale(501, **BOTH, store="102", status=DONE))
        await self.follow("ev-loja", **UNSAID, loja=None)
        await self.moved()

    async def test_a_store_that_went_to_another_unit(self):
        await self.suggested()
        await self.sell(501, **BOTH, status=DONE)
        link = self.value("SELECT id FROM bling_store_links WHERE ended_at IS NULL")
        await links.unlink_place(self.database, identity(ANA), PlaceKind.STORE, link)
        await self.store(external="101", place=NORTE)
        await self.moved()

    async def test_a_new_connection_keeps_what_was_already_known(self):
        await self.suggested()
        await self.sell(501, **BOTH, status=DONE)
        self.reconnect()
        self.assertEqual(await self.endings(), {"501": Ending.INCLUDED})

    async def test_only_the_computer_that_received_it_answers(self):
        tab, offer = await self.suggested()
        await self.sell(501, status=DONE)
        session, _, _ = await self.computer(FABIO, DEPOSITO)
        other = Browser(self.http, session)
        self.assertEqual((await self.inbox(other))["recentes"], [])
        self.assertEqual(await self.respond(other, offer, "ja_ofereci"), 409)
        self.assertEqual(await self.respond(tab, offer, "ja_ofereci"), 200)


class TimelineTests(ResultsTestCase):
    """D9-06: depois da sugestão quer dizer depois de alguém a ver."""

    async def test_an_item_that_came_before_the_person_looked(self):
        tab, offer = await self.suggested(seen=False)
        await self.sell(501, **BOTH)
        self.assertEqual(self.value("SELECT added_when FROM offers"), "unclear")
        await self.respond(tab, offer, "ja_ofereci")
        await self.sell(501, **BOTH, status=DONE)
        self.assertNotIn(Ending.INCLUDED, (await self.endings()).values())
        self.assertEqual((await self.results())["totais"]["comparaveis"], 0)

    async def test_an_item_that_came_before_the_page_had_it(self):
        self.seat_tab = await self.seller()
        await self.sell(501)
        await self.sell(501, **BOTH)
        self.assertEqual(self.query("SELECT added_when, delivered_at FROM offers"), [("before", None)])

    async def test_an_answer_after_the_end_is_not_a_look(self):
        tab, offer = await self.suggested(seen=False)
        await self.sell(501, status=DONE)
        self.assertEqual(await self.respond(tab, offer, "dispensada"), 200)
        totals = (await self.results())["totais"]
        self.assertEqual((totals["vistas"], totals["comparaveis"], totals["respondidas_sem_ver"]), (0, 0, 1))

    async def test_what_is_no_longer_valid_is_not_seen(self):
        tab, offer = await self.suggested(seen=False)
        self.query("UPDATE pos_orders SET items = items || %s::jsonb", '[{"produto": "32", "quantidade": "1"}]')
        await tab.post(f"{INBOX}/vistas", ids=[offer])
        self.assertIsNone(self.value("SELECT seen_at FROM offers"))

    async def test_an_unknown_item_does_not_prove_an_absence(self):
        await self.suggested()
        await self.sell(501, items=(replace(SEAL, product=None),), status=DONE)
        self.assertEqual(await self.endings(), {"501": Ending.UNKNOWN})

    async def test_an_event_still_waiting_leaves_the_end_open(self):
        await self.suggested()
        await self.sell(501, status=DONE)
        self.assertEqual(await self.endings(), {"501": Ending.MISSING})
        self.bling.put(sale(501, **BOTH, status=DONE))
        self.assertEqual(await self.send(message(501, "depois", **UNSAID)), 204)
        self.assertEqual(await self.endings(), {"501": Ending.UNKNOWN})


if __name__ == "__main__":
    unittest.main()
