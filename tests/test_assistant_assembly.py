"""O assistente de verdade, montado pela configuração. Nenhuma chave aqui é de alguém, e nada sai para a rede."""

import os
import unittest
from unittest.mock import patch

import httpx2
from pydantic import SecretStr

from app.assistant.assembly import PROVIDERS, assemble
from app.assistant.contracts import Message, Prompt, ProviderFailed, Speaker
from app.config import (
    AccessSettings,
    AssistantConfigurationError,
    AssistantSettings,
    BlingSettings,
    KnowledgeSettings,
    WebConfigurationError,
    WebSearchSettings,
)

KEY = "chave-ficticia"


def build(web: str = "", reads: str = "", environment: str = "development", **assistant):
    return assemble(
        AssistantSettings(_env_file=None, **assistant),
        AccessSettings(_env_file=None, APP_ENV=environment),
        BlingSettings(_env_file=None, reads=reads),
        KnowledgeSettings(_env_file=None),
        WebSearchSettings(_env_file=None, search_url=web),
    )


class AssemblyTests(unittest.TestCase):
    def test_a_key_or_a_searcher_alone_turns_nothing_on(self) -> None:
        self.assertIsNone(build())
        self.assertIsNone(build(anthropic_key=KEY, openai_key=KEY, web="http://127.0.0.1:8088"))

    def test_only_the_providers_with_a_key_are_mounted(self) -> None:
        for names in (("anthropic",), ("openai",), ("anthropic", "openai")):
            with self.subTest(names):
                made = build(enabled=True, **{f"{name}_key": KEY for name in names})
                self.assertEqual(made.providers, set(names))
                self.assertFalse(made.simulated)
                self.assertFalse(made.searches)

    def test_the_searcher_comes_only_from_the_server(self) -> None:
        self.assertTrue(build(enabled=True, openai_key=KEY, web="http://127.0.0.1:8088").searches)
        with self.assertRaises(WebConfigurationError):
            build(web="http://busca.exemplo.com.br")

    def test_each_source_follows_what_bling_reads(self) -> None:
        for reads, products, sold, erp in (
            ("", False, False, False), ("cadastro", False, False, False), ("cadastro,estoque", True, False, False),
            ("pedidos", False, True, True), ("financeiro", False, False, True),
        ):  # fmt: skip
            with self.subTest(reads):
                made = build(enabled=True, openai_key=KEY, reads=reads)
                self.assertEqual((made._products is not None, made._sold is not None, made._erp), (products, sold, erp))

    def test_it_does_not_start_in_production_or_without_a_key(self) -> None:
        for environment, keys in (("production", {"openai_key": KEY}), ("development", {})):
            with self.subTest(environment), self.assertRaises(AssistantConfigurationError) as refused:
                build(enabled=True, environment=environment, **keys)
            self.assertNotIn(KEY, str(refused.exception))

    def test_the_settings_never_show_a_key(self) -> None:
        self.assertNotIn(KEY, repr(AssistantSettings(_env_file=None, enabled=True, openai_key=KEY)))


class AddressTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_environment_cannot_send_the_key_somewhere_else(self) -> None:
        asked: list[httpx2.Request] = []

        def respond(request: httpx2.Request) -> httpx2.Response:
            asked.append(request)
            return httpx2.Response(401, json={"error": {"type": "authentication_error", "message": "não"}})

        away = {"OPENAI_BASE_URL": "https://outro.example/v1", "ANTHROPIC_BASE_URL": "https://outro.example"}
        prompt = Prompt("regras", (Message(Speaker.PERSON, "oi"),), max_output_tokens=10)
        with patch.dict(os.environ, away):
            for make in PROVIDERS.values():
                with self.assertRaises(ProviderFailed):
                    async for _ in make(SecretStr(KEY), httpx2.MockTransport(respond)).stream(
                        "um-modelo", prompt, seconds=5
                    ):
                        pass
        self.assertEqual({one.url.host for one in asked}, {"api.anthropic.com", "api.openai.com"})


if __name__ == "__main__":
    unittest.main()
