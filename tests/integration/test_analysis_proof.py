"""Uma análise com vários passos, quando algo muda entre eles (#194, #195). Com o banco e a sessão de verdade.

A resposta junta vendas e estoque. Perder qualquer uma das coisas de que ela dependeu, mesmo por um instante, a derruba.
"""

import unittest
import uuid
from dataclasses import replace
from datetime import UTC, datetime
from unittest.mock import patch

from app_support import app
from assistant_support import Reading
from product_support import DONE, SimulatedSold, line
from sale_support import RULES
from session_support import ANA, FABIO, A
from test_answers_about_the_store import AnswerTestCase
from test_links import DEPOSITO

from app.access.links import PlaceKind
from app.assistant import analysis, streaming
from app.assistant.engine import ChatAssistant
from app.assistant.simulated import SimulatedProvider
from app.routers.guard import CompanyUse

RANKED = "Os 2 mais vendidos em 23/12/2026 por quantidade e o estoque de cada um"
SOLD, STOCK = "7771", "8882"  # só existem na resposta com a venda e com o saldo
WEEK = "Os 2 mais vendidos da semana passada e o estoque de cada um"  # a medida e as datas vêm da regra
MONDAY = datetime(2026, 12, 28, 15, tzinfo=UTC)
PERIODS = {"fuso": "America/Sao_Paulo", "semana_comeca_em": "segunda", "vai_ate": "hoje", "anteriores": "calendario"}
FIRST = {**RULES, "periodos": PERIODS, "mais_vendidos_por": "quantidade"}
BY_AMOUNT = {**FIRST, "mais_vendidos_por": "valor"}
OTHER_WEEK = {**FIRST, "periodos": {**PERIODS, "semana_comeca_em": "domingo"}}
OTHER_STOCK, OTHER_NAME = "6663", "Peça da outra conta"  # o mesmo ID, em outra conta do Bling


class AnalysisCase(AnswerTestCase):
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
        for secret in (SOLD, STOCK, OTHER_STOCK, OTHER_NAME):
            self.assertNotIn(secret, kept)
        self.assertEqual(self.query("SELECT 1 FROM chat_temporary_runs"), [])


class AnalysisProofTests(AnalysisCase):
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
        for passing in (False, True):
            for change in (self.reconnected, self.another_rule, self.off_and_on, self.moved_and_back):
                with self.subTest(change=change.__name__, passing=passing):
                    self.once(self.products, lambda what: what == "balances", change)
                    await self.assert_nothing_left(await self.asked(RANKED, passing=passing))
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


