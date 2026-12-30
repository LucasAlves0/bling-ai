"""A consulta do chat à base técnica, sem banco: o que ela confere, diz, guarda e recusa. E a prova que venceu."""

import contextlib
import unittest
import uuid
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import patch

from app.access.context import Identity
from app.access.links import DepositScope
from app.access.permissions import Access, AccessDenied, Permission, Role
from app.assistant import library, proof, technical, tools
from app.assistant.context import Before, Lookup
from app.assistant.library import LIBRARY
from app.assistant.proof import Proof
from app.assistant.technical import TECHNICAL
from app.assistant.tools import Outcome
from app.config import AccessSettings, KnowledgeConfigurationError, KnowledgeSettings, load_knowledge_settings
from app.knowledge.library import Hit, Kind, Title
from app.products.service import Found, ProductsResponse, ProductView, StockState, StockView
from app.sales_service import Failure, QueryFailed
from tests.knowledge_shelf import FIXTURES, MemoryShelf

NOW = datetime(2026, 12, 29, 12, tzinfo=UTC)
STANDING = SimpleNamespace(id=uuid.uuid4(), published_at=NOW, expires_at=NOW, synthetic=True)
WHO = Identity(uuid.uuid4(), uuid.uuid4())
SELLER = Access(WHO.user_id, WHO.company_id, Role.SELLER)
KEY = (FIXTURES / "trusted-key.txt").read_text("ascii").strip()
NOTHING = dict.fromkeys(("codigo", "outro_codigo", "modelo", "marca", "etiqueta", "erro", "descricao"))


class Using:
    """Quem pergunta, com o perfil de vendedor e um banco que ninguém abre."""

    database = None

    async def access(self) -> Access:
        return SELLER

    async def run(self, _permission, call, *, unit=None):
        return await call(SimpleNamespace(generation=1, only_while=lambda _: contextlib.nullcontext()))


@contextlib.asynccontextmanager
async def nowhere(*_):
    yield SimpleNamespace(session=None, access=SELLER)


async def standing(*_):
    return STANDING


async def nothing(*_):
    return None


class ChatTests(unittest.IsolatedAsyncioTestCase):
    async def ask(self, message: str, *, knowledge: bool = True, now=standing, still=None, **said) -> Outcome:
        shelf = MemoryShelf()
        asked = tools.Asked(Using(), WHO, message, None, NOW, still=still, knowledge=knowledge)
        with (
            patch.object(tools, "company_transaction", nowhere),
            patch.object(tools, "current", now),
            patch.object(tools, "Published", lambda *_: shelf),
        ):
            return await tools.run(TECHNICAL, {"continua": False} | NOTHING | said, asked)

    async def test_an_answer_carries_its_sources_and_the_publication(self):
        found = await self.ask(
            "A AFT-900 serve na LAV-0012 da Syn Alfa 127V? Tem em estoque, e qual o preço?",
            assunto="compatibilidade", codigo="AFT-900", modelo="LAV-0012", marca="Syn Alfa",
        )  # fmt: skip
        self.assertEqual(found.whole.proof.base, STANDING.id)
        shown = str(found.whole.detail)
        for expected in (
            "Fonte: compatibilidade",
            "Verificada, com a condição",
            "Preço e vendas não vêm",
            "estoque ainda não está",
        ):
            self.assertIn(expected, shown)
        self.assertTrue(found.whole.body.startswith("Serve com condição"))

    async def test_what_is_missing_is_asked_without_a_proof(self):
        found = await self.ask("A 0012345678 serve?", assunto="compatibilidade", codigo="0012345678")
        self.assertIsNone(found.whole.proof)
        self.assertIn("mais de uma marca", found.whole.body)

    async def test_a_code_nobody_wrote_is_not_looked_up(self):
        found = await self.ask("Essa bomba serve?", assunto="compatibilidade", codigo="AFT-900")
        self.assertEqual(found.whole.body, technical.UNCLEAR)

    async def test_without_a_base_nothing_is_said_about_parts(self):
        for more in ({"knowledge": False}, {"now": nothing}):
            with self.subTest(more):
                found = await self.ask("O que é a AFT-900?", assunto="peca", codigo="AFT-900", **more)
                self.assertEqual(found.whole.body, technical.OUT_OF_USE)
                self.assertIsNone(found.whole.proof)

    async def test_the_model_can_be_turned_off_before_the_reading(self):
        async def withdrawn():
            raise PermissionError

        with self.assertRaises(PermissionError):
            await self.ask("O que é a AFT-900?", assunto="peca", codigo="AFT-900", still=withdrawn)

    async def test_what_changes_with_the_voltage(self):
        for message, model, expected in (
            ("O que muda entre 127V e 220V na LAV-0012 da Syn Alfa?", "LAV-0012", "tensão"),
            ("Qual a diferença entre a peça 127V e a 220V?", None, "etiqueta"),
        ):
            with self.subTest(message):
                found = await self.ask(message, assunto="compatibilidade", modelo=model)
                self.assertIn(expected, found.whole.body)
                self.assertNotIn("Serve", found.whole.body)

    async def stocked(self, message: str, products: object, *found: Found) -> Outcome:
        answers = iter(found)

        async def search(*_):
            return next(answers)

        async def refused(*_):
            raise QueryFailed(Failure.UNAVAILABLE, "O Bling não respondeu.")

        shelf, using = MemoryShelf(), Using()
        asked = tools.Asked(using, WHO, message, products, NOW, knowledge=True)
        said = {"assunto": "compatibilidade", "codigo": "AFT-900", "modelo": "LAV-0012", "marca": "Syn Alfa"}
        with (
            patch.object(tools, "company_transaction", nowhere),
            patch.object(tools, "current", standing),
            patch.object(tools, "Published", lambda *_: shelf),
            patch.object(tools, "find_products", search if found else refused),
        ):
            return await tools.run(TECHNICAL, {"continua": False} | NOTHING | said, asked)

    async def test_the_stock_comes_beside_the_proof_and_never_instead_of_it(self):
        message = "A AFT-900 serve na LAV-0012 da Syn Alfa 127V? Tem em estoque?"
        for count, stale, body, cell in (
            (1, True, "1 de 1 desses códigos está no cadastro", "7"),
            (2, False, "1 de 1 desses códigos está no cadastro", "2 produtos com este código"),
            (0, False, "nenhum produto está cadastrado", "Nenhum produto com este código"),
        ):
            with self.subTest(count):
                found = await self.stocked(message, object(), in_store(count, stale=stale))
                self.assertTrue(found.whole.body.startswith("Serve com condição"))
                self.assertIn(body, found.whole.body)
                self.assertIn(cell, str(found.table))
                self.assertIs("mais de 15 minutos" in str(found.whole.detail), stale)
                self.assertEqual(found.whole.proof.needs, (Permission.USE_CHAT, Permission.VIEW_STOCK))
                self.assertEqual((found.whole.proof.base, found.whole.proof.deposits), (STANDING.id, SCOPE))

    async def test_a_store_that_does_not_answer_keeps_the_technical_answer(self):
        found = await self.stocked("A AFT-900 serve na LAV-0012 da Syn Alfa 127V? Tem em estoque?", object())
        self.assertTrue(found.whole.body.startswith("Serve com condição"))
        self.assertIn("O Bling não respondeu.", str(found.whole.detail))
        self.assertIsNone(found.whole.proof.deposits)


