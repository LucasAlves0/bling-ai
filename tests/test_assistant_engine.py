"""O orquestrador e as consultas, com um provedor escrito pelo teste e sem banco."""

import unittest
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from unittest.mock import AsyncMock, patch

from product_support import SimulatedProducts

from app.access.context import Identity
from app.access.permissions import Access, Permission, Role
from app.assistant import engine, tools
from app.assistant.contracts import (
    Ended,
    Fault,
    Finish,
    ProviderFailed,
    Speaker,
    TextDelta,
    ToolProposed,
    Usage,
)
from app.assistant.conversations import Answer, Begun, Kind, Opened, State, Summary, Turn, Whole
from app.assistant.engine import ChatAssistant
from app.assistant.streaming import AnswerFailed, Failure, Piece, Shown
from app.sales_service import Failure as QueryKind
from app.sales_service import QueryFailed, SalesOrdersResponse, StatusGroup

NOW = datetime(2026, 12, 24, 15, tzinfo=UTC)
WHO = Identity(uuid.uuid4(), uuid.uuid4())
PRIVATE = "Cliente Fictício da Silva"
ORDERS = {
    "data_inicial": "2026-12-01", "data_final": "2026-12-07", "periodo": None, "grupo": None, "pagina": None,
    "limite": None,
}  # fmt: skip
ASKED = "Pedidos de 01/12/2026 a 07/12/2026"


class ScriptedProvider:
    """Escreve `events`; uma exceção é levantada. Guarda o que recebeu."""

    name = "roteiro"
    simulated = True

    def __init__(self, *events) -> None:
        self.events, self.prompts = events, []

    async def stream(self, model, prompt, *, seconds):
        self.prompts.append(prompt)
        for event in self.events:
            if isinstance(event, Exception):
                raise event
            yield event


class FakeUse:
    database = None

    def __init__(self, role: Role = Role.OWNER) -> None:
        self.role = role

    async def access(self) -> Access:
        return Access(WHO.user_id, WHO.company_id, self.role, frozenset(), frozenset())


def answered(number: int, question: str, kind: Kind, body: str | None, **more) -> Turn:
    answer = Answer(uuid.uuid4(), 1, State.DONE, kind, body, **more)
    return Turn(uuid.uuid4(), number, question, NOW, answer)


class EngineTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.use, self.turns = FakeUse(), ()
        self.page = SalesOrdersResponse(
            data_inicial=date(2026, 12, 1), data_final=date(2026, 12, 7), pagina=1, limite=20, quantidade=2,
            tem_mais=False, proxima_pagina=None,
            pedidos=[{"id": 1, "numero": 9001, "data": "2026-12-02", "total": 1234.5}, {"id": 2, "data": "0000-00-00"}],
        )  # fmt: skip
        self.orders = self.replace(tools, "orders_of", AsyncMock(side_effect=lambda *_, **__: self.page))
        self.replace(engine.conversations, "opened", AsyncMock(side_effect=self.opened))

    def replace(self, target, name, value):
        changed = patch.object(target, name, value)
        changed.start()
        self.addCleanup(changed.stop)
        return value

    async def opened(self, *_):
        return Opened(Summary(uuid.uuid4(), None, NOW, False, False), tuple(self.turns), None)

    async def write(self, *events, text: str = ASKED, products=None) -> list:
        self.provider = ScriptedProvider(*events)
        assistant = ChatAssistant(self.provider, "modelo", products, now=lambda: NOW)
        running = Answer(uuid.uuid4(), 1, State.RUNNING)
        begun = Begun(uuid.uuid4(), uuid.uuid4(), text, running, True, NOW)
        return [part async for part in assistant.write(self.use, WHO, begun)]

    async def lookup(self, name: str = tools.ORDERS, text: str = ASKED, products=None, **arguments) -> list:
        proposed = ToolProposed(name, {**ORDERS, **arguments} if name == tools.ORDERS else arguments)
        return await self.write(proposed, Ended(Finish.TOOL), text=text, products=products)


