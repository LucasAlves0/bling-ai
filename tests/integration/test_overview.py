"""O painel pelas rotas, com o banco real: quem vê o quê, o que entra nas somas e o que cada número admite não saber."""

import unittest
from datetime import datetime, timedelta
from decimal import Decimal

from access_support import BRUNO, DAVI, ELISA, HUGO
from pos_support import message
from sale_support import CANCELLED, DONE, OPEN, STRANGE, sale
from session_support import ANA, FABIO, A, B
from test_links import DEPOSITO, NORTE, SUL
from test_offer_results import ResultsTestCase
from test_operations import OperationsTestCase

from app.insights.overview import Nature
from app.pos.projection import ListedSale


async def overview(case, person=ANA, company=A, query="") -> dict:
    answer = await (await case.tab(person, company)).get(f"/painel/visao?dias=7{query}")
    case.assertEqual(answer.status_code, 200, answer.text)
    return answer.json()


def values(view: dict) -> dict[str, tuple]:
    return {one["id"]: (one["valor"] and Decimal(one["valor"]), one["natureza"]) for one in view["indicadores"]}


# Prova do período todo, até depois da leitura. Na loja, sempre falta conferir os últimos minutos.
PROVEN = "UPDATE pos_covered_spans SET began_at = now() - interval '8 days', ended_at = now() + interval '1 hour'"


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
        self.assertEqual(found["finalizadas"], (None, "inconclusivo"))  # ninguém acompanhou: zero seria um fato

    async def test_a_whole_period_is_a_fact_and_a_change_of_state_moves_the_sale(self):
        self.query("UPDATE bling_connections SET connected_at = now() - interval '40 days'")
        await self.link_everything()
        await self.sell(1, status=DONE)
        await self.projection.find_missing()
        self.query(PROVEN)
        view = await overview(self)
        self.assertEqual(view["falta"], [])
        self.assertEqual({one["natureza"] for one in view["indicadores"][:4]}, {Nature.FACT})
        self.query("UPDATE pos_companies SET covered_at = now() - interval '3 hours'")
        self.assertIn("não terminou", (await overview(self))["falta"][0])
        self.bling.put(sale(1, status=CANCELLED))  # finalizada, e depois cancelada no Bling
        await self.follow("ev-depois", 1, situacao={"id": int(CANCELLED)})
        found = values(await overview(self))
        self.assertEqual((found["finalizadas"][0], found["canceladas"][0]), (0, 1))

    async def test_a_sale_with_an_event_still_unread_is_not_confirmed(self):
        """O que está guardado pode já ser outra coisa no Bling: ela sai das somas até ser lida (#191)."""
        await self.link_everything()
        await self.sell(1, status=DONE)
        self.assertEqual(await self.send(message(1, "ainda-nao-lido", situacao={"id": int(DONE)})), 204)
        view = await overview(self)
        found = values(view)
        self.assertEqual((found["finalizadas"][0], found["sem_confirmacao"][0]), (0, 1))
        self.assertTrue(any("sem confirmação" in gap for gap in view["falta"]), view["falta"])
        await self.projection.follow(self.event("ainda-nao-lido"))
        self.assertEqual(values(await overview(self))["finalizadas"][0], 1)

    async def test_sales_all_read_with_the_old_rules_say_so(self):
        await self.link_everything()
        await self.sell(1, status=DONE)
        self.assertFalse(any("regras de negócio mudaram" in gap for gap in (await overview(self))["falta"]))
        self.publish_rules()
        self.assertTrue(any("regras de negócio mudaram" in gap for gap in (await overview(self))["falta"]))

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
            (DAVI, B, None, 0),  # os mesmos códigos, na outra empresa, que ninguém acompanhou
            (FABIO, B, None, 0),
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
        self.assertIsNone(values(view)["finalizadas"][0])
        self.assertTrue(any("antes da conexão atual" in gap for gap in view["falta"]))


