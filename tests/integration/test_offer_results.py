"""O que a pessoa respondeu e como a venda terminou, com o banco real e os avisos na ordem em que chegariam."""

import asyncio
import unittest
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from access_support import BRUNO, DAVI, HUGO, identity
from pos_support import message
from sale_support import CANCELLED, DONE, PUMP, SEAL, sale
from session_support import ANA, FABIO, A, B
from test_links import NORTE, SUL
from test_offer_inbox import INBOX, UNSAID, InboxTestCase

from app.access.permissions import AccessDenied
from app.offers.results import Ending, read_results
from app.offers.settings import Mode

BOTH = {"items": (PUMP, SEAL), "total": Decimal("170.5")}
WEEK = timedelta(days=7)


class ResultsTestCase(InboxTestCase):
    async def sell(self, order: int = 501, **changes) -> None:
        await super().sell(order, **{"number": str(order)} | changes)

    async def suggested(self, number: int = 501, seen: bool = True) -> tuple:
        """Fábio recebe uma sugestão e a vê."""
        tab = getattr(self, "seat_tab", None) or await self.seller()
        self.seat_tab = tab
        await self.sell(number)
        [offer, *_] = await self.ids(tab)
        if seen:
            await tab.post(f"{INBOX}/vistas", ids=[offer])
        return tab, offer

    async def respond(self, tab, offer, answer: str) -> int:
        return (await tab.post(f"{INBOX}/{offer}/resposta", resposta=answer)).status_code

    async def results(self, person=ANA, company=A) -> dict:
        answer = await (await self.tab(person, company)).get(f"{INBOX}/resultados?dias=7")
        self.assertEqual(answer.status_code, 200, answer.text)
        return answer.json()

    async def endings(self) -> dict[str, Ending]:
        found = await read_results(self.database, identity(ANA), WEEK)
        return {one.order: one.ending for one in found.entries}

    def answers(self) -> list[tuple]:
        return self.query("SELECT kind, sale_revision FROM offer_answers ORDER BY id")


class AnswerTests(ResultsTestCase):
    async def test_once_no_matter_how_many_clicks(self):
        tab, offer = await self.suggested()
        done = await asyncio.gather(*(self.respond(tab, offer, "ja_ofereci") for _ in range(4)))
        self.assertEqual((done, self.answers()), ([200] * 4, [("offered", 1)]))
        # Ela sai da caixa, e ainda pode ser completada uma vez.
        view = await self.inbox(tab)
        self.assertEqual(view["sugestoes"], [])
        self.assertEqual([(one["id"], one["oferecida"]) for one in view["recentes"]], [(offer, True)])
        self.assertEqual(await self.respond(tab, offer, "incompativel"), 200)
        self.assertEqual(await self.respond(tab, offer, "incompativel"), 200)
        for other in ("dispensada", "ja_ofereci"):
            self.assertEqual(await self.respond(tab, offer, other), 200 if other == "ja_ofereci" else 409)
        self.assertEqual([kind for kind, _ in self.answers()], ["offered", "incompatible"])
        self.assertEqual((await self.inbox(tab))["recentes"], [])

    async def test_a_refused_one_never_comes_back(self):
        tab = self.seat_tab = await self.seller()
        await self.allow(tab)
        await self.sell()
        [offer] = await self.ids(tab)
        self.assertEqual(await self.respond(tab, offer, "dispensada"), 200)
        self.assertEqual(await self.respond(tab, offer, "ja_ofereci"), 409)
        await self.pusher.deliver()  # o aviso que esperava não sai
        self.assertEqual((self.transport.sent, self.states()), ([], [("withdrawn", "respondida")]))
        for _ in range(2):  # nem outro aviso da mesma venda, nem outra tentativa
            await self.sell()
            await self.evaluator.catch_up()
        self.assertEqual((await self.ids(tab), len(self.offers())), ([], 1))
        self.assertEqual(self.outcomes()[-1], "ja_sugerida")

    async def test_only_who_received_it_and_for_a_while(self):
        tab, offer = await self.suggested()
        for other in (await self.tab(BRUNO), await self.tab(ANA), await self.tab(FABIO), await self.tab(FABIO, B)):
            self.assertEqual(await self.respond(other, offer, "ja_ofereci"), 409)
        self.assertEqual(await self.respond(tab, uuid.uuid4(), "ja_ofereci"), 409)
        self.assertEqual((await tab.post(f"{INBOX}/{offer}/resposta", resposta="vendida")).status_code, 422)
        self.query("UPDATE offers SET created_at = created_at - interval '5 hours'")
        self.assertEqual(await self.respond(tab, offer, "ja_ofereci"), 409)
        self.assertEqual(self.answers(), [])
        self.assertEqual((await self.inbox(tab))["recentes"], [])

    async def test_the_sale_may_move_first(self):
        tab, offer = await self.suggested()
        await self.sell(**BOTH)
        self.assertEqual(await self.ids(tab), [])
        [recent] = (await self.inbox(tab))["recentes"]
        self.assertEqual((recent["id"], recent["oferecida"]), (offer, False))
        self.assertEqual(await self.respond(tab, offer, "ja_ofereci"), 200)
        self.assertEqual(self.answers(), [("offered", 2)])  # e fica guardado como a venda estava


