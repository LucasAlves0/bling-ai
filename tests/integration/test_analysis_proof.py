"""Uma análise com vários passos, quando algo muda entre eles (#194, #195). Com o banco e a sessão de verdade.

A resposta junta vendas e estoque. Perder qualquer uma das coisas de que ela dependeu, mesmo por um instante, a derruba.
"""

import re
import unittest
import uuid
from dataclasses import replace
from datetime import UTC, datetime
from itertools import product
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
from app.assistant.contracts import ToolProposed
from app.assistant.engine import ChatAssistant
from app.assistant.proof import Witness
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


def without_ids(found: object) -> str:
    """Um UUID, ou os microssegundos de um horário, às vezes tem os mesmos quatro algarismos de um saldo."""
    return re.sub(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}|T\d\d:\d\d:\d\d\.\d+", "", str(found))


class Talk:
    """Perguntas em sequência na mesma conversa, guardada ou temporária."""

    def __init__(self, tab, *, passing: bool = False) -> None:
        self.tab, self.passing = tab, passing
        self.path, self.earlier = "/conversa-temporaria", []

    async def events(self, message: str) -> list:
        if self.passing:
            events = await Reading(self.tab.code, self.path, {"mensagem": message, "anteriores": self.earlier}).rest()
            said = events[-1][1]["situacao"]
            kept = {"pergunta": message, "tipo": said["tipo"], "resposta": "", "consulta": said.get("consulta")}
            self.earlier = [*self.earlier, kept]
            return events
        if not self.earlier:
            conversation = (await self.tab.post("/conversas", chave=str(uuid.uuid4()))).json()["id"]
            self.path, self.earlier = f"/conversas/{conversation}/perguntas", [conversation]
        return await Reading(self.tab.code, self.path, {"chave": str(uuid.uuid4()), "mensagem": message}).rest()

    async def say(self, message: str) -> dict:
        return (await self.events(message))[-1][1]["situacao"]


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
        kept = without_ids((events, self.query("SELECT body, detail FROM chat_answers")))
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

    async def test_the_question_in_the_middle_does_not_keep_the_dates_of_the_former_rule(self):
        """ "Semana passada" ainda não apareceu em resposta nenhuma: com outra regra, ela é outra semana."""
        without_metric = {name: value for name, value in FIRST.items() if name != "mais_vendidos_por"}
        for passing in (False, True):
            with self.subTest(passing=passing):
                self.publish_rules(rules=without_metric)
                self.sold.reads.clear()
                talk = Talk(self.tab, passing=passing)
                first = await talk.say("Os 2 mais vendidos da semana passada")
                self.assertEqual((first["tipo"], "quantidade" in first["texto"]), ("esclarecimento", True), first)
                self.publish_rules(rules=OTHER_WEEK)
                second = await talk.say("Por quantidade")
                self.assertEqual((second["tipo"], self.sold.reads), ("esclarecimento", []), second)
                self.assertIn("A regra da empresa mudou", second["texto"])
                third = await talk.say("Da semana passada")
                self.assertEqual(third["tipo"], "consulta", third)
                self.assertEqual([str(day) for day in self.sold.reads[0][:2]], ["2026-12-20", "2026-12-26"])

    async def test_the_question_in_the_middle_with_the_same_rule(self):
        self.publish_rules(rules={name: value for name, value in FIRST.items() if name != "mais_vendidos_por"})
        talk = Talk(self.tab)
        await talk.say("Os 2 mais vendidos da semana passada")
        said = await talk.say("Por quantidade")
        self.assertEqual(said["tipo"], "consulta", said)
        self.assertEqual([str(day) for day in self.sold.reads[0][:2]], ["2026-12-21", "2026-12-27"])

    async def test_a_total_and_its_dates_are_of_the_same_rule(self):
        """Entre a leitura que dá as datas e a que soma, ou lista o grupo, outra regra pode entrar em vigor."""
        read, first = CompanyUse.rules, {**FIRST, "canceladas": [{"nome": "Cancelado"}]}
        questions = "Qual o total de vendas da semana passada?", "Pedidos cancelados da semana passada"
        for question, passing in product(questions, (False, True)):
            self.publish_rules(rules=first)
            count = 0

            async def reading(use):
                nonlocal count
                found = await read(use)
                count += 1
                if count == 1:
                    self.publish_rules(rules={**first, "periodos": OTHER_WEEK["periodos"]})
                return found

            with self.subTest(question, passing=passing), patch.object(CompanyUse, "rules", reading):
                events = await self.asked(question, passing=passing)
                end = events[-1][1]
                self.assertEqual((end["situacao"]["texto"], end["situacao"]["detalhes"]), (None, None), end)
                self.assertIn("A regra da empresa mudou", end["mensagem"])

    async def test_the_answer_warns_when_the_dates_are_of_the_former_rule(self):
        """A lista de pedidos guarda a versão que deu as datas, e uma pergunta no meio não a perde."""
        listed, warned = "Quais pedidos da semana passada?", "A regra da empresa mudou desde a pergunta anterior"
        # O Bling simulado só tem pedidos atendidos, e confere-se que a lista respeita o grupo.
        groups = {"incluidas": [{"nome": "Cancelado"}], "canceladas": [{"nome": "Atendido"}]}
        for passing, between in product((False, True), ((), ("E os em aberto e os cancelados?",))):
            with self.subTest(passing=passing, between=len(between)):
                self.publish_rules(rules={**FIRST, **groups})
                talk = Talk(self.tab, passing=passing)
                self.assertEqual((await talk.say(listed))["tipo"], "consulta")
                self.publish_rules(rules={**OTHER_WEEK, **groups})
                for one in between:
                    self.assertEqual((await talk.say(one))["tipo"], "esclarecimento")
                said = await talk.say("E os cancelados?" if between else "E o total?")
                self.assertEqual(said["tipo"], "consulta", said)
                self.assertIn(warned, " ".join(said["detalhes"]["avisos"]))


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
        """Na consulta simples, o alcance dos depósitos também leva a conexão: trocar no meio dela a derruba."""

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

    async def test_a_code_looked_up_before_is_not_looked_up_in_another_account(self):
        """O código veio de uma consulta simples, e a pergunta seguinte é uma análise (#215)."""
        for passing in (False, True):
            for between in ((), ("O estoque dela dura 5 dias?",)):  # a segunda para em uma pergunta, e guarda o código
                with self.subTest(passing=passing, between=len(between)):
                    talk = Talk(self.tab, passing=passing)
                    self.assertIn(STOCK, (await talk.say("Tem estoque do código 0012-A?"))["texto"])
                    for one in between:
                        self.assertEqual((await talk.say(one))["tipo"], "esclarecimento")
                    await self.other_account()
                    self.products.answered.clear()
                    self.sold.reads.clear()
                    said = await talk.say("No ritmo de 23/12/2026" if between else "Para que serve essa peça?")
                    self.assertEqual(said["tipo"], "esclarecimento", said)
                    self.assertIn("A conta do Bling mudou", said["texto"])
                    self.assertEqual((self.products.answered, self.sold.reads), ([], []))
                    await self.back_to_the_start()

    async def test_a_description_repeated_by_the_model_is_of_the_former_account(self):
        """O modelo pode copiar o critério da consulta anterior em vez de só continuá-la."""
        copied = {"continua": True, "unidade": None, "codigo": None, "descricao": "borracha"}
        talk = Talk(self.tab)
        await talk.say("Tem borracha em estoque?")
        await self.other_account()
        self.products.answered.clear()
        with patch("app.assistant.simulated.propose", lambda *_: ToolProposed("procurar_produto", copied)):
            said = await talk.say("E agora?")
        self.assertEqual((said["tipo"], self.products.answered), ("esclarecimento", []), said)

    async def test_the_product_said_again_is_looked_up_in_the_new_account(self):
        """A pergunta pediu o produto, e a pessoa o escreveu: o critério é o de agora, e não o da outra conta."""
        nothing = {"continua": True, "unidade": None, "codigo": None, "descricao": None}
        left = ToolProposed("procurar_produto", nothing)
        for asked in ("Tem borracha em estoque?", "Tem estoque do código 0012-A?"):
            for passing in (False, True):
                with self.subTest(asked, passing=passing):
                    talk = Talk(self.tab, passing=passing)
                    self.assertEqual((await talk.say(asked))["tipo"], "consulta")
                    await self.reconnected()
                    said = await talk.say(f"E {asked[0].lower()}{asked[1:]}")
                    self.assertEqual(said["tipo"], "consulta", said)
                    await self.back_to_the_start()
            with self.subTest(asked, left_out=True):  # o modelo só diz que continua
                talk = Talk(self.tab)
                await talk.say(asked)
                await self.reconnected()
                self.products.answered.clear()
                with patch("app.assistant.simulated.propose", lambda *_: left):
                    said = await talk.say(f"E {asked[0].lower()}{asked[1:]}")
                self.assertEqual((said["tipo"], self.products.answered[0]), ("consulta", "search"), said)
                await self.back_to_the_start()

    async def test_a_code_looked_up_before_in_the_same_account(self):
        talk = Talk(self.tab)
        await talk.say("Tem estoque do código 0012-A?")
        self.assertEqual((await talk.say("Para que serve essa peça?"))["tipo"], "consulta")

    def changed_before(self, run):
        """A conta troca depois de toda conferência, e logo antes da primeira leitura."""

        async def changed(*args, **more):
            with patch.object(Witness, "run", run):
                await self.other_account()
                return await run(*args, **more)

        return changed

    async def test_another_account_between_the_check_and_the_reading_of_a_code(self):
        """A janela que sobra depois da comparação, na consulta simples e na análise."""
        for again in ("Para que serve essa peça?", "E em todas as unidades?"):
            for passing in (False, True):
                with self.subTest(again=again, passing=passing):
                    talk = Talk(self.tab, passing=passing)
                    await talk.say("Tem estoque do código 0012-A?")
                    self.products.answered.clear()
                    with patch.object(Witness, "run", self.changed_before(Witness.run)):
                        events = await talk.events(again)
                    await self.assert_no_product(events, but=STOCK)
                    self.assertEqual(self.products.answered, [])
                    await self.back_to_the_start()

    async def test_a_seller_without_a_deposit_is_told_so(self):
        """Sem depósito ligado, o estoque nem é pedido ao Bling: isso não é uma troca de conta."""
        self.query("UPDATE bling_deposit_links SET ended_at = now(), end_reason = 'removed'")
        talk = Talk(await self.page(FABIO))
        said = await talk.say("Para que serve a peça de código 0012-A e quanto temos em estoque?")
        self.assertEqual((said["estado"], said["tipo"]), ("concluida", "consulta"), said)
        self.assertIn("nenhum depósito ligado", said["texto"].lower())

    async def there_and_back(self) -> None:
        """A conta é a mesma no fim, e a autorização não: o que valia para a primeira não vale para esta."""
        await self.other_account()
        self.accounts[A] = 7
        await self.connect(A)

    async def assert_no_product(self, events, *, but: str | None = None) -> None:
        """A segunda resposta não sai; a primeira, que era válida, continua como estava (`but` é o que ela dizia)."""
        await streaming.settled()
        end = events[-1][1]["situacao"]
        self.assertEqual((end["texto"], end["detalhes"]), (None, None), end)
        self.assertNotIn("dados", [kind for kind, _ in events])
        kept = without_ids((events, self.query("SELECT body, detail FROM chat_answers")))
        for secret in {STOCK, OTHER_STOCK, OTHER_NAME} - {but}:
            self.assertNotIn(secret, kept)
        self.assertEqual(self.query("SELECT 1 FROM chat_temporary_runs"), [])
        self.assertEqual(self.query("SELECT 1 FROM ai_usage WHERE state NOT IN ('settled', 'released')"), [])


if __name__ == "__main__":
    unittest.main()