class CoverageTests(OperationsTestCase):
    """AUD-02-03: uma procura que terminou há um minuto não prova nada sobre os dias de antes."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.query("UPDATE bling_connections SET connected_at = now() - interval '40 days'")
        await self.link_everything()

    async def search(self) -> None:
        """Uma procura do começo, como na volta seguinte do worker."""
        self.query("UPDATE pos_companies SET listed_at = now() - interval '1 day'")
        await self.projection.find_missing()

    def back(self, hours: int) -> None:
        """O tempo passa: tudo o que já foi coberto fica mais antigo."""
        self.query(
            "UPDATE pos_covered_spans SET began_at = began_at - make_interval(hours => %s), "
            "ended_at = ended_at - make_interval(hours => %s)", hours, hours
        )  # fmt: skip

    def spans(self) -> list[tuple]:
        return self.query("SELECT generation, ended_at - began_at FROM pos_covered_spans ORDER BY generation, began_at")

    async def test_the_first_search_does_not_make_the_week_complete(self):
        await self.sell(1, status=DONE)
        await self.search()
        view = await overview(self)
        self.assertEqual(view["cobertura"], "parcial")
        self.assertEqual((view["lacunas"][0]["desde"], view["lacunas"][-1]["ate"]), (view["desde"], view["ate"]))
        self.assertEqual(len(view["lacunas"]), 2)  # antes da primeira procura, e depois dela
        self.assertTrue(any("não acompanhou a loja o tempo todo" in gap for gap in view["falta"]), view["falta"])
        self.assertEqual(values(view)["finalizadas"], (1, "incompleto"))

    async def test_an_outage_longer_than_the_search_leaves_a_hole_that_stays(self):
        await self.search()
        self.back(24 * 4)  # quatro dias parado; a procura só volta até ontem
        await self.search()
        for _ in range(2):  # as procuras seguintes aumentam o intervalo novo, e o buraco não some
            view = await overview(self)
            self.assertEqual((view["cobertura"], len(view["lacunas"])), ("parcial", 3))  # e o fim
            await self.search()
        self.assertEqual(len(self.spans()), 2)

    async def test_a_short_outage_is_covered_by_the_next_search(self):
        await self.search()
        self.query(
            "UPDATE pos_covered_spans SET began_at = now() - interval '9 days', ended_at = now() - interval '5 hours'"
        )
        self.assertEqual((await overview(self))["cobertura"], "parcial")
        await self.search()
        view = await overview(self)
        self.assertEqual(([one["ate"] for one in view["lacunas"]], len(self.spans())), ([view["ate"]], 1))
        self.query(PROVEN)
        view = await overview(self)
        self.assertEqual((view["cobertura"], view["lacunas"], view["falta"]), ("completa", [], []))
        self.assertEqual(values(view)["finalizadas"], (0, "fato"))  # agora, zero é zero

    async def test_the_end_without_proof_is_shown_whatever_its_size(self):
        """AUD-03-03: com até uma hora sem prova no fim, o painel dizia "completa" e "Fato"."""
        await self.sell(1, status=DONE)
        await self.search()
        for minutes, said in ((1, "O fim"), (59, "O fim"), (60, "o tempo todo"), (61, "o tempo todo")):
            with self.subTest(minutes=minutes):
                self.query(
                    "UPDATE pos_covered_spans SET began_at = now() - interval '8 days', "
                    "ended_at = now() - make_interval(mins => %s)", minutes
                )  # fmt: skip
                view = await overview(self)
                self.assertEqual((view["cobertura"], values(view)["finalizadas"]), ("parcial", (1, "incompleto")))
                [hole] = view["lacunas"]
                missing = datetime.fromisoformat(hole["ate"]) - datetime.fromisoformat(hole["desde"])
                self.assertEqual((hole["ate"], missing // timedelta(minutes=1)), (view["ate"], minutes))
                [gap] = view["falta"]
                self.assertIn(said, gap)  # 60 minutos e alguns instantes já passam do limite

    async def test_the_end_without_proof_belongs_to_one_connection_and_one_company(self):
        await self.search()
        self.query(PROVEN)
        self.assertEqual((await overview(self))["cobertura"], "completa")
        self.assertEqual((await overview(self, DAVI, B))["cobertura"], "nenhuma")
        self.reconnect()
        view = await overview(self)
        self.assertEqual((view["cobertura"], len(view["lacunas"])), ("nenhuma", 1))

    async def test_nothing_followed_is_not_zero_sales(self):
        view = await overview(self)
        self.assertEqual(view["cobertura"], "nenhuma")
        self.assertEqual(
            [values(view)[id_] for id_ in ("finalizadas", "total", "sem_confirmacao")], [(None, "inconclusivo")] * 3
        )

    async def test_an_interrupted_or_cut_search_covers_nothing(self):
        self.bling.days[A] = [ListedSale(str(number), DONE, Decimal(10)) for number in range(1, 4)]
        self.bling.paged = 2
        await self.search()
        self.assertEqual(self.spans(), [])  # falta a segunda página
        self.query("UPDATE pos_companies SET listing_begun_at = now() - interval '3 hours'")
        await self.search()  # parou no meio: recomeça, e ainda falta a segunda
        self.assertEqual((self.bling.pages, self.spans()), ([1, 1], []))
        claimed = self.query("SELECT company, connector, generation, claim FROM claim_pos_listing(0, 0)")[0]
        note = "SELECT note_listed_pos_orders(%s, %s, %s, %s, NULL, false, '[]'::jsonb)"
        self.query(note, *claimed)  # parou antes da última página
        self.assertEqual(self.spans(), [])

    async def test_what_came_in_during_the_search_is_for_the_next_one(self):
        self.bling.days[A] = [ListedSale(str(number), DONE, Decimal(10)) for number in range(1, 4)]
        self.bling.paged = 2
        await self.search()
        self.query("UPDATE pos_companies SET listing_begun_at = now() - interval '90 minutes'")
        await self.search()
        [until] = self.query("SELECT now() - ended_at > interval '89 minutes' FROM pos_covered_spans")
        self.assertEqual(until, (True,))

    async def test_a_new_connection_does_not_inherit_the_proof_of_the_old_one(self):
        await self.search()
        self.back(0)
        self.reconnect()
        self.mine = await self.source()
        self.bling.days[A] = [ListedSale(str(number), DONE, Decimal(10)) for number in range(1, 4)]
        self.bling.paged = 2
        await self.search()  # a primeira página da conexão nova, e nada terminou
        view = await overview(self)
        self.assertEqual(self.query("SELECT covered_at, covered_whole FROM pos_companies"), [(None, None)])
        self.assertTrue(any("não terminou" in gap for gap in view["falta"]), view["falta"])
        self.assertEqual((view["cobertura"], [generation for generation, _ in self.spans()]), ("nenhuma", [1]))

    async def test_a_late_answer_and_another_company_cover_nothing(self):
        claimed = self.query("SELECT company, connector, generation, claim FROM claim_pos_listing(600, 50)")[0]
        self.reconnect()
        note = "SELECT note_listed_pos_orders(%s, %s, %s, %s, NULL, true, '[]'::jsonb)"
        self.query(note, *claimed)
        self.assertEqual(self.spans(), [])
        self.mine = await self.source()
        await self.search()
        self.assertEqual(len(self.spans()), 1)
        self.assertEqual((await overview(self, DAVI, B))["cobertura"], "nenhuma")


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
