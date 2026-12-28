"""Desligar vale para o que já tinha começado, mesmo que alguém religue antes de o modelo responder (D11-01).

A mudança acontece dentro da chamada simulada, isto é, enquanto a pergunta espera. Nada depende do relógio.
"""

import unittest
from unittest.mock import patch

import httpx2
from access_support import HUGO, identity
from app_support import app
from assistant_support import Reading
from bling_support import order, text_result
from chat_support import API_KEY, QUESTION, FakeModel, function_call
from session_support import ANA, A, B, approve
from test_answers_about_the_store import STOCK, TOTAL, AnswerTestCase

from app import chat_model
from app.assistant import settings, streaming
from app.assistant.catalog import CATALOG
from app.assistant.contracts import Ended, Finish, TextDelta, Usage
from app.assistant.engine import ChatAssistant
from app.assistant.simulated import SimulatedProvider
from app.config import ModelSettings

LUNA = CATALOG["openai-gpt-6-luna"]
MANY = {
    "question_limit": 10**10,
    "person_day_limit": 10**11,
    "company_day_limit": 10**11,
    "company_month_limit": 10**11,
}
WEEK = {"data_inicial": "2026-12-01", "data_final": "2026-12-07"}
OFF = "O assistente está desligado"


class Changes(AnswerTestCase):
    """O que a empresa muda durante a espera. `key` é o modelo da pergunta."""

    key = "simulado"

    def allow(self, company=A) -> None:
        approve(self, company, self.key, "simulado-reserva", **MANY)

    def put(self, company=A, **values) -> None:
        for name, value in values.items():
            self.query(f"UPDATE assistant_settings SET {name} = %s WHERE company_id = %s", value, company)  # noqa: S608

    def off(self) -> None:
        self.put(enabled=False)

    def off_and_on(self) -> None:
        self.put(enabled=False)
        self.put(enabled=True)

    def withdrawn(self) -> None:
        self.put(models=["simulado-reserva"])

    def withdrawn_and_back(self) -> None:
        self.put(models=["simulado-reserva"])
        self.put(models=[self.key, "simulado-reserva"])

    def nothing_of_this(self) -> None:
        """O que não retira a aprovação desta pergunta: outro modelo, outro limite e a outra empresa."""
        self.put(models=[self.key], person_minute_calls=9, fallback=True)
        self.put(company=B, enabled=False)
        self.put(company=B, enabled=True)

    def ends(self):
        return (self.off, self.off_and_on, self.withdrawn, self.withdrawn_and_back)


class OldChatTests(Changes):
    key = LUNA.key

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.model, self.during = FakeModel(), None
        chosen = ModelSettings(_env_file=None, openai_api_key=API_KEY, openai_model=LUNA.api_name)
        for name, value in (
            ("_http_transport", httpx2.MockTransport(self.think)),
            ("load_model_settings", lambda: chosen),
        ):
            changed = patch.object(chat_model, name, value)
            changed.start()
            self.addCleanup(changed.stop)
        self.tab = await self.page(ANA)

    def think(self, request):
        if self.during:
            self.during()
        return self.model.handle(request)

    async def ask(self):
        return await self.tab.post("/chat", mensagem=QUESTION)

    async def test_without_a_change_it_answers(self):
        self.allow()
        answer = await self.ask()
        self.assertEqual((answer.status_code, answer.json()["tipo"]), (200, "pedidos"), answer.text)
        for company in (A, B):
            self.allow(company)
        self.during = self.nothing_of_this
        self.assertEqual((await self.ask()).json()["tipo"], "pedidos")

    async def test_what_was_withdrawn_does_not_come_back_for_an_old_question(self):
        for change in self.ends():
            for output in (None, []):  # propondo uma consulta, ou nada: nem a frase pronta sai
                with self.subTest(change=change.__name__, output=output):
                    self.allow()
                    self.model = FakeModel()
                    if output is not None:
                        self.model.output = output
                    self.during, before = change, len(self.fake.calls)
                    answer = await self.ask()
                    self.assertEqual((answer.status_code, set(answer.json())), (409, {"detail", "motivo"}))
                    self.assertIn(OFF, answer.json()["detail"])
                    self.assertEqual((len(self.model.requests), len(self.fake.calls)), (1, before))
        # A chamada já tinha saído: o que ela custou continua na conta.
        states = self.query("SELECT state, count(*) FROM ai_usage GROUP BY state")
        self.assertEqual(states, [("settled", 8)])

    async def test_between_the_pages_of_a_total_too(self):
        self.model.output = [function_call(WEEK, "calcular_total_de_vendas")]
        for change in self.ends():
            with self.subTest(change=change.__name__):
                self.allow()
                self.during, before = None, len(self.fake.calls)
                self.fake.hooks["listSalesOrders"] = change
                self.fake.pages = [text_result({"data": [order(n)], "_meta": {"has_more": n == 1}}) for n in (1, 2)]
                answer = await self.tab.post("/chat", mensagem=TOTAL)
                self.assertEqual(answer.status_code, 409, answer.text)
                after = [one["name"] for one in self.fake.calls[before:]]
                self.assertEqual(after.count("listSalesOrders"), 1)  # a página seguinte não saiu

    async def test_off_and_on_before_the_reservation_spends_nothing(self):
        self.allow()
        original = settings.read

        async def read(database, who):
            found = await original(database, who)
            self.off_and_on()
            return found

        with patch.object(settings, "read", read):
            self.assertEqual((await self.ask()).status_code, 409)
        self.assertEqual((self.model.requests, self.query("SELECT 1 FROM ai_usage")), ([], []))

    async def test_losing_the_role_while_the_model_thinks(self):
        self.allow()
        self.tab = await self.page(HUGO)
        self.during = lambda: self.query("UPDATE company_memberships SET role = 'seller' WHERE user_id = %s", HUGO)
        answer = await self.ask()
        self.assertEqual((answer.status_code, self.fake.calls), (401, []), answer.text)


