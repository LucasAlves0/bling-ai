"""A comparação de modelos pagos, sem rede e sem gastar: quem responde é um servidor de mentira."""

import contextlib
import io
import json
import logging
import unittest
from unittest.mock import patch

import httpx2

from app.assistant.catalog import CATALOG
from ops.evaluation.real import MODELS, main

KEY = "chave-ficticia-que-nao-aparece"
BY = ("--autorizado-por", "Quem decide")


class RealCommandTests(unittest.TestCase):
    def setUp(self) -> None:
        self.asked: list[httpx2.Request] = []

    def respond(self, request: httpx2.Request) -> httpx2.Response:
        self.asked.append(request)
        return httpx2.Response(401, json={"error": {"type": "authentication_error", "message": KEY}})

    def call(self, *arguments: str, key: str = KEY) -> tuple[int, str]:
        said = io.StringIO()
        with (
            contextlib.redirect_stdout(said),
            contextlib.redirect_stderr(said),
            patch("getpass.getpass", lambda _: key),
        ):
            try:
                code = main(list(arguments), httpx2.MockTransport(self.respond))
            except SystemExit as left:
                code = left.code
        return code, said.getvalue()

    def test_nothing_leaves_without_a_name_a_ceiling_and_a_key(self) -> None:
        model = "anthropic-haiku-5.5"
        for arguments, key in (
            ((model,), KEY), ((model, "--autorizado-por", " "), KEY), ((model, *BY), " "),
            (("anthropic-sonnet-5.6", *BY), KEY), (("simulado", *BY), KEY),
            *(((model, *BY, "--teto", amount), KEY) for amount in ("0", "2.01", "-1", "nan", "inf", "muito")),
        ):  # fmt: skip
            with self.subTest(arguments):
                self.assertEqual(self.call(*arguments, key=key)[0], 2)
        self.assertEqual(self.asked, [])

    def test_each_model_goes_to_its_own_provider_and_the_key_is_never_shown(self) -> None:
        for name, host in (("anthropic-haiku-5.5", "api.anthropic.com"), ("openai-gpt-6-luna", "api.openai.com")):
            with self.subTest(name):
                self.asked.clear()
                code, said = self.call(name, *BY, "--json")
                self.assertEqual(code, 2)
                self.assertTrue(logging.getLogger("uvicorn.error").isEnabledFor(logging.ERROR))
                self.assertIn("Nenhuma chamada foi respondida", said)
                self.assertEqual({one.url.host for one in self.asked}, {host})
                self.assertEqual({json.loads(one.content)["model"] for one in self.asked}, {CATALOG[name].api_name})
                self.assertNotIn(KEY, said)
        self.assertEqual({*MODELS}, {"anthropic-haiku-5.5", "openai-gpt-6-luna"})

    def test_it_stops_before_passing_the_ceiling(self) -> None:
        code, said = self.call("openai-gpt-6-luna", *BY, "--teto", "0,000001")
        self.assertEqual((code, self.asked), (2, []))
        self.assertIn("teto", said)


if __name__ == "__main__":
    unittest.main()
