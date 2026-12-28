"""A conta de uma chamada: o teto antes, a estimativa depois, e o que fazer quando o provedor não diz quanto usou."""

import unittest
import uuid
from contextlib import suppress
from unittest.mock import patch

from chat_support import MODEL, QUESTION, ChatTestCase
from test_assistant_engine import NOW, WHO, EngineTestCase, ScriptedProvider

from app import chat_model
from app.assistant.catalog import CATALOG
from app.assistant.contracts import Ended, Fault, Finish, Message, Prompt, ProviderFailed, Speaker, TextDelta, ToolSpec
from app.assistant.contracts import Usage as Counted
from app.assistant.conversations import Answer, Begun, State
from app.assistant.cooldown import FAILURES, SECONDS, Cooldown
from app.assistant.engine import RESTING, ChatAssistant
from app.assistant.ledger import OVERHEAD_TOKENS, ceiling, estimate
from app.assistant.streaming import AnswerFailed, Failure
from app.chat_model import MAX_OUTPUT_TOKENS

HAIKU, LUNA, SIMULATED = CATALOG["anthropic-haiku-5.5"], CATALOG["openai-gpt-6-luna"], CATALOG["simulado"]


class PriceTests(unittest.TestCase):
    def test_a_million_tokens_cost_what_the_table_says(self):
        for model, entering, leaving in ((HAIKU, "0.10", "0.50"), (CATALOG["anthropic-sonnet-5.6"], "2", "10")):
            for usage, dollars in ((Counted(10**6, 0, 0), entering), (Counted(0, 10**6, 0), leaving)):
                self.assertEqual(estimate(model, usage), int(float(dollars) * 10**9))
        self.assertEqual(estimate(HAIKU, Counted(10**6, 0, 10**6)), 10**7)  # US$ 0,01

    def test_what_was_not_counted_is_not_zero(self):
        for usage in (None, Counted(), Counted(10, None), Counted(None, 10)):
            self.assertIsNone(estimate(HAIKU, usage))
        self.assertEqual(estimate(HAIKU, Counted(10, 0, None)), 1000)  # sem a conta do cache, o preço cheio

    def test_a_count_that_does_not_add_up_is_not_a_price(self):
        """Contar pouco também é um erro: um cache maior que a entrada deixaria tudo pelo preço mais baixo."""
        for numbers in ((10, 0, 99), (-1, 5, 0), (5, -1, 0), (5, 5, -1), (2**31, 1, 0), (1, 10**15, 0)):
            self.assertIsNone(estimate(HAIKU, Counted(*numbers)), numbers)
        for numbers in ((0, 0, 0), (10, 0, 0), (0, 10, 0)):  # um zero só é possível se nada chegou
            self.assertIsNotNone(estimate(HAIKU, Counted(*numbers)))
            self.assertIsNone(estimate(HAIKU, Counted(*numbers), wrote=True))
        self.assertEqual(estimate(HAIKU, Counted(10, 1, 10), wrote=True), 10 * HAIKU.price.cached + HAIKU.price.output)

    def test_the_ceiling_covers_any_way_of_cutting_the_text(self):
        prompt = Prompt("ç" * 10, (Message(Speaker.PERSON, "é🙂"),), (ToolSpec("a", "b", {"c": 1}),), 50)
        self.assertEqual(prompt.bytes, 20 + 6 + 2 + 8)
        self.assertEqual(ceiling(HAIKU, prompt.bytes, 50), (36 + OVERHEAD_TOKENS) * 100 + 50 * 500)

    def test_beyond_the_checked_price_there_is_no_ceiling(self):
        with self.assertRaises(AnswerFailed) as raised:
            ceiling(HAIKU, HAIKU.max_input_tokens, 1)
        self.assertEqual(raised.exception.failure, Failure.BUDGET)

    def test_every_price_says_where_it_came_from(self):
        for model in CATALOG.values():
            price = model.price
            self.assertTrue(price.source and price.version)
            self.assertTrue(0 < price.cached <= price.input <= price.output)