class SaleTests(ResultsTestCase):
    async def test_every_way_a_sale_can_end(self):
        """Cada venda conta uma história, na ordem em que o Bling a contaria."""
        stories = {
            Ending.INCLUDED: [BOTH, BOTH | {"status": DONE}],
            Ending.REMOVED: [BOTH, {}, {"status": DONE}],
            Ending.MISSING: [{"status": DONE}],
            Ending.CANCELLED: [BOTH, BOTH | {"status": CANCELLED}],
            Ending.OTHER_SELLER: [BOTH | {"seller": "8", "status": DONE}],
            Ending.PENDING: [BOTH],
        }
        for number, story in enumerate(stories.values(), 601):
            await self.suggested(number)
            for changes in story:
                await self.sell(number, **changes)
        found = await self.endings()
        self.assertEqual(list(found.values())[::-1], list(stories))
        # Finalizada e depois cancelada: a conta acompanha a venda.
        await self.sell(601, **BOTH, status=CANCELLED)
        self.assertEqual((await self.endings())["601"], Ending.CANCELLED)

    async def test_what_was_there_before_never_counts(self):
        tab = self.seat_tab = await self.seller()
        # O aviso conta que Y entrou antes de a sugestão existir, mas só chega depois.
        await self.sell(601)
        [offer] = await self.ids(tab)
        await tab.post(f"{INBOX}/vistas", ids=[offer])
        self.bling.put(sale(601, **BOTH, status=DONE))
        self.assertEqual(await self.send(message(601, "ev-antigo", ago=60, **UNSAID)), 204)
        await self.projection.follow(self.event("ev-antigo"))
        self.assertEqual(list((await self.endings()).values()), [Ending.ALREADY])

    async def test_a_late_check_does_not_invent_the_moment(self):
        await self.suggested()
        # Nenhum aviso contou: a conferência periódica achou a peça, e não se sabe quando ela entrou.
        self.bling.put(sale(501, **BOTH, status=DONE))
        self.query("UPDATE pos_orders SET due_at = now()")
        self.assertEqual(await self.projection.check_due(), 1)
        self.assertEqual(list((await self.endings()).values()), [Ending.UNCLEAR])
        # Avisos dos dois lados, lidos juntos: também não.
        await self.suggested(502)
        self.bling.put(sale(502, **BOTH, status=DONE))
        for name, ago in (("ev-a", 120), ("ev-b", 0)):
            self.assertEqual(await self.send(message(502, name, ago=ago, **UNSAID)), 204)
        await self.projection.follow(self.event("ev-b"))
        self.assertEqual(self.query("SELECT added_when FROM offers ORDER BY id"), [("unclear",)] * 2)

    async def test_nobody_will_confirm_a_sale_left_behind(self):
        await self.suggested()
        self.assertEqual(list((await self.endings()).values()), [Ending.PENDING])
        past = datetime.now(UTC) - timedelta(days=3)
        self.query("UPDATE pos_orders SET last_event_at = %s, created_at = %s", past, past)
        self.assertEqual(list((await self.endings()).values()), [Ending.UNKNOWN])


