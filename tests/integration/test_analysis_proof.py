"""Uma análise com vários passos, quando algo muda entre eles (#194, #195). Com o banco e a sessão de verdade.

A resposta junta vendas e estoque. Perder qualquer uma das coisas de que ela dependeu, mesmo por um instante, a derruba.
"""

import unittest
import uuid

from app_support import app
from assistant_support import Reading
from product_support import DONE, SimulatedSold, line
from session_support import ANA, FABIO, A
from test_answers_about_the_store import AnswerTestCase
from test_links import DEPOSITO

from app.access.links import PlaceKind
from app.assistant import streaming
from app.assistant.engine import ChatAssistant
from app.assistant.simulated import SimulatedProvider

RANKED = "Os 2 mais vendidos em 23/12/2026 por quantidade e o estoque de cada um"
SOLD, STOCK = "7771", "8882"  # só existem na resposta com a venda e com o saldo


class AnalysisProofTests(AnswerTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.sold = SimulatedSold(
            line("a", "2026-12-23", "3", SOLD, "10", status=DONE, code="0012-A", description="Kit fictício"),
            line("b", "2026-12-23", "1", "5", "10", status=DONE, code="0012", description="Borracha fictícia"),
        )
        app.state.assistant = ChatAssistant([SimulatedProvider()], self.products, sold=self.sold)
        self.products.put("3", "10", STOCK)
        self.products.put("3", "20", "0")
        for deposit in ("10", "20"):
            self.products.put("1", deposit, "1")
        self.tab = await self.page(ANA)

    async def asked(self, question: str, *, passing: bool = False):
        if not passing:
            return (await self.talk(self.tab, question))[0]
        return await Reading(self.tab.code, "/conversa-temporaria", {"mensagem": question}).rest()

    async def role(self, name: str) -> None:
        self.query(
            "UPDATE company_memberships SET role = %s, updated_at = clock_timestamp() "
            "WHERE user_id = %s AND company_id = %s",
            name, FABIO, A,
        )  # fmt: skip

    async def moved_and_back(self) -> None:
        self.query("UPDATE bling_deposit_links SET ended_at = now(), end_reason = 'removed' WHERE external_id = '10'")
        await self.store("10", DEPOSITO, kind=PlaceKind.DEPOSIT, generation=self.generation())

    async def reconnected(self) -> None:
        self.accounts[A] = 8
        await self.connect(A)

    async def another_rule(self) -> None:
        self.publish_rules(rules={"incluidas": [{"nome": "Atendido"}]})

    async def off_and_on(self) -> None:
        self.query("UPDATE assistant_settings SET enabled = false WHERE company_id = %s", A)
        self.query("UPDATE assistant_settings SET enabled = true WHERE company_id = %s", A)

    async def model_out_and_back(self) -> None:
        for models in (["simulado-reserva"], ["simulado"]):
            self.query("UPDATE assistant_settings SET models = %s WHERE company_id = %s", models, A)

    def once(self, source, when, change) -> None:
        """`change` acontece uma vez, com a resposta do passo já lida e a do próximo ainda por pedir."""
        done = []

        async def changed(what) -> None:
            if not done and when(what):
                done.append(True)
                await change()

        source.after = changed

    async def assert_nothing_left(self, events) -> None:
        await streaming.settled()
        end = events[-1][1]["situacao"]
        self.assertEqual((end["texto"], end["detalhes"]), (None, None), end)
        self.assertNotIn("dados", [kind for kind, _ in events])
        kept = str((events, self.query("SELECT body, detail FROM chat_answers")))
        for secret in (SOLD, STOCK):
            self.assertNotIn(secret, kept)
        self.assertEqual(self.query("SELECT 1 FROM chat_temporary_runs"), [])

    async def test_without_a_change_it_answers_and_keeps_every_requirement(self):
        """O controle: as mudanças abaixo derrubam uma resposta que, sem elas, sairia."""
        events = await self.asked(RANKED)
        said = events[-1][1]["situacao"]
        self.assertEqual((said["estado"], said["tipo"]), ("concluida", "consulta"), said)
        for one in (SOLD, STOCK):
            self.assertIn(one, said["texto"])
        self.assertEqual(self.value("SELECT needs FROM chat_answers WHERE state = 'done'"), "view_revenue+view_stock")
        kept = str(self.query("SELECT detail FROM chat_answers"))
        self.assertIn("'produtos': ['3', '1']", kept)
        self.assertNotIn(STOCK, kept)
        self.assertNotIn("Kit", kept)  # nem o nome: só a identidade

    async def test_a_change_between_the_sales_and_the_stock(self):
        changes = (
            self.reconnected, self.another_rule, self.off_and_on, self.model_out_and_back,
        )  # fmt: skip
        for passing in (False, True):
            for change in changes:
                with self.subTest(change=change.__name__, passing=passing):
                    self.once(self.sold, lambda _: True, change)
                    await self.assert_nothing_left(await self.asked(RANKED, passing=passing))
                    self.query("DELETE FROM chat_answers")

    async def test_a_change_after_the_last_step(self):
        for change in (self.reconnected, self.another_rule, self.off_and_on, self.moved_and_back):
            with self.subTest(change=change.__name__):
                self.once(self.products, lambda what: what == "balances", change)
                await self.assert_nothing_left(await self.asked(RANKED))
                self.query("DELETE FROM chat_answers")

    async def test_an_answer_kept_needs_both_permissions_to_be_read_again(self):
        await self.role("admin")
        self.tab = await self.page(FABIO)
        conversation = (await self.tab.post("/conversas", chave=str(uuid.uuid4()))).json()["id"]
        path = f"/conversas/{conversation}"
        await Reading(self.tab.code, f"{path}/perguntas", {"chave": str(uuid.uuid4()), "mensagem": RANKED}).rest()
        self.assertIn(SOLD, (await self.tab.get(path)).text)
        await self.role("seller")  # continua vendo o estoque, e não as vendas
        self.tab = await self.page(FABIO)
        shown = (await self.tab.get(path)).text
        self.assertNotIn(SOLD, shown)
        self.assertNotIn(STOCK, shown)


if __name__ == "__main__":
    unittest.main()
