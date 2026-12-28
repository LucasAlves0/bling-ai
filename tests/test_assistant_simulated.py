"""O provedor simulado: as frases que a demonstração e os testes usam viram as propostas esperadas."""

import unittest

from app.assistant.contracts import Message, Prompt, Speaker, ToolProposed
from app.assistant.simulated import GENERAL, HELLO, SimulatedProvider, propose
from app.assistant.tools import REGISTRY


class ProposalTests(unittest.TestCase):
    def test_a_phrase_becomes_a_lookup(self):
        orders, total, product, missing, *_ = REGISTRY
        cases = (
            ("Quais pedidos foram registrados entre 1 e 7 de dezembro de 2026?", orders, "2026-12-01", "2026-12-07"),
            ("Pedidos de 01/12/2026 a 07/12/26", orders, "2026-12-01", "2026-12-07"),
            ("Quanto vendemos entre 28 de novembro e 2 de dezembro de 2026?", total, "2026-11-28", "2026-12-02"),
            ("Total de vendas em 2026-12-05", total, "2026-12-05", "2026-12-05"),
        )
        for text, name, start, end in cases:
            with self.subTest(text=text):
                found = propose(text, list(REGISTRY))
                self.assertEqual(
                    (found.name, found.arguments["data_inicial"], found.arguments["data_final"]), (name, start, end)
                )
        self.assertEqual(propose("Quanto vendemos hoje?", [total]).arguments["periodo"], "hoje")
        self.assertEqual(propose("Pedidos cancelados este mês", [orders]).arguments["grupo"], "canceladas")
        self.assertEqual(propose("Tem estoque do código 0012-A?", list(REGISTRY)).arguments["codigo"], "0012-A")
        self.assertEqual(
            propose("Tem borracha de geladeira?", [product]).arguments["descricao"], "borracha de geladeira"
        )
        self.assertEqual(propose("Como está o estoque?", [missing]).arguments, {"falta": "produto"})
        self.assertEqual(propose("Bom dia", list(REGISTRY)), HELLO)
        self.assertEqual(propose("A máquina não centrifuga", list(REGISTRY)), GENERAL)

    def test_a_phrase_continues_the_lookup_before(self):
        orders, total, product, *_ = REGISTRY
        made = [
            Message(Speaker.PERSON, "x"),
            Message(Speaker.ASSISTANT, f"[A aplicação respondeu com a consulta {orders}, de"),
        ]
        found = propose("E os cancelados?", list(REGISTRY), made)
        self.assertEqual(
            (found.name, found.arguments["continua"], found.arguments["grupo"]), (orders, True, "canceladas")
        )
        self.assertIsNone(found.arguments["data_inicial"])
        self.assertEqual(propose("E o total?", list(REGISTRY), made).name, total)
        self.assertEqual(propose("E na outra?", list(REGISTRY), made).arguments["unidade"], "outra")
        self.assertFalse(propose("Pedidos cancelados", list(REGISTRY), made).arguments["continua"])
        asked = [
            Message(Speaker.PERSON, "Pedidos cancelados"),
            Message(Speaker.ASSISTANT, "Qual período devo consultar?"),
        ]
        found = propose("Entre 1 e 7 de dezembro de 2026", list(REGISTRY), asked)
        self.assertEqual((found.arguments["grupo"], found.arguments["data_final"]), ("canceladas", "2026-12-07"))
        stock = propose("Tem retentor em estoque na Norte?", [product]).arguments
        self.assertEqual((stock["descricao"], stock["unidade"]), ("retentor", "Norte"))

    def test_what_was_not_offered_is_never_proposed(self):
        for text in ("Quanto vendemos em 2026-12-01?", "Pedidos de 2026-12-01", "Código 0012", "Ver o estoque"):
            self.assertIsInstance(propose(text, []), str)


class StreamTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_stream_always_ends_and_counts(self):
        for text, tools in (("Oi", ()), ("Total em 2026-12-01", tuple(tool.spec for tool in REGISTRY.values()))):
            prompt = Prompt("Seja breve.", (Message(Speaker.PERSON, text),), tools)
            events = [event async for event in SimulatedProvider().stream("x", prompt, seconds=1)]
            self.assertGreater(events[-1].usage.input_tokens, 0)
            self.assertEqual(sum(isinstance(event, ToolProposed) for event in events), bool(tools))


if __name__ == "__main__":
    unittest.main()
