"""O painel pelas rotas, com o banco real: quem vê o quê, o que entra nas somas e o que cada número admite não saber."""

import unittest
from decimal import Decimal

from access_support import BRUNO, DAVI, ELISA, HUGO
from sale_support import CANCELLED, DONE, OPEN, STRANGE, sale
from session_support import ANA, FABIO, A, B
from test_links import DEPOSITO, NORTE, SUL
from test_offer_results import ResultsTestCase
from test_operations import OperationsTestCase

from app.insights.overview import Nature


async def overview(case, person=ANA, company=A, query="") -> dict:
    answer = await (await case.tab(person, company)).get(f"/painel/visao?dias=7{query}")
    case.assertEqual(answer.status_code, 200, answer.text)
    return answer.json()


def values(view: dict) -> dict[str, tuple]:
    return {one["id"]: (one["valor"] and Decimal(one["valor"]), one["natureza"]) for one in view["indicadores"]}


class OverviewTests(OperationsTestCase):
    async def test_the_sums_say_what_they_leave_out(self):
        await self.link_everything()
        for order, total in ((1, Decimal("0.10")), (2, Decimal("0.20")), (3, None)):
            self.bling.put(sale(order, status=DONE, total=total))
            await self.follow(f"ev-{order}", order, situacao={"id": int(DONE)}, total=total and float(total))
        await self.sell(4, status=CANCELLED)
        await self.sell(5, status=OPEN)
        await self.sell(6, status=STRANGE)
        await self.follow("sem-resposta", 777)  # o Bling não encontra
        found = values(view := await overview(self))
        self.assertEqual(found["finalizadas"][0], 3)
        self.assertEqual(found["total"], (Decimal("0.30"), "incompleto"))
        self.assertEqual(found["ticket_medio"][0], Decimal("0.15"))
        self.assertEqual((found["canceladas"][0], found["abertas"][0]), (1, 1))
        self.assertEqual(found["sem_confirmacao"], (2, "inconclusivo"))
        reasons = {one["id"]: one["motivo"] for one in view["indicadores"]}
        self.assertIn("1 sem valor informado", reasons["total"])
        self.assertTrue(any("sem confirmação" in gap for gap in view["falta"]), view["falta"])
        self.assertEqual(self.bling.listings, [])  # abrir o painel não consulta o Bling

    async def test_nothing_is_not_zero(self):
        found = values(await overview(self))
        self.assertEqual(found["ticket_medio"], (None, "inconclusivo"))
        self.assertEqual(found["incluidas_depois"], (None, "inconclusivo"))
        self.assertEqual(found["finalizadas"][0], 0)

    async def test_a_whole_period_is_a_fact_and_a_change_of_state_moves_the_sale(self):
        self.query("UPDATE bling_connections SET connected_at = now() - interval '40 days'")
        await self.link_everything()
        await self.sell(1, status=DONE)
        await self.projection.find_missing(self.projection._database)
        view = await overview(self)
        self.assertEqual(view["falta"], [])
        self.assertEqual({one["natureza"] for one in view["indicadores"][:4]}, {Nature.FACT})
        self.query("UPDATE pos_companies SET covered_at = now() - interval '3 hours'")
        self.assertIn("não terminou", (await overview(self))["falta"][0])
        self.bling.put(sale(1, status=CANCELLED))  # finalizada, e depois cancelada no Bling
        await self.follow("ev-depois", 1, situacao={"id": int(CANCELLED)})
        found = values(await overview(self))
        self.assertEqual((found["finalizadas"][0], found["canceladas"][0]), (0, 1))

    async def test_each_person_sees_only_what_they_reach(self):
        await self.link_everything()
        await self.store("101", SUL, DAVI, B)
        await self.person(ELISA, "7", actor=DAVI, company=B)
        await self.sell(1, status=DONE)  # Fábio, no Depósito
        await self.sell(2, store="102", seller="8", status=DONE)  # Bruno, no Norte
        await self.sell(3, store="999", seller=None, status=DONE)  # loja que ninguém ligou
        for person, company, count, units in (
            (ANA, A, 3, 3),
            (HUGO, A, 3, 3),
            (BRUNO, A, 1, 1),
            (DAVI, B, 0, 0),  # os mesmos códigos, na outra empresa
            (FABIO, B, 0, 0),
        ):
            with self.subTest(person=person, company=company):
                view = await overview(self, person, company)
                self.assertEqual((values(view)["finalizadas"][0], len(view["unidades"])), (count, units))
        self.assertEqual((await (await self.tab(FABIO)).get("/painel/visao")).status_code, 403)  # vendedor
        for wrong in ("dias=0", "dias=2", "dias=31", "unidade=1"):
            self.assertEqual((await (await self.tab(ANA)).get(f"/painel/visao?{wrong}")).status_code, 422)

    async def test_a_filter_chooses_and_never_reaches_further(self):
        await self.link_everything()
        await self.sell(1, status=DONE)
        await self.sell(2, store="102", seller="8", status=DONE)
        view = await overview(self, query=f"&unidade={NORTE}")
        self.assertEqual((values(view)["finalizadas"][0], [one["nome"] for one in view["unidades"]]), (1, ["Norte"]))
        self.assertEqual(len(view["filtro_unidades"]), 2)  # dá para trocar sem limpar
        view = await overview(self, query=f"&vendedor={FABIO}&unidade={NORTE}")
        self.assertEqual(values(view)["finalizadas"][0], 0)
        view = await overview(self, BRUNO, query=f"&unidade={DEPOSITO}")
        self.assertEqual((values(view)["finalizadas"][0], view["unidades"]), (0, []))
        self.assertEqual([one["nome"] for one in view["filtro_unidades"]], ["Norte"])

    async def test_a_new_connection_starts_the_history_again(self):
        await self.link_everything()
        await self.sell(1, status=DONE)
        self.reconnect()
        view = await overview(self)
        self.assertEqual(values(view)["finalizadas"][0], 0)
        self.assertTrue(any("antes da conexão atual" in gap for gap in view["falta"]))


class OfferTests(ResultsTestCase):
    async def test_a_suggestion_is_counted_once_and_few_prove_nothing(self):
        await self.suggested()
        view = await overview(self)
        found = {one["id"]: one for one in view["indicadores"]}
        self.assertEqual((found["sugestoes_vistas"]["valor"], found["sugestoes_vistas"]["de"]), ("1", 1))
        self.assertEqual(found["incluidas_depois"]["natureza"], "inconclusivo")
        self.assertIn("Não prova", found["incluidas_depois"]["criterio"])
        for query, seen in ((f"&vendedor={FABIO}", "1"), (f"&unidade={NORTE}", "0")):
            one = {one["id"]: one for one in (await overview(self, query=query))["indicadores"]}
            self.assertEqual(one["sugestoes_vistas"]["valor"], seen)


if __name__ == "__main__":
    unittest.main()
