"""Uma pergunta, da página ao Bling simulado e de volta, com banco, sessão, conexão e ritmo de verdade.

As duas empresas têm os mesmos códigos de produto e de depósito. Só o provedor do modelo e o catálogo são simulados.
"""

import unittest
import uuid

from access_support import DAVI
from app_support import app
from assistant_support import Reading
from session_support import ANA, FABIO, A, B
from store_support import StoreTestCase
from test_links import DEPOSITO, NORTE, SUL

from app.access.links import PlaceKind
from app.assistant import streaming
from app.assistant.engine import ChatAssistant
from app.assistant.simulated import SimulatedProvider

TOTAL = "Quanto vendemos entre 1 e 7 de dezembro de 2026?"
STOCK = "Tem estoque do código 0012-A?"


class AnswerTestCase(StoreTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        before = app.state.assistant
        app.state.assistant = ChatAssistant(SimulatedProvider(), "simulado", self.products)
        self.addCleanup(setattr, app.state, "assistant", before)
        self.addAsyncCleanup(streaming.settled)
        for deposit, unit in (("10", DEPOSITO), ("20", NORTE)):
            await self.store(deposit, unit, kind=PlaceKind.DEPOSIT)
        await self.store("10", SUL, DAVI, B, kind=PlaceKind.DEPOSIT)
        self.products.put("3", "10", "4")
        self.products.put("3", "20", "6")

    async def talk(self, tab, *questions: str) -> list[list[tuple[str, dict]]]:
        conversation = (await tab.post("/conversas", chave=str(uuid.uuid4()))).json()["id"]
        path = f"/conversas/{conversation}/perguntas"
        return [
            await Reading(tab.code, path, {"chave": str(uuid.uuid4()), "mensagem": question}).rest()
            for question in questions
        ]

    async def replied(self, tab, question: str) -> tuple[dict, list[dict]]:
        """A resposta que ficou guardada e o que só apareceu na tela."""
        (events,) = await self.talk(tab, question)
        self.assertEqual(events[-1][0], "fim", events)
        return events[-1][1]["situacao"], [data for kind, data in events if kind == "dados"]


class StoreAnswerTests(AnswerTestCase):
    async def test_each_company_has_its_own_total(self):
        texts = []
        for person, company in ((ANA, A), (DAVI, B)):
            answer, shown = await self.replied(await self.page(person, company), TOTAL)
            self.assertEqual((answer["estado"], answer["tipo"], shown), ("concluida", "consulta", []))
            self.assertEqual(answer["detalhes"]["fonte"], "Bling")
            self.assertIn(["Situações somadas", "Atendido"], answer["detalhes"]["criterios"])
            texts.append(answer["texto"])
        self.assertEqual([text.startswith("Foi") for text in texts], [True, True])
        # Nada além dos critérios foi para o banco: nem número, nem data, nem valor de um pedido.
        kept = str(self.query("SELECT detail FROM chat_answers"))
        self.assertNotIn('pedidos":', kept)

    async def test_orders_are_shown_and_not_kept(self):
        for person, company, number in ((ANA, A, "7"), (DAVI, B, "9")):
            answer, (table,) = await self.replied(
                await self.page(person, company), "Pedidos entre 1 e 7 de dezembro de 2026"
            )
            self.assertEqual([row[0] for row in table["linhas"]], [number])
        self.assertNotIn("linhas", str(self.query("SELECT * FROM chat_answers")))
        self.assertIn("página 1", answer["texto"])

    async def test_stock_is_only_of_the_units_of_the_person(self):
        self.query("DELETE FROM unit_memberships WHERE user_id = %s AND unit_id = %s", FABIO, NORTE)
        for person, company, amount in ((ANA, A, "10"), (FABIO, A, "4"), (DAVI, B, "10")):
            with self.subTest(person=person):
                answer, (table,) = await self.replied(await self.page(person, company), STOCK)
                self.assertEqual(table["linhas"], [["0012-A", "Kit fictício de borrachas", amount]])
                self.assertTrue(answer["detalhes"]["simulada"])
        # A resposta do vendedor diz de que unidades ela depende.
        units = self.value("SELECT units FROM chat_answers WHERE user_id = %s", FABIO)
        self.assertEqual([str(unit) for unit in units], [str(DEPOSITO)])

    async def test_a_seller_does_not_reach_the_sales_of_the_company(self):
        calls = len(self.fake.log)
        answer, shown = await self.replied(await self.page(FABIO), TOTAL)
        self.assertEqual((answer["tipo"], shown, len(self.fake.log)), ("geral", [], calls))
        self.assertIn("Ainda não consigo", answer["texto"])

    async def test_losing_the_unit_while_the_stock_is_read(self):
        async def moved(what: str) -> None:
            if what == "balances":
                self.query("UPDATE unit_memberships SET deactivated_at = now() WHERE user_id = %s", FABIO)

        tab = await self.page(FABIO)
        self.products.before = moved
        answer, shown = await self.replied(tab, STOCK)
        self.assertEqual((shown, answer["texto"]), ([], None))
        self.assertIn(answer["estado"], ("falhou", "interrompida"))

    async def test_another_account_while_the_bling_answers(self):
        async def reconnected(what: str) -> None:
            self.products.before = None
            self.accounts[A] = 8
            await self.connect(A)

        tab = await self.page(ANA)
        self.products.before = reconnected
        answer, shown = await self.replied(tab, STOCK)
        self.assertEqual((answer["estado"], answer["falha"], shown), ("falhou", "consulta", []))

    async def test_a_bling_that_is_down_is_a_failure_and_not_a_zero(self):
        self.fake.down.add("conta-7")
        with self.assertLogs("uvicorn.error", "ERROR") as log:
            (events,) = await self.talk(await self.page(ANA), TOTAL)
        self.assertEqual(events[-1][1]["situacao"]["falha"], "consulta")
        self.assertNotIn("detalhe do provedor", str(events) + str(log.output))

    async def test_a_general_question_does_not_touch_the_bling(self):
        calls = len(self.fake.log)
        answer, shown = await self.replied(await self.page(FABIO), "A máquina não centrifuga, o que pode ser?")
        self.assertEqual((answer["tipo"], shown, len(self.fake.log)), ("geral", [], calls))


if __name__ == "__main__":
    unittest.main()
