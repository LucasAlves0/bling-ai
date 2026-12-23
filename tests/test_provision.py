"""Decisões do provisionamento que não dependem do PostgreSQL."""

import contextlib
import io
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import psycopg
from isolation import block_external_access
from test_database_config import PASSWORD, settings

from app.config import AdminDatabase, ApiDatabase, WorkerDatabase
from ops import provision
from ops.server import OpsError

block_external_access()


class ProvisionTests(unittest.TestCase):
    def refused(self, items: list, reason: str, user: str = "bling_ai") -> None:
        # Sem `execute`: qualquer comando enviado antes da recusa faria o teste falhar.
        connection = SimpleNamespace(info=SimpleNamespace(user=user, password="senha-do-administrador"))
        with self.assertRaisesRegex(OpsError, reason) as caught:
            provision.provision_roles(connection, items)
        self.assertNotIn(PASSWORD, str(caught.exception))

    def test_shared_passwords_are_refused(self):
        self.refused([settings(ApiDatabase), settings(WorkerDatabase)], "senha diferente")
        self.refused([settings(ApiDatabase, POSTGRES_API_PASSWORD="senha-do-administrador")], "senha diferente")

    def test_administrator_cannot_be_an_application_role(self):
        self.refused([settings(ApiDatabase)], "POSTGRES_USER", user="bling_ai_api")

    def test_generated_lines_are_different_and_complete(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            provision.main(["--senhas"])
        lines = dict(line.split("=", 1) for line in output.getvalue().splitlines() if "=" in line)
        self.assertEqual(set(lines), {kind.credential_variable for kind in (AdminDatabase, *provision.ROLES)})
        self.assertEqual(len(set(lines.values())), 5)

    def test_problems_are_explained_without_a_traceback(self):
        missing = patch("app.config.load_database_settings", return_value=None)
        with missing, self.assertRaisesRegex(SystemExit, "POSTGRES_PASSWORD"):
            provision.main([])
        for failure, shown in (
            (OpsError("outro servidor"), "outro servidor"),
            (psycopg.OperationalError(PASSWORD), "indisponível"),
        ):
            configured = patch.object(provision, "require_database_settings", side_effect=settings)
            failing = patch.object(provision, "Server", side_effect=failure)
            with self.subTest(shown=shown), configured, failing, self.assertRaisesRegex(SystemExit, shown) as caught:
                provision.main([])
            self.assertNotIn(PASSWORD, str(caught.exception))


if __name__ == "__main__":
    unittest.main()
