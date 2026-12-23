"""Proteções do backup que não dependem do PostgreSQL."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from isolation import block_external_access
from test_database_config import settings

from app.config import AdminDatabase, DatabaseConfigurationError
from ops import backup
from ops.server import OpsError

block_external_access()


def server(**values) -> SimpleNamespace:
    """Sem conexão: uma recusa que dependesse do servidor falharia aqui."""
    return SimpleNamespace(settings=settings(AdminDatabase, **values), identifier="1")


class BackupProtectionTests(unittest.TestCase):
    def test_only_disposable_names_are_accepted(self):
        for name in ("bling_ai", "postgres", "bling_ai_restore_", "x_restore_1; DROP", "X_restore_1", "bling_ai_test"):
            with self.subTest(name=name), self.assertRaisesRegex(OpsError, "formato"):
                backup.discard(server(), name)
        with self.assertRaisesRegex(OpsError, "em uso"):
            # Depois de adotado, um banco restaurado passa a ser o banco em uso.
            backup.discard(server(db="bling_ai_restore_1"), "bling_ai_restore_1")

    def test_production_and_remote_servers_are_refused(self):
        production = {"APP_ENV": "production", "sslmode": "verify-full"}
        for values in (production, {"host": "banco.exemplo.example"}):
            with (
                self.subTest(values=values),
                patch.object(backup.shutil, "which") as docker,
                self.assertRaisesRegex(OpsError, "produção"),
            ):
                backup.Server(settings(AdminDatabase, **values), "bling-ai-test")
            docker.assert_not_called()

    def test_changed_or_incomplete_backup_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            dump, manifest = path / backup.DUMP, path / backup.MANIFEST
            dump.write_bytes(b"conteudo")
            with self.assertRaisesRegex(OpsError, "Informe a pasta"):
                backup._read_manifest(path)
            empty, filled = {"linhas": 0, "resumo": "0"}, {"linhas": 2, "resumo": "9"}

            def content(without: object, **changes) -> dict:
                tables = {"public.users": filled, "public.sessions": empty} | changes.pop("tables", {})
                return {
                    "formato": 4,
                    "sha256": backup._sha256(dump),
                    "sem_dados": without,
                    "conteudo": {"tabelas": tables},
                } | changes

            def read(value: object) -> dict:
                manifest.write_text(json.dumps(value), encoding="utf-8")
                return backup._read_manifest(path)

            correct = content(["public.sessions"])
            self.assertEqual(read(correct), correct)
            before_sessions = content([], conteudo={"tabelas": {"public.users": filled}})
            self.assertEqual(read(before_sessions), before_sessions)
            # Só a lista escrita no código vale: declarar outra tabela esconderia a falta dos dados dela.
            for without, tables in (
                (["public.sessions", "public.users"], {"public.users": empty}),
                (["public.users"], {}),
                ([], {}),
                (["public.sessions"], {"public.sessions": filled}),
            ):
                with self.subTest(without=without), self.assertRaisesRegex(OpsError, "não declara corretamente"):
                    read(content(without, tables=tables))
            with self.assertRaisesRegex(OpsError, "outra versão"):
                read(content(["public.sessions"], formato=3))
            read(correct)
            dump.write_bytes(b"conteudo alterado")
            with self.assertRaisesRegex(OpsError, "alterado"):
                backup._read_manifest(path)
            manifest.write_text("[]", encoding="utf-8")
            with self.assertRaisesRegex(OpsError, "Informe a pasta"):
                backup._read_manifest(path)

    def test_differences_are_listed_by_name(self):
        before = {"tabelas": {"a": 1, "b": 1}, "estrutura": {"indices": {"i": "x"}}}
        after = {"tabelas": {"a": 2, "c": 1}, "estrutura": {"indices": {}}}
        self.assertEqual(backup.differences(before, before), [])
        self.assertEqual(backup.differences(before, after), ["tabelas: a", "tabelas: b", "tabelas: c", "indices: i"])

    def test_missing_requirements_are_explained(self):
        missing = patch("app.config.load_database_settings", return_value=None)
        for command, variable in (("create", "POSTGRES_BACKUP_PASSWORD"), ("discard x", "POSTGRES_PASSWORD")):
            with self.subTest(command=command), missing, self.assertRaisesRegex(SystemExit, variable):
                backup.main(command.split())
        without_docker = patch.object(backup.shutil, "which", return_value=None)
        with without_docker, self.assertRaisesRegex(OpsError, "Docker"):
            backup.Server(settings(AdminDatabase), "bling-ai-test")
        with self.assertRaisesRegex(OpsError, "conectar"):
            backup.connect(settings())

    def test_file_errors_are_explained_without_a_traceback(self):
        failing = patch.object(backup, "require_database_settings", side_effect=PermissionError("C:/pasta/privada"))
        with failing, self.assertRaisesRegex(SystemExit, "PermissionError") as caught:
            backup.main(["create"])
        self.assertNotIn("privada", str(caught.exception))
        invalid = patch.object(backup, "require_database_settings", side_effect=DatabaseConfigurationError("motivo"))
        with invalid, self.assertRaisesRegex(SystemExit, "motivo"):
            backup.main(["create"])


if __name__ == "__main__":
    unittest.main()
