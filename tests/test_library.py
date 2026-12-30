"""A biblioteca sem banco: como um documento vira trechos, o que uma pergunta procura e o que um vetor pode fazer."""

import math
import random
import time
import unittest

import httpx
from pydantic import ValidationError

from app.access.team import TeamRefused
from app.assistant import library as reading
from app.assistant import technical, tools
from app.assistant.context import Before, Lookup
from app.assistant.library import LIBRARY, understood
from app.assistant.simulated import propose
from app.assistant.tools import REGISTRY
from app.config import AccessSettings, KnowledgeConfigurationError, KnowledgeSettings
from app.knowledge.embeddings import LocalEmbedder, NoMeaning, closest, packed
from app.knowledge.library import Kind, fused, read_text
from app.knowledge.passages import Wanted, codes_in, excerpt, split, wanted

PROCEDURE = """# Troca de peça com defeito

## Prazo
O cliente tem 7 dias para trocar uma peça queimada. Peça a nota fiscal.

## Peça elétrica
Placa e módulo só voltam com o laudo do técnico.
"""


class PassageTests(unittest.TestCase):
    def test_each_section_is_a_passage_with_its_title(self):
        found = split([PROCEDURE], numbered=False)
        self.assertEqual([one.section for one in found], ["Prazo", "Peça elétrica"])
        self.assertTrue(found[0].body.startswith("O cliente tem 7 dias"))
        self.assertIsNone(found[0].page)

    def test_a_page_keeps_its_number_and_the_section_goes_on(self):
        texts = "1. Instalação\nNivele o aparelho.", "Ligue na tensão.", "2. Limpeza\nLave o filtro.", "Seque bem."
        pages = [f"Manual fictício LX\n{text}\nPágina {n} de 4" for n, text in enumerate(texts, 1)]
        first, *found = split(pages, numbered=True)
        self.assertEqual((first.page, first.body), (1, "Manual fictício LX"))  # o cabeçalho repetido fica uma vez só
        self.assertEqual([one.page for one in found], [1, 2, 3, 4])
        self.assertEqual([one.section for one in found], ["1. Instalação"] * 2 + ["2. Limpeza"] * 2)
        self.assertNotIn("Manual fictício", " ".join(one.body for one in found))
        self.assertNotIn("de 4", " ".join(one.body for one in found))

    def test_nothing_is_lost_and_no_passage_is_too_long(self):
        text = " ".join(f"Frase número {n} do documento." for n in range(400))
        found = split([text], numbered=False)
        self.assertTrue(all(len(one.body) <= 1200 for one in found))
        self.assertEqual(" ".join(one.body for one in found).split(), text.split())
        self.assertEqual("".join(one.body for one in split(["x" * 5000], numbered=False)), "x" * 5000)

    def test_what_changes_from_page_to_page_is_not_a_border(self):
        pages = [f"Peça {n}\nCódigo: 32601234{n}\nTexto {'abcd'[n]}.\nDESLIGUE DA TOMADA\n{n + 1}/4" for n in range(4)]
        found = split(pages, numbered=True)
        self.assertEqual({code for one in found for code in one.codes}, {f"32601234{n}" for n in range(4)})
        text = "\n".join(one.body for one in found)
        self.assertEqual((text.count("DESLIGUE"), text.count("/4"), text.count("Peça")), (1, 0, 4))

    def test_every_line_stays_in_the_text_or_in_the_title(self):
        texts = (
            "COMO TROCAR A BOMBA\n1. Desligue a máquina\n2. Feche o registro\n3. Solte a mangueira",
            "1. Desligue a máquina\n\n2. Feche o registro\n\nEspere cinco minutos.\n\n3. Solte a mangueira",
            "ATENÇÃO\nDESLIGUE DA TOMADA\nAntes de abrir o painel, espere.\nNÃO MOLHE A PLACA",
            "## Bomba\n## Correia\nMeça a correia velha.\n### Tabela\n#### Medidas\nVeja o anexo.\n## Fim",
            "2 Parafusos M4\n4 Arruelas de aço\n10 Presilhas\nGuarde tudo.",
            "## " + "Um título longo demais para caber " * 6 + "\nTexto.",
        )
        for text in texts:
            found = split([text], numbered=False)
            kept = "\n".join(f"{one.section or ''}\n{one.body}" for one in found)
            for line in text.split("\n"):
                with self.subTest(line):
                    self.assertIn(" ".join(line.strip("# ").split()), kept)
        (steps,) = split([texts[0]], numbered=False)
        self.assertEqual((steps.section, steps.body.count("\n")), ("COMO TROCAR A BOMBA", 2))

    def test_a_title_inside_another_says_where_it_is(self):
        found = split(["Capa\n\n## Bomba\n### Troca\nSolte o painel.\n### Teste\nLigue."], numbered=False)
        self.assertEqual([one.section for one in found], [None, "Bomba › Troca", "Teste"])

    def test_a_title_alone_at_the_end_of_a_page_goes_on(self):
        found = split(["Leia tudo.\n2. Limpeza", "Lave o filtro."], numbered=True)
        self.assertEqual([(one.page, one.section) for one in found], [(1, None), (2, "2. Limpeza")])
        self.assertIn("2. Limpeza", found[0].body)

    def test_a_code_only_in_the_title_is_found(self):
        (one,) = split(["## Bomba W10-884\nSolte os dois parafusos."], numbered=False)
        self.assertEqual(one.codes, ["W10884"])

    def test_a_title_in_the_middle_does_not_make_a_passage_without_limit(self):
        text = "Uma frase comum do manual. " * 200 + "\nLIMPEZA\nLave o filtro."
        self.assertLessEqual(max(len(one.body) for one in split([text], numbered=False)), 1200)

    def test_a_line_made_to_be_slow_is_not(self):
        for line in ("# " + "#" * 399_000 + "x", "# " + " " * 399_000 + "x", "1" * 399_000, "A" * 399_000):
            began = time.perf_counter()
            split([line], numbered=False)
            self.assertLess(time.perf_counter() - began, 3)
        self.assertEqual(split(["## Prazo ##\nSete dias."], numbered=False)[0].section, "Prazo")

    def test_the_text_has_nothing_hidden(self):
        (one,) = split(["Serve\u202e no\u200b modelo\x07 LAV-0012"], numbered=False)
        self.assertEqual(one.body, "Serve no modelo LAV-0012")

    def test_a_measure_is_not_a_code(self):
        self.assertEqual(
            codes_in("Bomba 326077439 e W10-884 em 127V, 60Hz, 7 dias, 10-12-2026"), ["326077439", "W10884"]
        )

    def test_the_excerpt_is_a_piece_of_the_text(self):
        body = " ".join(f"Assunto {n} sem relação nenhuma com a pergunta feita." for n in range(20))
        body += " A garantia cobre 90 dias. O cliente traz a nota."
        found = excerpt(body, wanted("garantia em dias"))
        self.assertFalse(found.whole)
        self.assertIn("A garantia cobre 90 dias.", found.text)
        self.assertIn(found.text.strip("… "), body)
        self.assertLess(len(found.text), 500)

    def test_only_text_enters_as_text(self):
        for content in (b"\xff\xfe\x00", b"a\0b", b"   \n"):
            with self.subTest(content), self.assertRaises(TeamRefused):
                read_text(content)
        self.assertEqual(read_text("\ufeffOlá".encode()), "Olá")


