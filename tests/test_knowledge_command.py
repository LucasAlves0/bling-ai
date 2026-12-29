"""O ensaio antes de ligar: `python -m app.knowledge check`, sem banco."""

import contextlib
import io
import unittest
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from app.config import AccessSettings, KnowledgeSettings
from app.knowledge import __main__ as command
from app.knowledge.contract import Channel
from app.knowledge.intake import Result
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

    def with_the_base(self, name: str, results=None, found=None) -> tuple[str, object]:
        """Um banco que ninguém abre: aqui importa o que o comando diz e que ele sempre fecha a conexão."""
        opened = Mock(close=AsyncMock())
        opened.transaction.return_value = AsyncMock()
        with (
            patch.object(command, "require_database_settings"),
            patch.object(command, "Database", return_value=opened),
            patch.object(command, "refresh_all", AsyncMock(return_value=results)),
            patch.object(command, "current", AsyncMock(return_value=found)),
        ):
            said, code = self.run_with(name)
        opened.close.assert_awaited_once()
        return said, code

    def test_a_refusal_is_told_with_its_code_and_fails(self):
        good = {Channel.VERIFIED: (Result.RECEIVED, None), Channel.EXPLORATORY: (Result.OFF, None)}
        self.assertEqual(self.with_the_base("refresh", good), ("Verificados: recebida.\nCandidatos: desligada.\n", 0))
        said, code = self.with_the_base("refresh", good | {Channel.VERIFIED: (Result.REFUSED, "ROLLBACK")})
        self.assertEqual((said.splitlines()[0], code), ("Verificados: recusada (ROLLBACK).", 1))

    def test_the_status_tells_the_publication_and_its_dates(self):
        found = SimpleNamespace(snapshot_id="publicada", received_at=NOW, expires_at=NOW, counts={"parts": 6})
        said, code = self.with_the_base("status", found=found)
        self.assertEqual(code, 0)
        self.assertIn("publicação publicada, recebida em 09/12/2026 12:00", said)
        self.assertIn("parts=6", said)
        self.assertIn("Verificados: nada em vigor.", self.with_the_base("status")[0])

    def test_folders_without_a_key_are_a_configuration_error(self):
        _, code = self.run_with("check", folder=FIXTURES / "first", keys="")
        self.assertIn("KNOWLEDGE_KEYS", str(code))


if __name__ == "__main__":
    unittest.main()
