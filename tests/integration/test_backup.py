"""Backup e restauração de verdade, sempre entre bancos descartáveis."""

import contextlib
import io
import unittest
import uuid
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import psycopg
from support import PROJECT, DatabaseTestCase, test_settings

from app.database.engine import Database
from app.database.models import Company
from app.database.seed import seed
from app.jobs.demo import EVENT, register_demo_tasks
from app.jobs.queue import create_queue, enqueue
from ops import backup


class BackupTests(DatabaseTestCase):
    async def asyncSetUp(self) -> None:
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.target = f"bling_ai_test_restore_{uuid.uuid4().hex[:8]}"
        self.addCleanup(self.drop_target)
        self.server = backup.Server(self.settings, PROJECT)
        async with self.open().transaction() as session:
            await seed(session)
            await enqueue(session, create_queue(self.settings, register_demo_tasks), EVENT, "pendente")

    def drop_target(self) -> None:
        with contextlib.suppress(backup.BackupError):
            backup.discard(self.settings, self.target)

    def snapshot(self, name: str) -> dict:
        with backup.connect(self.settings, name) as connection:
            return backup.describe(connection)

    def create(self) -> Path:
        return backup.create(self.settings, self.server, self.folder)

    async def test_restored_database_is_equal_and_usable(self):
        before = self.snapshot(self.name)
        file = self.create()
        self.assertEqual(sorted(p.suffix for p in self.folder.iterdir()), [".dump", ".json"])
        self.assertNotIn("Ana Exemplo", file.with_suffix(".json").read_text(encoding="utf-8"))
        # O que entra depois do backup não pode aparecer na restauração nem ser alterado por ela.
        self.query("INSERT INTO companies (name) VALUES ('Depois do backup')")
        changed = self.snapshot(self.name)

        name, found = backup.restore(self.settings, self.server, file, self.target)
        self.assertEqual((name, found), (self.target, []))
        self.assertEqual(backup.differences(before, self.snapshot(self.target)), [])
        self.assertEqual(backup.differences(changed, self.snapshot(self.name)), [])

        restored = Database(test_settings(self.target))
        self.addAsyncCleanup(restored.close)
        async with restored.transaction() as session:
            session.add(Company(name="Gravada no restaurado"))
        with psycopg.connect(**self.settings.connection("conferencia", self.target)) as connection:
            # As restrições continuam valendo, e a fila continua de onde parou.
            with self.assertRaises(psycopg.errors.RestrictViolation):
                connection.execute("DELETE FROM companies")
            connection.rollback()
            pending = connection.execute("SELECT status::text FROM fila.procrastinate_jobs").fetchall()
        self.assertEqual(pending, [("todo",)])

    async def test_recovery_after_a_bad_update(self):
        before = self.snapshot(self.name)
        file = self.create()
        # Uma atualização que terminou sem erro, mas estragou os dados: reverter não os traria de volta.
        self.query("UPDATE users SET name = 'Estragado'")
        self.query("ALTER TABLE unit_memberships DROP CONSTRAINT fk_unit_memberships_units")
        damaged = backup.differences(before, self.snapshot(self.name))
        self.assertIn("tabelas: public.users", damaged)
        self.assertIn("restricoes: public.unit_memberships.fk_unit_memberships_units", damaged)
        backup.restore(self.settings, self.server, file, self.target)
        self.assertEqual(backup.differences(before, self.snapshot(self.target)), [])

    async def test_mistakes_change_nothing(self):
        file = self.create()
        backup.restore(self.settings, self.server, file, self.target)
        self.query_target("INSERT INTO companies (name) VALUES ('Marca')")
        with self.assertRaisesRegex(backup.BackupError, "já existe"):
            backup.restore(self.settings, self.server, file, self.target)
        with self.assertRaisesRegex(backup.BackupError, "formato"):
            backup.restore(self.settings, self.server, file, self.name)
        self.assertEqual(self.query_target("SELECT count(*) FROM companies"), 3)

        with (
            psycopg.connect(**self.settings.connection("em-uso", self.target)),
            self.assertRaisesRegex(backup.BackupError, "em uso"),
        ):
            backup.discard(self.settings, self.target)
        backup.discard(self.settings, self.target)
        with self.assertRaisesRegex(backup.BackupError, "não existe"):
            backup.discard(self.settings, self.target)

    def query_target(self, statement: str):
        with psycopg.connect(**self.settings.connection("conferencia", self.target)) as connection:
            cursor = connection.execute(statement)
            return cursor.fetchone()[0] if cursor.description else None

    async def test_failures_leave_no_file_that_looks_like_a_backup(self):
        failing = patch.object(backup, "describe", side_effect=backup.BackupError("falha"))
        with failing, self.assertRaises(backup.BackupError):
            self.create()
        self.assertEqual(list(self.folder.iterdir()), [])
        with self.assertRaisesRegex(backup.BackupError, "pg_dump falhou"):
            self.server.tool("pg_dump", "-d", "bling_ai_test_inexistente")

    async def test_other_servers_are_refused(self):
        with self.assertRaisesRegex(backup.BackupError, "não está em execução"):
            backup.Server(self.settings, "projeto-inexistente")
        with patch.object(backup.Server, "tool") as tool:
            tool.return_value.stdout = b"123\n"
            with self.assertRaisesRegex(backup.BackupError, "outro servidor"):
                backup.Server(self.settings, PROJECT)

    async def test_commands(self):
        def run(*arguments: str) -> str:
            output = io.StringIO()
            configured = patch.object(backup, "load_database_settings", return_value=self.settings)
            with configured, contextlib.redirect_stdout(output):
                backup.main(["--project", PROJECT, *arguments])
            return output.getvalue()

        self.assertIn("proteja-o", run("create", "--folder", str(self.folder)))
        file = str(next(self.folder.glob("*.dump")))
        self.assertIn("iguais", run("restore", file, "--into", self.target))
        self.assertIn("apagado", run("discard", self.target))
        different = patch.object(backup, "differences", return_value=["tabelas: public.users"])
        with different, self.assertRaisesRegex(SystemExit, "difere do original"):
            run("restore", file, "--into", self.target)


if __name__ == "__main__":
    unittest.main()
