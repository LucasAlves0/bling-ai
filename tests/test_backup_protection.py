"""Proteções do backup que não dependem do PostgreSQL."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from isolation import block_external_access
from test_database_config import settings

from ops import backup

block_external_access()


class BackupProtectionTests(unittest.TestCase):
    def test_only_disposable_names_are_accepted(self):
        for name in ("bling_ai", "postgres", "bling_ai_restore_", "x_restore_1; DROP", "X_restore_1", "bling_ai_test"):
            with self.subTest(name=name), self.assertRaises(backup.BackupError):
                backup.discard(settings(), name)
        with self.assertRaises(backup.BackupError):
            # Depois de adotado, um banco restaurado passa a ser o banco em uso.
            backup.discard(settings(db="bling_ai_restore_1"), "bling_ai_restore_1")

    def test_changed_or_incomplete_backup_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder, "copia.dump")
            file.write_bytes(b"conteudo")
            with self.assertRaisesRegex(backup.BackupError, "ausente"):
                backup._read_manifest(file)
            manifest = {"formato": 1, "sha256": backup._sha256(file)}
            file.with_suffix(".json").write_text(json.dumps(manifest), encoding="utf-8")
            self.assertEqual(backup._read_manifest(file), manifest)
            file.write_bytes(b"conteudo alterado")
            with self.assertRaisesRegex(backup.BackupError, "alterado"):
                backup._read_manifest(file)

    def test_differences_are_listed_by_name(self):
        before = {"tabelas": {"a": 1, "b": 1}, "estrutura": {"indices": {"i": "x"}}}
        after = {"tabelas": {"a": 2, "c": 1}, "estrutura": {"indices": {}}}
        self.assertEqual(backup.differences(before, before), [])
        self.assertEqual(backup.differences(before, after), ["tabelas: a", "tabelas: b", "tabelas: c", "indices: i"])

    def test_missing_requirements_are_explained(self):
        without_password = patch.object(backup, "load_database_settings", return_value=None)
        with without_password, self.assertRaisesRegex(SystemExit, "POSTGRES_PASSWORD"):
            backup.main(["create"])
        without_docker = patch.object(backup.shutil, "which", return_value=None)
        with without_docker, self.assertRaisesRegex(backup.BackupError, "Docker"):
            backup.Server(settings(), "bling-ai-test")
        with self.assertRaisesRegex(backup.BackupError, "conectar"):
            backup.connect(settings())


if __name__ == "__main__":
    unittest.main()