class ManagerTests(ResultsTestCase):
    async def test_the_numbers_say_what_they_count(self):
        tab, first = await self.suggested(601)
        await self.respond(tab, first, "ja_ofereci")
        await self.sell(601, **BOTH)
        await self.sell(601, **BOTH, status=DONE)
        _, second = await self.suggested(602)
        await self.respond(tab, second, "ja_ofereci")
        await self.respond(tab, second, "incompativel")
        await self.sell(602, status=DONE)
        await self.suggested(603, seen=False)
        self.stock.amounts = {"32": Decimal(0)}
        await self.sell(604)  # havia uma oportunidade, e faltou estoque
        await self.sell(605, items=(SEAL,))  # aqui, não
        found = await self.results()
        totals = found["totais"]
        self.assertEqual((found["oportunidades"], found["em_silencio"], found["incompleto"]), (4, 0, False))
        self.assertEqual([totals[one] for one in ("emitidas", "entregues", "vistas")], [3, 3, 2])
        self.assertEqual(totals["respostas"], {"ja_ofereci": 2, "dispensada": 0, "incompativel": 1})
        self.assertEqual((totals["incluidas_depois"], totals["comparaveis"], totals["sem_resposta"]), (1, 2, 0))
        self.assertEqual(sum(totals["vendas"].values()), 2)
        self.assertEqual([(one["titulo"], one["totais"]) for one in found["regras"]], [("Bomba com retentor", totals)])
        self.assertEqual(
            [one["desfecho"] for one in found["historico"]], ["em_andamento", "nao_incluida", "incluida_depois"]
        )
        self.assertEqual(found["historico"][1]["respostas"], ["ja_ofereci", "incompativel"])
        # Uma incompatibilidade é um recado para rever a regra. Ela não muda sozinha.
        self.assertIsNone(self.value("SELECT ended_at FROM offer_rule_versions WHERE published_at IS NOT NULL"))

    async def test_each_one_sees_only_what_they_run(self):
        await self.suggested()
        self.assertEqual((await self.results(HUGO))["totais"]["emitidas"], 1)
        # O gerente vê as unidades dele, sem as oportunidades da empresa toda.
        for unit, count in ((NORTE, 0), (None, 1)):
            self.move(BRUNO, unit or self.value("SELECT unit_id FROM offers"))
            found = await self.results(BRUNO)
            self.assertEqual((found["totais"]["emitidas"], found["oportunidades"]), (count, None))
        self.assertEqual((await self.results(DAVI, B))["totais"]["emitidas"], 0)
        refused = await self.seat_tab.get(f"{INBOX}/resultados")
        self.assertEqual(refused.status_code, 403)
        with self.assertRaises(AccessDenied):
            await read_results(self.database, identity(FABIO), WEEK)
        for role in ("bling_ai_api", "bling_ai_worker"):
            self.assertFalse(self.value("SELECT has_table_privilege(%s, 'offer_answers', 'SELECT')", role))

    def move(self, person, unit) -> None:
        self.query("DELETE FROM unit_memberships WHERE user_id = %s AND company_id = %s", person, A)
        self.query("INSERT INTO unit_memberships (company_id, user_id, unit_id) VALUES (%s, %s, %s)", A, person, unit)

    async def test_two_companies_with_the_same_codes(self):
        await self.suggested()
        await self.store(place=SUL, actor=DAVI, company=B)
        theirs = await self.source(DAVI, B, "conta-b", "segredo-ficticio-da-outra-conta")
        self.publish_rules(B, DAVI)
        # A mesma venda 501, em outra conta, termina com as duas peças.
        self.bling.put(sale(501, **BOTH, status=DONE), company=B)
        await self.follow("ev-b", source=theirs, secret="segredo-ficticio-da-outra-conta", account="conta-b", **UNSAID)
        self.assertEqual(
            self.query("SELECT company_id, stage FROM pos_orders ORDER BY stage"), [(B, "finished"), (A, "open")]
        )
        self.assertEqual(self.query("SELECT added_when FROM offers"), [(None,)])
        self.assertEqual((await self.results(DAVI, B))["historico"], [])

    async def test_an_opportunity_is_a_sale_and_not_an_event(self):
        await self.seller()
        self.stock.amounts = {"32": Decimal(0)}
        for name in ("ev-a", "ev-b", "ev-c"):  # três avisos da mesma venda, com uma decisão para cada um
            await self.follow(name, 501)
        self.assertEqual(self.value("SELECT count(*) FROM offer_decisions WHERE outcome = 'nenhuma_regra'"), 3)
        self.assertEqual((await self.results())["oportunidades"], 1)

    async def test_silence_is_counted_apart(self):
        await self.suggested()
        await self.turn(Mode.SHADOW)
        await self.sell(502)
        found = await self.results()
        self.assertEqual((found["em_silencio"], found["totais"]["emitidas"], found["oportunidades"]), (1, 1, 2))


if __name__ == "__main__":
    unittest.main()