class OneRuleTests(AnalysisCase):
    """EST-INT-01 (#215): o período e a medida saem da mesma versão da regra que soma as vendas."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        app.state.assistant = ChatAssistant(
            [SimulatedProvider()], self.products, sold=self.sold, now=lambda: MONDAY
        )  # fmt: skip
        self.publish_rules(rules=FIRST)

    def published(self, *contents: dict):
        async def change() -> None:
            for content in contents:
                self.publish_rules(rules=content)

        return change

    def before_the_first_step(self, change):
        """Com o plano pronto e nenhuma leitura feita."""
        carry_out = analysis.carry_out

        async def changed(*args):
            await change()
            return await carry_out(*args)

        return patch.object(analysis, "carry_out", changed)

    async def test_the_same_rule_from_the_plan_to_the_answer(self):
        number = self.value("SELECT max(number) FROM business_rules WHERE company_id = %s", A)
        for passing in (False, True):
            with self.subTest(passing=passing):
                self.sold.reads.clear()
                said = (await self.asked(WEEK, passing=passing))[-1][1]["situacao"]
                self.assertEqual((said["estado"], said["tipo"]), ("concluida", "consulta"), said)
                self.assertIn("por quantidade", said["texto"])
                self.assertIn(["Regra da empresa", f"versão {number}"], said["detalhes"]["criterios"])
                self.assertEqual([str(day) for day in self.sold.reads[0][:2]], ["2026-12-21", "2026-12-27"])

    async def test_a_rule_published_between_the_plan_and_the_first_step(self):
        for passing in (False, True):
            # A última volta ao mesmo conteúdo: comparar os valores não a veria.
            for contents in ((BY_AMOUNT,), (OTHER_WEEK,), (BY_AMOUNT, FIRST)):
                with self.subTest(contents=len(contents), passing=passing):
                    self.publish_rules(rules=FIRST)
                    with self.before_the_first_step(self.published(*contents)):
                        events = await self.asked(WEEK, passing=passing)
                    await self.assert_nothing_left(events)
                    self.assertIn("A regra da empresa mudou", events[-1][1]["mensagem"])
                    self.query("DELETE FROM chat_answers")

    async def test_a_rule_published_after_any_reading_of_it(self):
        """Cada leitura da regra é uma janela. Ou a resposta inteira é de uma versão, ou não há resposta."""
        read, windows = CompanyUse.rules, 0
        for number in range(1, 9):
            self.publish_rules(rules=FIRST)
            count = 0

            async def reading(use, number=number):
                nonlocal count
                found = await read(use)
                count += 1
                if count == number:
                    self.publish_rules(rules=OTHER_WEEK)
                return found

            with self.subTest(number=number), patch.object(CompanyUse, "rules", reading):
                events = await self.asked(WEEK)
            if count < number:
                self.assertEqual(events[-1][1]["situacao"]["estado"], "concluida")
                break
            windows += 1
            await self.assert_nothing_left(events)
            self.query("DELETE FROM chat_answers")
        self.assertGreaterEqual(windows, 2)


class OneAccountTests(AnalysisCase):
    """EST-INT-02 (#215): um produto citado pela identidade só é procurado na conta em que ele foi listado."""

    LISTED = "Os 2 mais vendidos em 23/12/2026 por quantidade"
    AGAIN = "Quanto temos do primeiro em estoque?"

    async def other_account(self) -> None:
        """O mesmo ID é outra peça, com outro saldo."""
        await self.reconnected()
        self.products.products = [replace(one, description=OTHER_NAME) for one in self.products.products]
        for deposit in ("10", "20"):
            self.products.put("3", deposit, OTHER_STOCK)

    async def disconnected(self) -> None:
        self.assertEqual((await self.tab.post("/auth/bling/disconnect")).status_code, 200)

    async def continued(self, barrier=None, *, passing: bool = False):
        """A lista e, depois, a pergunta sobre o primeiro dela. `barrier` é armada entre as duas."""
        if passing:
            path = "/conversa-temporaria"
            first = (await self.asked(self.LISTED, passing=True))[-1][1]["situacao"]
            self.assertEqual(first["tipo"], "consulta", first)
            earlier = {"pergunta": self.LISTED, "tipo": first["tipo"], "resposta": "", "consulta": first["consulta"]}
            body = {"mensagem": self.AGAIN, "anteriores": [earlier]}
        else:
            conversation = (await self.tab.post("/conversas", chave=str(uuid.uuid4()))).json()["id"]
            path = f"/conversas/{conversation}/perguntas"
            await Reading(self.tab.code, path, {"chave": str(uuid.uuid4()), "mensagem": self.LISTED}).rest()
            body = {"chave": str(uuid.uuid4()), "mensagem": self.AGAIN}
        self.products.answered.clear()
        if barrier:
            barrier()
        return await Reading(self.tab.code, path, body).rest()

    async def back_to_the_start(self) -> None:
        """A conta e o cadastro de antes, com outra geração."""
        self.products.before = self.products.after = None
        self.products.products = list(self.catalogue)
        self.products.put("3", "10", STOCK)
        self.products.put("3", "20", "0")
        self.accounts[A] = 7
        await self.connect(A)
        self.tab = await self.page(ANA)

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.catalogue = tuple(self.products.products)

    async def test_the_same_account_answers(self):
        for passing in (False, True):
            with self.subTest(passing=passing):
                said = (await self.continued(passing=passing))[-1][1]["situacao"]
                self.assertEqual((said["estado"], said["tipo"]), ("concluida", "consulta"), said)
                self.assertIn(STOCK, said["texto"])

    async def test_another_account_between_the_check_and_the_reading(self):
        """A barreira fica depois de a geração ser comparada e antes de a identidade ser lida."""
        for passing in (False, True):
            for change in (self.other_account, self.there_and_back):
                with self.subTest(change=change.__name__, passing=passing):

                    def barrier(change=change) -> None:
                        async def changed(what: str) -> None:
                            self.products.before = None
                            self.assertEqual(what, "by_ids")
                            await change()

                        self.products.before = changed

                    events = await self.continued(barrier, passing=passing)
                    await self.assert_no_product(events)
                    self.assertIn("conexão com o Bling mudou", events[-1][1]["mensagem"])
                    self.assertEqual(self.products.answered, [])  # nada da outra conta chegou a ser lido
                    await self.back_to_the_start()

    async def test_no_account_between_the_check_and_the_reading(self):
        def barrier() -> None:
            async def changed(_: str) -> None:
                self.products.before = None
                await self.disconnected()

            self.products.before = changed

        events = await self.continued(barrier)
        self.assertEqual(events[-1][1]["situacao"]["tipo"], "recusa")
        self.assertNotIn(STOCK, str(events))
        self.assertEqual(self.products.answered, [])

    async def test_the_same_code_in_another_account(self):
        """A consulta simples não tem o defeito: o alcance dos depósitos leva a conexão, e a resposta é descartada."""

        def barrier() -> None:
            async def changed(what: str) -> None:
                self.products.before = None
                self.assertEqual(what, "search")
                await self.other_account()

            self.products.before = changed

        self.LISTED, self.AGAIN = "Tem estoque do código 0012-A?", "E em todas as unidades?"
        self.assertIn(STOCK, (await self.continued())[-1][1]["situacao"]["texto"])
        events = await self.continued(barrier)
        self.assertEqual(events[-1][1]["situacao"]["texto"], None, events)
        self.assertNotIn(OTHER_STOCK, str(events))

    async def test_another_account_between_the_steps_or_after_the_last(self):
        for passing in (False, True):
            for step in ("by_ids", "balances"):
                with self.subTest(step=step, passing=passing):

                    def barrier(step=step) -> None:
                        self.once(self.products, lambda what: what == step, self.other_account)

                    await self.assert_no_product(await self.continued(barrier, passing=passing))
                    self.assertEqual(self.products.answered[-1], step)
                    await self.back_to_the_start()

    async def test_the_person_leaves_between_the_check_and_the_reading(self):
        def barrier() -> None:
            async def left(what: str) -> None:
                self.products.before = None
                self.query(
                    "UPDATE company_memberships SET deactivated_at = now() WHERE user_id = %s AND company_id = %s",
                    ANA, A,
                )  # fmt: skip

            self.products.before = left

        await self.assert_no_product(await self.continued(barrier))
        self.assertEqual(self.products.answered, [])

    async def there_and_back(self) -> None:
        """A conta é a mesma no fim, e a autorização não: o que valia para a primeira não vale para esta."""
        await self.other_account()
        self.accounts[A] = 7
        await self.connect(A)

    async def assert_no_product(self, events) -> None:
        """A segunda resposta não sai; a primeira, que era válida, continua como estava."""
        await streaming.settled()
        end = events[-1][1]["situacao"]
        self.assertEqual((end["texto"], end["detalhes"]), (None, None), end)
        self.assertNotIn("dados", [kind for kind, _ in events])
        kept = str((events, self.query("SELECT body, detail FROM chat_answers")))
        for secret in (STOCK, OTHER_STOCK, OTHER_NAME):
            self.assertNotIn(secret, kept)
        self.assertEqual(self.query("SELECT 1 FROM chat_temporary_runs"), [])
        self.assertEqual(self.query("SELECT 1 FROM ai_usage WHERE state NOT IN ('settled', 'released')"), [])


if __name__ == "__main__":
    unittest.main()