class AnswerTests(EngineTestCase):
    async def test_a_general_answer_is_text_without_control_characters(self):
        parts = await self.write(TextDelta("Con\u202efira\x00 "), TextDelta("a peça."), Ended(Finish.COMPLETE))
        self.assertEqual(parts, [Piece("Confira "), Piece("a peça."), Whole(Kind.GENERAL, "Confira a peça.")])

    async def test_what_is_not_a_whole_answer_fails(self):
        done, tool = Ended(Finish.COMPLETE), ToolProposed(tools.ORDERS, ORDERS)
        for events, failure in (
            ((), Failure.UNREACHABLE),
            ((TextDelta("Pela me"),), Failure.UNREACHABLE),
            ((TextDelta("Pela me"), Ended(Finish.LENGTH)), Failure.TOO_LONG),
            ((TextDelta("  "), done), Failure.FORMAT),
            ((done, TextDelta("depois do fim")), Failure.FORMAT),
            ((tool, tool, done), Failure.FORMAT),
            ((ToolProposed("deletar_pedido", {}), done), Failure.FORMAT),
            ((ProviderFailed(Fault.CREDENTIALS),), Failure.REFUSED),
            ((TextDelta("Um"), ProviderFailed(Fault.LIMITED)), Failure.LIMITED),
        ):
            with self.subTest(events=events), self.assertRaises(AnswerFailed) as raised:
                await self.write(*events)
            self.assertEqual(raised.exception.failure, failure)
        self.orders.assert_not_awaited()

    async def test_a_refusal_of_the_provider_is_said_without_its_text(self):
        parts = await self.write(TextDelta("I cannot"), Ended(Finish.REFUSED))
        self.assertEqual((parts[-1].kind, "cannot" in parts[-1].body), (Kind.REFUSED, False))


class PromptTests(EngineTestCase):
    async def test_nothing_of_the_store_goes_to_the_model(self):
        self.turns = [
            answered(1, "Pedidos?", Kind.LOOKUP, "Foram 3 pedidos, R$ 90,00.", detail={"fonte": PRIVATE}),
            answered(2, "E o total?", Kind.LOOKUP, None, withheld=True),
            answered(3, "Como trocar?", Kind.GENERAL, "Desligue da tomada."),
            Turn(uuid.uuid4(), 4, "Caiu", NOW, Answer(uuid.uuid4(), 1, State.FAILED)),
        ]
        await self.lookup()
        (prompt,) = self.provider.prompts
        sent = str(prompt)
        for secret in ("90,00", PRIVATE, str(WHO.company_id), str(WHO.user_id), "9001", "Caiu"):
            self.assertNotIn(secret, sent)
        self.assertEqual(
            [message.text for message in prompt.messages],
            [
                "Pedidos?",
                engine._LOOKED_UP,
                "E o total?",
                engine._LOOKED_UP,
                "Como trocar?",
                "Desligue da tomada.",
                ASKED,
            ],
        )
        self.assertEqual({message.speaker for message in prompt.messages[::2]}, {Speaker.PERSON})

    async def test_history_is_bounded(self):
        self.turns = [answered(number, "x" * 900, Kind.GENERAL, "y" * 1500) for number in range(1, 30)]
        await self.write(TextDelta("Oi"), Ended(Finish.COMPLETE, Usage(1, 1)))
        self.assertLessEqual(self.provider.prompts[0].size, engine.MAX_HISTORY_CHARS + 6000)
        self.assertEqual(len(self.provider.prompts[0].messages), 5)

    async def test_only_what_the_profile_allows_is_offered(self):
        for role, products, names in (
            (Role.OWNER, SimulatedProducts(), set(tools.REGISTRY)),
            (Role.OWNER, None, {tools.ORDERS, tools.TOTAL, tools.MISSING}),
            (Role.SELLER, SimulatedProducts(), {tools.PRODUCT, tools.MISSING}),
        ):
            self.use = FakeUse(role)
            await self.write(TextDelta("Oi"), Ended(Finish.COMPLETE), products=products)
            self.assertEqual({tool.name for tool in self.provider.prompts[0].tools}, names)