class WantedTests(unittest.TestCase):
    def test_what_people_say_and_what_the_paper_says(self):
        (rubber,) = wanted("a borracha").groups
        self.assertIn("gaxeta", rubber)
        self.assertEqual(wanted("Existe algum procedimento interno para isso?").groups, ())
        self.assertEqual(wanted("troca de peça queimada").needed, 2)
        self.assertEqual(Wanted(tuple((str(n),) for n in range(5))).needed, 3)

    def test_the_application_reads_the_filters(self):
        found = understood("O que o manual da geladeira Consul diz sobre a borracha?", None, None)
        self.assertEqual(
            (found.only.kind, found.only.category, found.only.brand), (Kind.MANUAL, "refrigerator", "consul")
        )
        self.assertEqual(len(found.asked.groups), 1)
        found = understood("O manual da LAV-0012 fala da bomba?", "bomba", None)
        self.assertEqual(found.asked.codes, ("LAV0012",))  # o modelo deixou o código de fora, e a aplicação não

    def test_words_nobody_said_are_not_searched(self):
        found = understood("Qual o prazo para trocar?", "senha do cofre", None)
        self.assertNotIn(("senha",), found.asked.groups)
        self.assertEqual(found.asked.text, "Qual o prazo para trocar?")

    def test_this_is_what_the_conversation_was_about(self):
        before = Lookup(LIBRARY, technical=(("texto", "troca de peça queimada"),))
        found = understood("E tem manual disso?", None, before)
        self.assertEqual((found.reused, found.asked.needed), (("assunto",), 2))
        self.assertEqual(Lookup(LIBRARY, technical=reading.kept(found)).technical[0][1], "troca de peça queimada")

    def test_the_tool_only_goes_when_it_could_be_used(self):
        allowed = tuple(tool.spec for tool in REGISTRY.values())
        names = lambda text: {one.name for one in tools.narrowed(allowed, text, Before())}  # noqa: E731
        self.assertNotIn(LIBRARY, names("Quanto vendemos ontem?"))
        self.assertNotIn(LIBRARY, names("A 0012345678 serve na LAV-0012?"))
        for text in ("Qual o prazo para trocar uma peça queimada?", "A loja aceita peça de segunda mão?"):
            self.assertIn(LIBRARY, names(text))
        # Depois de outra consulta, começar com “a” ou “o” não faz da pergunta uma continuação.
        for before in (Lookup(technical.TECHNICAL), Lookup(tools.PRODUCT)):
            for text in ("A loja aceita peça de segunda mão?", "O cliente tem quantos dias para trocar?"):
                found = {one.name for one in tools.narrowed(allowed, text, Before(before))}
                self.assertIn(LIBRARY, found, (before.tool, text))
        self.assertNotIn(tools.TOTAL, names("Qual o procedimento interno para devolução?"))
        self.assertLess(len(repr(REGISTRY[LIBRARY].spec)) / 4, 250)

    def test_who_answers_each_question(self):
        names = tuple(REGISTRY)
        for text, tool in (
            ("Existe um procedimento interno para devolução?", LIBRARY),
            ("O manual diz como limpar o filtro?", LIBRARY),
            ("Quanto tempo tem a garantia da peça?", LIBRARY),
            ("Qual o prazo para trocar uma peça queimada?", LIBRARY),
            ("A 0012345678 serve na LAV-0012?", technical.TECHNICAL),
            ("Qual a diferença entre a 127 V e a 220 V na LAV-0012?", technical.TECHNICAL),
        ):
            with self.subTest(text):
                self.assertEqual(propose(text, names).name, tool)
        self.assertTrue(technical.asks_source("Qual manual sustenta essa informação?"))
        self.assertFalse(technical.asks_source("Qual manual fala da bomba?"))
        before = Lookup(technical.TECHNICAL, technical=(("assunto", "compatibilidade"), ("peca", "0012345678")))
        self.assertTrue(technical.asks_source("Qual manual confirma que a 0012345678 serve?", before))
        self.assertFalse(technical.asks_source("Qual manual confirma que a 0099887766 serve?", before))


