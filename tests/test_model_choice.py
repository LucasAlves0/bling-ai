"""Que modelo responde: o aprovado, o escolhido, o que consegue, e quando outro pode tomar o lugar."""

import unittest
import uuid
from dataclasses import replace

from test_assistant_engine import NOW, WHO, EngineTestCase, ScriptedProvider

from app.assistant import engine
from app.assistant.catalog import CATALOG, Status
from app.assistant.contracts import Capability, Ended, Fault, Finish, ProviderFailed, TextDelta, ToolProposed
from app.assistant.conversations import Answer, Begun, Kind, State, Whole
from app.assistant.engine import ChatAssistant
from app.assistant.routing import Load, Why, available, choose, missing
from app.assistant.settings import Grant, Limits, Policy
from app.assistant.streaming import AnswerFailed, Failure, Piece

FIRST, SECOND, BLIND = "simulado", "simulado-reserva", "simulado-sem-imagens"
IMAGES = {Capability.IMAGES}


def models(policy: Policy, *providers: str):
    return available(CATALOG, providers or ("simulado", "simulado-b"), policy)


class RoutingTests(unittest.TestCase):
    def pick(self, policy: Policy, needs=(), choice=None) -> list[str]:
        return [one.key for one in choose(models(policy), policy, needs, choice)]

    def refused(self, policy: Policy, needs=(), choice=None) -> AnswerFailed:
        with self.assertRaises(AnswerFailed) as raised:
            self.pick(policy, needs, choice)
        return raised.exception

    def test_the_owner_s_order_decides(self):
        self.assertEqual(self.pick(Policy(True, False, (SECOND, FIRST))), [SECOND])
        self.assertEqual(self.pick(Policy(True, True, (SECOND, FIRST))), [SECOND, FIRST])
        self.assertEqual(self.pick(Policy(True, True, (BLIND, SECOND)), IMAGES), [SECOND])

    def test_a_choice_is_never_replaced(self):
        policy = Policy(True, True, (FIRST, SECOND, BLIND))
        self.assertEqual(self.pick(policy, choice=SECOND), [SECOND])
        self.assertIn("não consegue ler imagens", self.refused(policy, IMAGES, BLIND).shown)
        for unknown in ("openai-gpt-6-luna", "nao-existe"):  # conhecido e não aprovado, ou inventado: a mesma resposta
            self.assertEqual(self.refused(policy, choice=unknown).shown, self.refused(policy, choice="outro").shown)

    def test_who_cannot_answer_is_said(self):
        self.assertEqual(self.refused(Policy(False, False, (FIRST,))).failure, Failure.OFF)
        self.assertEqual(self.refused(Policy(True)).failure, Failure.NO_MODEL)
        self.assertIn("ler imagens", self.refused(Policy(True, True, (BLIND,)), IMAGES).shown)

    def test_what_the_server_cannot_use_is_not_offered(self):
        policy = Policy(True, True, ("nome-que-saiu", "openai-gpt-6-luna", FIRST))
        self.assertEqual([one.key for one in models(policy)], [FIRST])
        self.assertEqual([one.key for one in models(policy, "openai")], ["openai-gpt-6-luna"])
        retired = CATALOG | {FIRST: replace(CATALOG[FIRST], status=Status.RETIRED)}
        self.assertEqual(available(retired, ("simulado",), Policy(True, False, (FIRST,))), ())

    def test_what_does_not_fit_is_passed_over_and_a_choice_never_is(self):
        """O tamanho da conversa e o limite por pergunta entram na escolha. A ordem continua sendo a da empresa."""
        small = CATALOG | {FIRST: replace(CATALOG[FIRST], max_input_tokens=3000)}
        dear = CATALOG | {FIRST: replace(CATALOG[FIRST], price=replace(CATALOG[FIRST].price, input=9_000_000))}
        for catalog, load in ((small, Load(5000, 800)), (dear, Load(5000, 800, 50_000_000))):
            for fallback in (False, True):
                policy = Policy(True, fallback, (FIRST, SECOND))
                found = available(catalog, ("simulado", "simulado-b"), policy)
                self.assertEqual([one.key for one in choose(found, policy, (), load=load)], [SECOND])
                with self.assertRaises(AnswerFailed) as raised:
                    choose(found, policy, (), FIRST, load=load)
                self.assertEqual(raised.exception.failure, Failure.BUDGET)
            only = Policy(True, True, (FIRST,))
            with self.assertRaises(AnswerFailed) as raised:
                choose(available(catalog, ("simulado",), only), only, (), load=load)
            self.assertEqual(raised.exception.failure, Failure.BUDGET)

    def test_what_is_missing_in_the_server_has_a_reason(self):
        catalog = CATALOG | {
            FIRST: replace(CATALOG[FIRST], status=Status.RETIRED),
            BLIND: replace(CATALOG[BLIND], price=None),
        }
        policy = Policy(True, True, (FIRST, "openai-gpt-6-luna", BLIND, SECOND, "nome-que-saiu"))
        self.assertEqual(
            [(one.key, why) for one, why in missing(catalog, ("simulado", "simulado-b"), policy)],
            [(FIRST, Why.RETIRED), ("openai-gpt-6-luna", Why.NO_PROVIDER), (BLIND, Why.NO_PRICE)],
        )

    def test_the_catalog_is_whole(self):
        for key, model in CATALOG.items():
            self.assertEqual(key, model.key)
            self.assertRegex(key, r"^[a-z0-9.-]{1,60}$")
            self.assertEqual(model.simulated, model.provider.startswith("simulado"))