class LookupTests(EngineTestCase):
    async def test_orders_come_as_a_table_and_only_the_criteria_are_kept(self):
        shown, whole = await self.lookup()
        self.assertIsInstance(shown, Shown)
        self.assertEqual(shown.data["linhas"], [["9001", "02/12/2026", "R$ 1.234,50"], [None, None, None]])
        self.assertEqual((whole.kind, whole.needs), (Kind.LOOKUP, Permission.VIEW_ORDERS))
        self.assertNotIn("9001", str(whole))
        self.assertEqual(
            whole.detail["consulta"],
            {"ferramenta": tools.ORDERS, "data_inicial": "2026-12-01", "data_final": "2026-12-07"},
        )

    async def test_an_invented_date_is_asked_and_never_used(self):
        for text, arguments in (
            ("Pedidos de 1 a 7 de dezembro", {}),  # o ano foi suposto
            ("Pedidos recentes", {"data_inicial": None, "data_final": None}),
            (ASKED, {"data_inicial": "2026-02-30"}),
            (ASKED, {"data_inicial": "2026-12-07", "data_final": "2026-12-01"}),
            (ASKED, {"periodo": "hoje"}),
            (ASKED, {"limite": 1000}),
            (ASKED, {"empresa": "outra"}),
            (ASKED, {"grupo": "todas"}),
        ):
            with self.subTest(text=text, arguments=arguments):
                (whole,) = await self.lookup(text=text, **arguments)
                self.assertEqual(whole.kind, Kind.CLARIFY)
        self.orders.assert_not_awaited()

    async def test_a_named_period_waits_for_the_rule_of_the_company(self):
        from app.sales_service import NamedPeriod, RelativePeriodsResponse

        found = RelativePeriodsResponse(fuso=None, periodos=[])
        self.replace(tools, "periods_of", AsyncMock(side_effect=lambda *_: found))
        named = {"data_inicial": None, "data_final": None, "periodo": "hoje"}
        (whole,) = await self.lookup(text="Pedidos de hoje", **named)
        self.assertIn("ainda não definiu", whole.body)
        today = NamedPeriod(nome="hoje", data_inicial=date(2026, 12, 24), data_final=date(2026, 12, 24))
        found = RelativePeriodsResponse(fuso="America/Sao_Paulo", periodos=[today])
        await self.lookup(text="Pedidos de hoje", **named)
        self.assertEqual(self.orders.await_args.args[1:3], (date(2026, 12, 24),) * 2)

    async def test_a_failed_lookup_says_only_the_phrase_of_the_application(self):
        self.orders.side_effect = QueryFailed(QueryKind.TIMEOUT, "O Bling demorou.")
        with self.assertRaises(AnswerFailed) as raised:
            await self.lookup()
        self.assertEqual((raised.exception.failure, raised.exception.shown), (Failure.LOOKUP, "O Bling demorou."))
        self.orders.side_effect = QueryFailed(QueryKind.RECONNECT, "Conecte o Bling.")
        (whole,) = await self.lookup()
        self.assertEqual((whole.kind, whole.body), (Kind.REFUSED, "Conecte o Bling."))

    async def test_a_group_is_named_in_the_answer(self):
        _, whole = await self.lookup(text=ASKED + " cancelados", grupo="canceladas")
        self.assertIn("Vendas canceladas", whole.body)
        self.assertEqual(self.orders.await_args.kwargs["grupo"], StatusGroup.CANCELLED)

    async def test_the_model_does_not_correct_a_code(self):
        for text, arguments in (
            ("Tem o 12?", {"codigo": "0012", "descricao": None}),
            ("Tem o 0012-A?", {"codigo": "0012", "descricao": None}),
            ("Tem?", {"codigo": None, "descricao": None}),
            ("Tem bo?", {"codigo": None, "descricao": "bo"}),
            ("Tem o 0012, borracha?", {"codigo": "0012", "descricao": "borracha"}),
        ):
            with self.subTest(text=text):
                (whole,) = await self.lookup(tools.PRODUCT, text, SimulatedProducts(), **arguments)
                self.assertEqual(whole.kind, Kind.CLARIFY)

    async def test_losing_the_profile_while_the_model_writes(self):
        use = self.use

        class Demoting(ScriptedProvider):
            async def stream(self, *arguments, **named):
                async for event in super().stream(*arguments, **named):
                    yield event
                    use.role = Role.SELLER

        self.replace(engine, "aclosing", engine.aclosing)
        assistant = ChatAssistant(Demoting(ToolProposed(tools.ORDERS, ORDERS), Ended(Finish.TOOL)), "modelo")
        begun = Begun(uuid.uuid4(), uuid.uuid4(), ASKED, Answer(uuid.uuid4(), 1, State.RUNNING), True, NOW)
        (whole,) = [part async for part in assistant.write(use, WHO, begun)]
        self.assertEqual(whole.kind, Kind.REFUSED)
        self.orders.assert_not_awaited()


class MoneyTests(unittest.TestCase):
    def test_money_is_brazilian(self):
        from app.assistant.phrases import brl

        self.assertEqual(
            [brl(value) for value in (Decimal("1234567.8"), 0.1, -5)], ["R$ 1.234.567,80", "R$ 0,10", "R$ -5,00"]
        )


if __name__ == "__main__":
    unittest.main()
