"""A consulta do chat à base técnica, sem banco: o que ela confere, diz, guarda e recusa. E a prova que venceu."""

import contextlib
import unittest
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import patch

from app.access.context import Identity
from app.access.permissions import Access, Permission, Role
from app.assistant import proof, technical, tools
from app.assistant.proof import Proof
from app.assistant.technical import TECHNICAL
from app.assistant.tools import Outcome
from app.config import AccessSettings, KnowledgeConfigurationError, KnowledgeSettings, load_knowledge_settings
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


class ProofTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_proof_ends_with_the_publication_it_came_from(self):
        operation = SimpleNamespace(session=None, access=SELLER)
        for now, base, holds in (
            (standing, STANDING.id, True), (standing, uuid.uuid4(), False), (nothing, STANDING.id, False),
            (standing, None, False),
        ):  # fmt: skip
            with self.subTest(base=base, now=now.__name__), patch.object(proof, "current", now):
                self.assertIs(await proof.holds(operation, Proof(Permission.USE_CHAT, None, base=base)), holds)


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