class CooldownTests(unittest.TestCase):
    def test_rests_after_failures_in_a_row_and_tries_again(self):
        now = [0.0]
        cooldown = Cooldown(lambda: now[0])
        for _ in range(FAILURES - 1):
            cooldown.failed("um", Fault.LIMITED)
        cooldown.worked("um")
        for _ in range(FAILURES - 1):
            cooldown.failed("um", Fault.UNREACHABLE)
        for _ in range(9):
            cooldown.failed("um", Fault.FORMAT)  # pode ser culpa da pergunta
        self.assertFalse(cooldown.resting("um"))
        cooldown.failed("um", Fault.TIMEOUT)
        self.assertEqual((cooldown.resting("um"), cooldown.resting("dois")), (True, False))
        now[0] = SECONDS
        self.assertFalse(cooldown.resting("um"))
        cooldown.failed("um", Fault.LIMITED)  # voltou doente: descansa de novo, sem esperar outras três
        self.assertTrue(cooldown.resting("um"))


class EndingTests(EngineTestCase):
    """Como cada fim de chamada chega ao livro."""

    async def ends(self, *events) -> tuple[bool, Counted | None]:
        self.spent.clear()
        with suppress(AnswerFailed):
            await self.write(*events)
        (spent,) = self.spent
        return spent.free, spent.usage

    async def test_each_ending_is_counted_once_and_never_as_free_by_doubt(self):
        used = Counted(100, 20, 0)
        self.assertEqual(await self.ends(TextDelta("Oi"), Ended(Finish.COMPLETE, used)), (False, used))
        self.assertEqual(await self.ends(TextDelta("Oi"), Ended(Finish.LENGTH, used)), (False, used))
        self.assertEqual(await self.ends(ProviderFailed(Fault.LIMITED, charged=False)), (True, None))
        for unsure in (ProviderFailed(Fault.TIMEOUT), ProviderFailed(Fault.LIMITED, charged=True), TextDelta("Oi")):
            self.assertEqual(await self.ends(unsure), (False, None))

    async def test_a_resting_provider_is_not_asked(self):
        provider = ScriptedProvider(ProviderFailed(Fault.LIMITED, charged=False))
        assistant = ChatAssistant([provider])
        begun = Begun(uuid.uuid4(), uuid.uuid4(), "Oi", Answer(uuid.uuid4(), 1, State.RUNNING), True, NOW)
        for _ in range(FAILURES + 1):
            with self.assertRaises(AnswerFailed) as raised:
                async for _ in assistant.write(self.use, WHO, begun):
                    pass
        self.assertEqual((raised.exception.shown, len(provider.prompts)), (RESTING, FAILURES))


class QuestionTests(ChatTestCase):
    """O POST /chat entra no mesmo livro."""

    async def test_what_the_provider_counted_is_kept(self):
        await self.connect()
        await self.ask()
        self.assertEqual(self.spent[0].usage, Counted(900, 40, 0))
        self.assertGreater(self.amounts[0], estimate(LUNA, self.spent[0].usage))
        self.assertGreater(self.amounts[0], MAX_OUTPUT_TOKENS * LUNA.price.output)
        self.assertNotIn(QUESTION, repr(self.spent[0]))

    async def test_only_a_refusal_before_generating_is_free(self):
        await self.connect()
        for status, free in ((401, True), (429, True), (500, False)):
            self.model.http_status = status
            await self.ask()
            self.assertEqual((self.spent[-1].free, self.spent[-1].usage), (free, None), status)
        self.assertEqual(len(self.model.requests), 3)  # nenhuma repetida sozinha

    async def test_a_model_without_a_checked_price_is_not_used(self):
        settings = chat_model.load_model_settings().model_copy(update={"openai_model": "outro-modelo"})
        with patch.object(chat_model, "load_model_settings", lambda: settings):
            self.assertEqual((await self.ask()).status_code, 503)
        self.assertEqual((self.model.requests, self.amounts), ([], []))
        self.assertEqual(MODEL, LUNA.api_name)


if __name__ == "__main__":
    unittest.main()
