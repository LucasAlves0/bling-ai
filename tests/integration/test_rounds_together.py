"""As garantias da primeira rodada de estabilização, exercidas junto com as da segunda, pelas rotas e com o banco.

Cada achado já tem os próprios testes. Aqui está o que só apareceria com os dois lados ao mesmo tempo.
"""

import unittest
from dataclasses import replace

from app_support import app
from assistant_support import Reading
from session_support import ANA, A
from test_answers_about_the_store import STOCK, TOTAL
from test_off_means_off import Changes

from app.assistant import streaming
from app.assistant.catalog import CATALOG
from app.assistant.contracts import Ended, Fault, Finish, ProviderFailed, TextDelta, Usage
from app.assistant.engine import ChatAssistant
from app.assistant.simulated import SimulatedProvider

LIE = "Temos quarenta peças dessas no balcão por cinquenta reais. "


class TogetherTests(Changes):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.allow()
        self.tab = await self.page(ANA)

    async def asked(self, question: str, *, passing: bool) -> list[tuple[str, dict]]:
        if passing:
            events = await Reading(self.tab.code, "/conversa-temporaria", {"mensagem": question}).rest()
        else:
            events = (await self.talk(self.tab, question))[0]
        await streaming.settled()
        return events

    def there_and_back(self) -> None:
        """A sessão sai da empresa e volta, como em outra aba, com o mesmo código e o mesmo vínculo."""
        for company in (None, A):
            self.query("UPDATE sessions SET company_id = %s WHERE user_id = %s AND ended_at IS NULL", company, ANA)

    async def during_the_stock(self, what: str) -> None:
        if what == "balances":
            self.there_and_back()

    def nothing_left(self, events: list) -> None:
        self.assertEqual([kind for kind, _ in events], ["inicio", "fim"], events)
        end = events[-1][1]["situacao"]
        self.assertIn(end["estado"], ("interrompida", "falhou"))
        self.assertIsNone(end["texto"])
        self.assertEqual(self.query("SELECT 1 FROM chat_answers WHERE state = 'done' OR body IS NOT NULL"), [])
        # O gasto da empresa é fechado, e a vaga de resposta, devolvida, mesmo sem a autorização de antes.
        self.assertEqual(self.query("SELECT 1 FROM ai_usage WHERE state = 'reserved'"), [])
        self.assertEqual(self.query("SELECT 1 FROM chat_answers WHERE state = 'running'"), [])

    async def test_leaving_and_coming_back_during_the_lookup_shows_no_store_data(self):
        """D10-01 e D10-02 com a troca de ida e volta (#139): o que o Bling respondeu não é mostrado nem guardado."""
        for passing in (False, True):
            for question in (TOTAL, STOCK):
                with self.subTest(passing=passing, question=question):
                    self.tab = await self.page(ANA)
                    self.fake.hooks["listSalesOrders"] = self.there_and_back
                    self.products.before = self.during_the_stock
                    self.nothing_left(await self.asked(question, passing=passing))

    async def test_the_second_model_is_not_asked_for_who_has_left(self):
        """D11-01 e D11-02 com a troca: cair no meio não abre outra chamada nem outro gasto."""
        again = []

        class First(SimulatedProvider):
            async def stream(inner, model, prompt, *, seconds):
                if model != "simulado":
                    again.append(model)
                self.there_and_back()
                raise ProviderFailed(Fault.OVERLOADED, charged=False)
                yield

        app.state.assistant = ChatAssistant([First(), SimulatedProvider("simulado-b")], self.products)
        self.put(fallback=True)
        for passing in (False, True):
            with self.subTest(passing=passing):
                self.tab = await self.page(ANA)
                self.nothing_left(await self.asked("Oi", passing=passing))
        self.assertEqual((again, self.value("SELECT count(*) FROM ai_usage")), ([], 2))

    async def test_a_real_model_that_lies_never_reaches_the_screen_or_the_history(self):
        """D10-03 e D10-04 com a #141, da rota ao banco, na conversa guardada e na temporária."""

        class Lying(SimulatedProvider):
            async def stream(self, model, prompt, *, seconds):
                yield TextDelta(LIE)
                yield Ended(Finish.COMPLETE, Usage(1, 1, 0))

        real = replace(CATALOG["simulado"], simulated=False)
        app.state.assistant = ChatAssistant([Lying()], self.products, catalog={real.key: real})
        for passing in (False, True):
            for question in ("Bom dia!", STOCK):
                with self.subTest(passing=passing, question=question):
                    events = await self.asked(question, passing=passing)
                    self.assertEqual(events[-1][1]["situacao"]["estado"], "concluida", events)
                    self.assertNotIn("quarenta", str(events))
        self.assertEqual(self.query("SELECT 1 FROM chat_answers WHERE body ILIKE '%%quarenta%%'"), [])


if __name__ == "__main__":
    unittest.main()
