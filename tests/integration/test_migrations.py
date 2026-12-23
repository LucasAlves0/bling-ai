"""Migrações: do zero, sobre dados existentes, reversão, falha no meio e execução simultânea."""

import unittest
from pathlib import Path

import procrastinate
import psycopg
from alembic import command
from alembic.config import Config
from sqlalchemy.exc import IntegrityError
from support import ROOT, DatabaseTestCase, ProcessTestCase, alembic_config

from app.database.seed import seed
from ops.backup import describe, differences

REVISIONS = Path(__file__).with_name("revisions")


class MigrationTests(DatabaseTestCase):
    migrated = False

    def setUp(self) -> None:
        super().setUp()
        self.config: Config = alembic_config(self.settings, REVISIONS)

    def snapshot(self) -> dict:
        with psycopg.connect(**self.settings.connection("conferencia")) as connection:
            return describe(connection)

    async def fill(self) -> None:
        async with self.open().transaction() as session:
            await seed(session)

    def version(self) -> str:
        return self.value("SELECT version_num FROM alembic_version")

    async def test_from_empty_to_current_and_back(self):
        command.upgrade(self.config, "0002")
        command.check(alembic_config(self.settings))  # falha se os modelos tiverem algo que as migrações não têm
        tables = "SELECT count(*) FROM pg_tables WHERE schemaname IN ('public', 'fila')"
        self.assertEqual(self.value(tables), 11)
        command.downgrade(self.config, "base")
        self.assertEqual(self.value(tables), 1)  # sobra só a tabela de controle, vazia
        command.upgrade(self.config, "0002")
        self.assertEqual(self.version(), "0002")

    async def test_update_and_reversal_keep_existing_records(self):
        command.upgrade(self.config, "0001")
        await self.fill()
        before = self.snapshot()
        command.upgrade(self.config, "0002")
        added = ("task_results", "fila.", "alembic_version")
        changed = [d for d in differences(before, self.snapshot()) if not any(name in d for name in added)]
        self.assertEqual(changed, [])

        current = self.snapshot()
        command.upgrade(self.config, "t001")
        self.assertEqual(self.value("SELECT count(*) FROM companies WHERE short_name = left(name, 20)"), 2)
        command.downgrade(self.config, "0002")
        self.assertEqual(differences(current, self.snapshot()), [])

    async def test_failed_update_leaves_nothing_behind(self):
        command.upgrade(self.config, "t001")
        self.query("INSERT INTO users (name, email) VALUES ('Ana', 'ana@demo.example')")
        before = self.snapshot()
        with self.assertRaises(IntegrityError):
            command.upgrade(self.config, "t002")
        self.assertEqual(differences(before, self.snapshot()), [])
        self.assertEqual(self.version(), "t001")

    async def test_reversal_that_would_erase_data_is_refused(self):
        command.upgrade(self.config, "0002")
        self.query("INSERT INTO fila.procrastinate_jobs (queue_name, task_name) VALUES ('default', 'pendente')")
        with self.assertRaisesRegex(RuntimeError, "pendentes"):
            command.downgrade(self.config, "0001")
        self.query("DELETE FROM fila.procrastinate_events")
        self.query("DELETE FROM fila.procrastinate_jobs")
        await self.fill()
        with self.assertRaisesRegex(RuntimeError, "cadastros"):
            command.downgrade(self.config, "base")
        # A reversão inteira é uma transação: nem a parte que era permitida foi aplicada.
        self.assertEqual((self.version(), self.value("SELECT count(*) FROM users")), ("0002", 7))

    def test_queue_schema_matches_the_installed_library(self):
        installed = Path(procrastinate.__file__).with_name("sql") / "schema.sql"
        copied = ROOT / "app/database/migrations/sql/procrastinate_3.12.0.sql"
        self.assertEqual(
            copied.read_text(encoding="utf-8"),
            installed.read_text(encoding="utf-8"),
            "O Procrastinate mudou de esquema: crie uma nova revisão (docs/WORKER.md).",
        )


class MigrationCommandTests(ProcessTestCase):
    migrated = False

    def command(self) -> tuple[str, ...]:
        return "alembic", "-c", str(ROOT / "pyproject.toml"), "upgrade", "head"

    async def test_two_people_migrating_at_once(self):
        first, first_log = self.start(*self.command())
        second, second_log = self.start(*self.command())
        self.assertEqual((first.wait(60), second.wait(60)), (0, 0), first_log() + second_log())
        self.assertEqual((first_log() + second_log()).count("Migração 0002: aplicando."), 1)
        self.assertEqual(self.query("SELECT version_num FROM alembic_version"), [("0002",)])

    async def test_missing_configuration_is_explained(self):
        self.environment["POSTGRES_PASSWORD"] = ""
        self.assertIn("POSTGRES_PASSWORD", self.run_command(*self.command(), success=False))


if __name__ == "__main__":
    unittest.main()