SCOPE = DepositScope(1, True, {})


def in_store(count: int, *, stale: bool) -> Found:
    stock = StockView(estado=StockState.AVAILABLE, disponivel=7, unidades=[])
    products = [
        ProductView(id=str(one), codigo="AFT-900", descricao="Peça fictícia", ativo=True, preco=None, estoque=stock)
        for one in range(count)
    ]
    response = ProductsResponse(
        pagina=1, tem_mais=False, proxima_pagina=None, produtos=products, avisos=[], escopo="Toda a empresa",
        fonte="Bling simulado", simulada=True, estoque_em=NOW, defasado=stale,
    )  # fmt: skip
    return Found(response, SCOPE)


def a_hit(kind: Kind = Kind.MANUAL, **more) -> Hit:
    given = {"title": "Manual fictício LX", "edition": None, "page": 2, "section": "Filtro", "unit": None} | more
    body = "Limpe o filtro com água corrente."
    return Hit(uuid.uuid4(), uuid.uuid4(), 3, kind, body=body, **given)


class LibraryTests(unittest.IsolatedAsyncioTestCase):
    """A resposta da biblioteca, com a busca trocada: o que ela mostra, guarda, avisa e deixa para conferir depois."""

    async def ask(self, message: str, *finds: list[Hit], titles=((), 0), knowledge=True, before=None) -> Outcome:
        answers = iter(finds)

        async def find(*_, **__):
            return next(answers)

        async def listed(*_):
            return list(titles[0]), titles[1]

        async def still():
            self.checked = True

        asked = tools.Asked(Using(), WHO, message, None, NOW, before or Before(), still=still, knowledge=knowledge)
        with (
            patch.object(tools, "company_transaction", nowhere),
            patch.object(tools.shelves, "find", find),
            patch.object(tools.shelves, "titles", listed),
        ):
            return await tools.run(LIBRARY, {"texto": None}, asked)

    async def test_the_passage_is_shown_and_only_the_reference_is_kept(self):
        unit = uuid.uuid4()
        hits = [a_hit(unit=unit, similar=True), a_hit(Kind.PROCEDURE, title="Como atender", section=None)]
        found = await self.ask("O que o manual diz sobre limpar o filtro? A AFT-900 serve na LAV-0012?", hits)
        self.assertTrue(self.checked)
        self.assertIn("água corrente", str(found.table))
        self.assertNotIn("água corrente", found.whole.body + str(found.whole.detail))
        for expected in (library.SIMILAR, library.BOTH, library.NOT_PROOF, library.CONFIDENCE):
            self.assertIn(expected, str(found.whole.detail))
        proof_of = found.whole.proof
        self.assertEqual(proof_of.documents, tuple((one.document, 3) for one in hits))
        self.assertEqual((proof_of.owners, proof_of.units), (frozenset({unit}), frozenset({unit})))

    async def test_another_kind_of_document_is_said_to_be_another(self):
        found = await self.ask("O que o manual diz sobre limpar o filtro?", [], [a_hit(Kind.PROCEDURE)])
        self.assertIn("são de outro tipo", str(found.whole.detail))

    async def test_nothing_found_does_not_say_that_nothing_exists(self):
        found = await self.ask("O que o manual diz sobre limpar o filtro?", [], [])
        self.assertIsNone(found.whole.proof)
        self.assertIn("nenhum manual que fale de", found.whole.body)
        self.assertIn("Isso só diz que ele não está na biblioteca", found.whole.body)

    async def test_the_list_of_documents_says_how_many_were_left_out(self):
        one = Title(uuid.uuid4(), 1, Kind.MANUAL, "Manual fictício LX", "2ª")
        found = await self.ask("Quais manuais existem na biblioteca?", titles=((one,), 12))
        self.assertIn("tem 12 documentos", found.whole.body)
        self.assertIn("Mais 11.", str(found.table))
        self.assertEqual(found.whole.proof.documents, ((one.document, 1),))

    async def test_the_subject_of_the_conversation_is_searched_and_said(self):
        before = Before(Lookup(LIBRARY, technical=(("texto", "limpar o filtro"),)))
        found = await self.ask("E tem algum procedimento da loja para isso?", [a_hit(Kind.PROCEDURE)], before=before)
        self.assertIn("filtro", str(found.whole.detail))
        self.assertEqual(library.kept(library.understood("manual " + "filtro sujo " * 9, None, None))[0][0], "texto")

    async def test_turned_off_there_is_no_library(self):
        found = await self.ask("O que o manual diz sobre limpar o filtro?", knowledge=False)
        self.assertEqual(found.whole.body, technical.OUT_OF_USE)


class ProofTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_proof_ends_with_the_publication_it_came_from(self):
        operation = SimpleNamespace(session=None, access=SELLER)
        for now, base, holds in (
            (standing, STANDING.id, True), (standing, uuid.uuid4(), False), (nothing, STANDING.id, False),
            (standing, None, False),
        ):  # fmt: skip
            with self.subTest(base=base, now=now.__name__), patch.object(proof, "current", now):
                self.assertIs(await proof.holds(operation, Proof(Permission.USE_CHAT, None, base=base)), holds)

    async def test_each_thing_that_was_read_can_end_the_proof(self):
        operation = SimpleNamespace(session=None, access=SELLER)
        document, scope = ((uuid.uuid4(), 1),), replace(SCOPE, whole_company=False, reached=frozenset({uuid.uuid4()}))
        state = {"generation": 1, "rules": 4, "documents": True, "scope": scope}

        def now(name):
            async def answer(*_, **__):
                if state[name] is None:
                    raise AccessDenied
                return state[name]

            return answer

        whole = Proof(Permission.USE_CHAT, 1, scope, rules=4, documents=document)
        self.assertEqual(whole.units, scope.reached)
        with (
            patch.object(proof, "connection_generation", now("generation")),
            patch.object(proof, "number_in_force", now("rules")),
            patch.object(proof.library, "still", now("documents")),
            patch.object(proof, "read_deposit_scope", now("scope")),
        ):
            self.assertTrue(await proof.holds(operation, whole))
            self.assertTrue(await proof.holds(operation, replace(whole, deposits=None)))
            self.assertFalse(await proof.holds(operation, replace(whole, needs=Permission.CURATE)))
            for name, other in (
                ("generation", 2), ("rules", 5), ("documents", False), ("scope", SCOPE), ("scope", None),
            ):  # fmt: skip
                with self.subTest(name, other=other), patch.dict(state, {name: other}):
                    self.assertFalse(await proof.holds(operation, whole))


class SettingsTests(unittest.TestCase):
    def check(self, environment: str = "development", **values) -> None:
        settings = KnowledgeSettings(_env_file=None, **({"enabled": True} | values))
        settings.check(AccessSettings.model_construct(environment=environment))

    def test_a_dangerous_configuration_does_not_start(self):
        folder = FIXTURES / "first"
        for values, words in (
            ({"folder": folder}, "KNOWLEDGE_KEYS"),
            ({"folder": folder, "exploratory_folder": folder, "keys": KEY}, "outra pasta"),
            ({"synthetic": True, "environment": "production"}, "produção"),
        ):
            with self.subTest(words), self.assertRaisesRegex(KnowledgeConfigurationError, words):
                self.check(**values)
        self.check(folder=folder, keys=KEY)
        self.check(enabled=False, synthetic=True, environment="production")

    def test_an_unreadable_key_is_refused_without_showing_it(self):
        typed = patch.dict("os.environ", {"KNOWLEDGE_KEYS": "segredo-digitado"})
        with typed, self.assertRaises(KnowledgeConfigurationError) as caught:
            load_knowledge_settings(None)
        self.assertIn("KNOWLEDGE_KEYS", str(caught.exception))
        self.assertNotIn("segredo", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