class MeaningTests(unittest.IsolatedAsyncioTestCase):
    def embedder(self, answer) -> LocalEmbedder:
        return LocalEmbedder("http://127.0.0.1:11434", "ficticio", 0.5, httpx.MockTransport(answer))

    def test_the_closest_and_only_above_the_cut(self):
        asked = packed([1, 0])
        known = [
            ("igual", packed([5, 0])),
            ("perto", packed([1, 0.5])),
            ("longe", packed([0, 1])),
            ("outro", packed([1])),
        ]
        self.assertEqual([key for key, _ in closest(asked, known, 0.5, 5)], ["igual", "perto"])
        self.assertEqual(fused(["a", "b"], ["b", "c"])[0], "b")

    def test_a_byte_for_each_number_is_enough(self):
        draw = random.Random(3)  # noqa: S311
        for _ in range(50):
            one, other = ([draw.gauss(0, 1) for _ in range(384)] for _ in range(2))
            other = [a * 0.6 + b * 0.8 for a, b in zip(one, other, strict=True)]
            exact = math.sumprod(one, other) / math.sqrt(math.sumprod(one, one) * math.sumprod(other, other))
            ((_, found),) = closest(packed(one), [("x", packed(other))], 0.0, 1)
            self.assertAlmostEqual(found, exact, delta=0.005)

    async def test_the_server_receives_the_texts(self):
        def answer(request: httpx.Request) -> httpx.Response:
            self.assertEqual((request.url.path, request.url.host), ("/api/embed", "127.0.0.1"))
            return httpx.Response(200, json={"embeddings": [[3, 4], [0, 2]]})

        found = await self.embedder(answer).embed(["um", "dois"])
        self.assertEqual(found, [packed([0.6, 0.8]), packed([0, 1])])

    async def test_anything_else_is_no_meaning(self):
        def down(_):
            raise httpx.ConnectError("fora")

        for answer in (
            down,
            lambda _: httpx.Response(500),
            lambda _: httpx.Response(307, headers={"location": "http://fora.test/"}),
            lambda _: httpx.Response(200, text="olá"),
            lambda _: httpx.Response(200, json={"embeddings": []}),
            lambda _: httpx.Response(200, json={"embeddings": [["x"]]}),
            lambda _: httpx.Response(200, json={"embeddings": [[0, 0]]}),
            lambda _: httpx.Response(200, json=[]),
        ):
            with self.assertRaises(NoMeaning):
                await self.embedder(answer).embed(["segredo da loja"])

    def test_the_address_is_this_computer(self):
        access = AccessSettings(_env_file=None)
        good = {
            "enabled": True,
            "embeddings_url": "http://127.0.0.1:11434",
            "embeddings_model": "bge",
            "embeddings_cut": 0.5,
        }
        KnowledgeSettings(_env_file=None, **good).check(access)
        self.assertEqual(KnowledgeSettings(_env_file=None, **good).embedder().name, "bge")
        self.assertIsNone(KnowledgeSettings(_env_file=None, enabled=True).embedder())
        for change in (
            {"embeddings_url": "http://10.0.0.2:11434"}, {"embeddings_url": "https://api.example.test:443"},
            {"embeddings_url": "http://127.0.0.1"}, {"embeddings_url": "http://127.0.0.1:1@fora.test:80"},
            {"embeddings_url": "http://localhost:11434"}, {"embeddings_model": ""}, {"embeddings_cut": None},
            {"embeddings_model": "bge:cloud"},
        ):  # fmt: skip
            with self.subTest(change), self.assertRaises(KnowledgeConfigurationError):
                KnowledgeSettings(_env_file=None, **(good | change)).check(access)
        with self.assertRaises(ValidationError):
            KnowledgeSettings(_env_file=None, **(good | {"embeddings_cut": 1.5}))


if __name__ == "__main__":
    unittest.main()