class ConversationsTests(Changes):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.tab = await self.page(ANA)

    async def asked(self, question: str, *, passing: bool) -> list[tuple[str, dict]]:
        if passing:
            return await Reading(self.tab.code, "/conversa-temporaria", {"mensagem": question}).rest()
        return (await self.talk(self.tab, question))[0]

    def answering(self, change, general: bool = False) -> SimulatedProvider:
        class Changing(SimulatedProvider):
            calls = 0

            async def stream(self, model, prompt, *, seconds):
                Changing.calls += 1
                change()
                if general:
                    yield TextDelta("Confira a tomada.")
                    yield Ended(Finish.COMPLETE, Usage(1, 1, 0))
                    return
                async for event in super().stream(model, prompt, seconds=seconds):
                    yield event

        provider = Changing()
        changed = patch.object(app.state, "assistant", ChatAssistant([provider], self.products))
        changed.start()
        self.addCleanup(changed.stop)
        return provider

    async def test_an_old_question_never_finishes(self):
        for passing in (False, True):
            for change in self.ends():
                for question, general in ((STOCK, False), (TOTAL, False), ("Como limpar o filtro?", True)):
                    with self.subTest(change=change.__name__, passing=passing, question=question):
                        self.allow()
                        self.answering(change, general)
                        before = len(self.fake.calls)
                        events = await self.asked(question, passing=passing)
                        await streaming.settled()
                        end = events[-1][1]["situacao"]
                        self.assertIn(end["estado"], ("interrompida", "falhou"))
                        self.assertEqual((end["texto"], len(self.fake.calls)), (None, before))
                        self.assertEqual(self.query("SELECT 1 FROM chat_answers WHERE state = 'done'"), [])

    async def test_during_the_lookup_and_after_it(self):
        """Depois que o Bling respondeu, a última conferência é a da transação que guarda a resposta."""
        for passing in (False, True):
            for change in self.ends():
                with self.subTest(change=change.__name__, passing=passing):
                    self.allow()
                    self.answering(lambda: None)
                    self.fake.hooks["listSalesOrders"] = change
                    events = await self.asked(TOTAL, passing=passing)
                    await streaming.settled()
                    self.assertEqual([kind for kind, _ in events], ["inicio", "fim"])
                    self.assertIn(events[-1][1]["situacao"]["estado"], ("interrompida", "falhou"))

    async def test_what_is_not_about_this_question_changes_nothing(self):
        for passing in (False, True):
            for company in (A, B):
                self.allow(company)
            self.answering(self.nothing_of_this)
            events = await self.asked(STOCK, passing=passing)
            self.assertEqual(events[-1][1]["situacao"]["estado"], "concluida", events)

    async def test_the_question_after_the_change_works(self):
        self.allow()
        self.answering(self.off_and_on)
        await self.asked(STOCK, passing=False)
        self.answering(lambda: None)
        events = await self.asked(STOCK, passing=False)
        self.assertEqual(events[-1][1]["situacao"]["estado"], "concluida")


class EpochTests(Changes):
    async def test_only_a_withdrawal_counts_and_nobody_goes_back(self):
        self.allow()
        numbers = "SELECT switch_epoch, model_epochs FROM assistant_settings WHERE company_id = %s"
        for change, expected in (
            (self.nothing_of_this, (0, {"simulado-reserva": 1})),
            (self.off_and_on, (1, {"simulado-reserva": 1})),
            (self.off, (2, {"simulado-reserva": 1})),
            (self.off, (2, {"simulado-reserva": 1})),  # já estava desligado
            (self.withdrawn_and_back, (2, {"simulado-reserva": 1, "simulado": 1})),
            (lambda: self.put(switch_epoch=0, model_epochs="{}"), (2, {"simulado-reserva": 1, "simulado": 1})),
        ):
            change()
            self.assertEqual(self.query(numbers, A), [expected])

    async def test_the_switch_of_the_owner_counts_too(self):
        self.allow()
        who = identity(ANA)
        grant = (await settings.read(self.database, who)).grant
        await settings.turn_off(self.database, who)
        now = await settings.read(self.database, who)
        await settings.save(
            self.database, who, now.version, enabled=True, fallback=False, models=now.models, limits=now.limits
        )
        found = await settings.read(self.database, who)
        seen = found.enabled, found.honours(grant), found.honours(found.grant, "simulado")
        self.assertEqual(seen, (True, False, True))


if __name__ == "__main__":
    unittest.main()