class FallbackTests(EngineTestCase):
    def setUp(self):
        super().setUp()
        self.policy = Policy(True, True, (FIRST, SECOND), 1)
        self.second = ScriptedProvider(TextDelta("Da reserva."), Ended(Finish.COMPLETE), name="simulado-b")

    async def said(self, *events, choice: str | None = None) -> list:
        self.first = ScriptedProvider(*events)
        assistant = ChatAssistant([self.first, self.second], now=lambda: NOW)
        running = Answer(uuid.uuid4(), 1, State.RUNNING)
        begun = Begun(uuid.uuid4(), uuid.uuid4(), "Oi", running, True, NOW, choice)
        return [part async for part in assistant.write(self.use, WHO, begun)]

    async def test_another_approved_model_answers_when_the_first_refuses_before_generating(self):
        whole = (await self.said(ProviderFailed(Fault.LIMITED, charged=False)))[-1]
        self.assertEqual((whole.body, whole.detail["modelo"]["id"]), ("Da reserva.", SECOND))
        self.assertEqual(whole.detail["modelo"]["no_lugar_de"], [{"nome": "Simulado", "motivo": "recusou"}])
        self.assertEqual(self.second.prompts, self.first.prompts)  # a mesma pergunta, sem repetir nada antes

    async def test_what_may_have_been_paid_is_not_asked_again(self):
        for events in (
            (ProviderFailed(Fault.TIMEOUT),),  # sem resposta: não se sabe se foi cobrada
            (ProviderFailed(Fault.LIMITED, charged=True),),
            (TextDelta("Meia"), ProviderFailed(Fault.UNREACHABLE)),
            (TextDelta("Meia"),),
            (ToolProposed("deletar_pedido", {}), Ended(Finish.TOOL)),
        ):
            with self.subTest(events=events), self.assertRaises(AnswerFailed):
                await self.said(*events)
        self.assertEqual(self.second.prompts, [])

    async def test_the_reason_of_each_one_ahead_is_said(self):
        """Só quem viria antes: o que está depois de quem respondeu não foi pulado."""
        self.policy = Policy(True, True, (FIRST, SECOND, BLIND), 1, Limits(20_000_000, *[10**12] * 3, 60))
        catalog = CATALOG | {
            one: replace(CATALOG[one], price=replace(CATALOG[one].price, input=9_000_000)) for one in (FIRST, BLIND)
        }
        self.first = ScriptedProvider()
        assistant = ChatAssistant([self.first, self.second], now=lambda: NOW, catalog=catalog)
        begun = Begun(uuid.uuid4(), uuid.uuid4(), "Oi", Answer(uuid.uuid4(), 1, State.RUNNING), True, NOW)
        whole = [part async for part in assistant.write(self.use, WHO, begun)][-1]
        self.assertEqual(whole.detail["modelo"]["id"], SECOND)
        self.assertEqual(whole.detail["modelo"]["no_lugar_de"], [{"nome": "Simulado", "motivo": "orcamento"}])
        self.assertEqual(self.first.prompts, [])

    async def test_all_the_tries_share_one_deadline(self):
        """Sem tempo para outra resposta inteira, outro modelo não é tentado, mesmo sem custo no primeiro."""
        clock = [0.0]
        self.replace(engine.time, "monotonic", lambda: clock[0])
        original, given = ScriptedProvider.stream, []

        async def stream(provider, model, prompt, *, seconds):
            given.append(seconds)
            clock[0] += self.took
            async for event in original(provider, model, prompt, seconds=seconds):
                yield event

        self.replace(ScriptedProvider, "stream", stream)
        self.took = 10.0
        await self.said(ProviderFailed(Fault.LIMITED, charged=False))
        self.assertEqual(given, [engine.PROVIDER_SECONDS, engine.PROVIDER_SECONDS - 10])
        self.took, given[:] = engine.PROVIDER_SECONDS - 4, []
        with self.assertRaises(AnswerFailed):
            await self.said(ProviderFailed(Fault.LIMITED, charged=False))
        self.assertEqual(len(given), 1)

    async def test_no_substitute_without_the_owner_s_word_or_against_the_person_s_choice(self):
        down = ProviderFailed(Fault.LIMITED, charged=False)
        with self.assertRaises(AnswerFailed):
            await self.said(down, choice=FIRST)
        self.policy = Policy(True, False, (FIRST, SECOND), 1)
        with self.assertRaises(AnswerFailed):
            await self.said(down)
        self.assertEqual(self.second.prompts, [])

    async def test_every_model_refusing_ends_the_answer_once(self):
        self.second.events = (ProviderFailed(Fault.LIMITED, charged=False),)
        with self.assertRaises(AnswerFailed) as raised:
            await self.said(ProviderFailed(Fault.CREDENTIALS, charged=False))
        self.assertEqual(raised.exception.failure, Failure.LIMITED)
        self.assertEqual((len(self.first.prompts), len(self.second.prompts)), (1, 1))

    async def test_a_model_withdrawn_while_it_waited_does_not_receive_the_question(self):
        original = ScriptedProvider.stream

        async def stream(provider, *arguments, **named):
            self.policy = Policy(True, True, (FIRST,), 2)
            async for event in original(provider, *arguments, **named):
                yield event

        self.replace(ScriptedProvider, "stream", stream)
        with self.assertRaises(AnswerFailed):
            await self.said(ProviderFailed(Fault.LIMITED, charged=False))
        self.assertEqual(self.second.prompts, [])

    async def test_turning_it_off_while_it_writes_discards_the_answer(self):
        original = ScriptedProvider.stream

        async def stream(provider, *arguments, **named):
            async for event in original(provider, *arguments, **named):
                yield event
            self.policy = Policy(False, True, (FIRST, SECOND), 2)

        self.replace(ScriptedProvider, "stream", stream)
        shown = []
        with self.assertRaises(AnswerFailed) as raised:
            shown = await self.said(TextDelta("Olá."), Ended(Finish.COMPLETE))
        self.assertEqual((raised.exception.failure, shown), (Failure.OFF, []))

    async def test_the_answer_says_who_wrote_it(self):
        parts = await self.said(TextDelta("Olá."), Ended(Finish.COMPLETE), choice=FIRST)
        by = {"modelo": {"id": FIRST, "nome": "Simulado", "modo": "escolhido"}}
        whole = Whole(Kind.GENERAL, "Olá.", by, approval=(Grant(enabled=True), FIRST))
        self.assertEqual(parts, [Piece("Olá."), whole])


if __name__ == "__main__":
    unittest.main()
