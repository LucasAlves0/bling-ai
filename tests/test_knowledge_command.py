"""O ensaio antes de ligar: `python -m app.knowledge check`, sem banco."""

import contextlib
import io
import unittest
from datetime import UTC, datetime
from unittest.mock import patch

from app.config import AccessSettings, KnowledgeSettings
from app.knowledge import __main__ as command
from tests.knowledge_shelf import FIXTURES

NOW = datetime(2026, 12, 9, 12, tzinfo=UTC)  # as publicações fictícias têm data: o relógio de verdade as venceria
KEY = (FIXTURES / "trusted-key.txt").read_text("ascii").strip()


class CheckTests(unittest.TestCase):
    def run_with(self, *arguments: str, **values) -> tuple[str, object]:
        settings = KnowledgeSettings(_env_file=None, **({"enabled": True, "keys": KEY, "synthetic": True} | values))
        said, code = io.StringIO(), 0
        with (
            patch.object(command, "load_knowledge_settings", return_value=settings),
            patch.object(command, "load_access_settings", return_value=AccessSettings(_env_file=None)),
            patch.object(command, "datetime") as clock,
            contextlib.redirect_stdout(said),
        ):
            clock.now.return_value = NOW
            try:
                command.main(list(arguments))
            except SystemExit as stopped:
                code = stopped.code
        return said.getvalue(), code

    def test_a_good_publication_is_described_without_its_records(self):
        said, code = self.run_with("check", folder=FIXTURES / "first", exploratory_folder=FIXTURES / "exploratory")
        self.assertEqual(code, 0, said)
        self.assertIn("Verificados: publicação", said)
        self.assertIn("Candidatos: publicação", said)
        for secret in ("0012345678", "LAV-0012", "syn-alfa"):
            self.assertNotIn(secret, said)

    def test_each_problem_has_its_code_and_fails(self):
        for values, code in (
            ({"synthetic": False}, "SYNTHETIC_FORBIDDEN"),
            ({"keys": "A" * 43 + "="}, "UNTRUSTED_KEY"),
        ):
            with self.subTest(code):
                said, ended = self.run_with("check", folder=FIXTURES / "first", **values)
                self.assertEqual(ended, 1)
                self.assertIn(code, said)

    def test_nothing_configured_is_not_a_failure(self):
        said, code = self.run_with("check", enabled=False)
        self.assertEqual(code, 0)
        self.assertIn("desligada", said)
        self.assertIn("sem pasta configurada", said)

    def test_folders_without_a_key_are_a_configuration_error(self):
        _, code = self.run_with("check", folder=FIXTURES / "first", keys="")
        self.assertIn("KNOWLEDGE_KEYS", str(code))


if __name__ == "__main__":
    unittest.main()
