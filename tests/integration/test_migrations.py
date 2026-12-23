"""Migrações: do zero, sobre dados existentes, reversão, falha no meio e execução simultânea."""

import asyncio
import traceback
import unittest
from pathlib import Path

import procrastinate
import psycopg
from alembic import command
from alembic.config import Config
from alembic.util import CommandError
from support import ROOT, DatabaseTestCase, ProcessTestCase, alembic_config, eventually

from app.config import AdminDatabase, MigrationDatabase
from app.database.seed import seed
from ops.backup import describe, differences

REVISIONS = Path(__file__).with_name("revisions")


class MigrationTests(DatabaseTestCase):
    migrated = False

    def setUp(self) -> None:
        super().setUp()
        self.config: Config = alembic_config(self.settings(MigrationDatabase), REVISIONS)

    def snapshot(self) -> dict:
        with psycopg.connect(**self.settings(AdminDatabase).connection("conferencia")) as connection:
            return describe(connection)

    async def fill(self) -> None:
        async with self.open(MigrationDatabase).transaction() as session:
            await seed(session)

    def version(self) -> str:
        return self.value("SELECT version_num FROM alembic_version")

    async def test_from_empty_to_current_and_back(self):
        command.upgrade(self.config, "0003")
        # Falha se os modelos tiverem algo que as migrações não têm.
        command.check(alembic_config(self.settings(MigrationDatabase)))
        tables = "SELECT count(*) FROM pg_tables WHERE schemaname IN ('public', 'fila')"
        self.assertEqual(self.value(tables), 11)
        command.downgrade(self.config, "base")
        self.assertEqual(self.value(tables), 1)  # sobra só a tabela de controle, vazia
        command.upgrade(self.config, "0003")
        self.assertEqual(self.version(), "0003")

    async def test_update_and_reversal_keep_existing_records(self):
        command.upgrade(self.config, "0001")
        await self.fill()
        before = self.snapshot()
        command.upgrade(self.config, "0003")
        added = ("task_results", "fila", "alembic_version", "donos_e_permissoes")
        changed = [d for d in differences(before, self.snapshot()) if not any(name in d for name in added)]
        self.assertEqual(changed, [])

        current = self.snapshot()
        command.upgrade(self.config, "t001")
        self.assertEqual(self.value("SELECT count(*) FROM companies WHERE short_name = left(name, 20)"), 2)
        command.downgrade(self.config, "0003")
        self.assertEqual(differences(current, self.snapshot()), [])

    async def test_failed_update_leaves_nothing_behind(self):
        command.upgrade(self.config, "t001")
        self.query("INSERT INTO users (name, email) VALUES ('Ana', 'ana@demo.example')")
        before = self.snapshot()
        with self.assertRaisesRegex(CommandError, "valor fora da regra .*23514.*impossivel") as caught:
            command.upgrade(self.config, "t002")
        self.assertNotIn("ana@demo.example", "".join(traceback.format_exception(caught.exception)))
        self.assertEqual(differences(before, self.snapshot()), [])
        self.assertEqual(self.version(), "t001")

    async def test_reversal_that_would_erase_data_is_refused(self):
        command.upgrade(self.config, "0003")
        # Uma tarefa que falhou ainda pode ser corrigida, e uma chave impede repetir um efeito.
        failed = "INSERT INTO fila.procrastinate_jobs (queue_name, task_name, status) VALUES ('default', 't', 'failed')"
        done = "INSERT INTO task_results (task, key, result) VALUES ('t', 'k', '{}')"
        for table, statement in (("fila.procrastinate_jobs", failed), ("task_results", done)):
            self.query(statement)
            with self.subTest(table=table), self.assertRaisesRegex(RuntimeError, "tarefas ou resultados"):
                command.downgrade(self.config, "0001")
            self.assertEqual(self.value(f"SELECT count(*) FROM {table}"), 1)  # noqa: S608
            self.query(f"TRUNCATE {table} CASCADE")
        await self.fill()
        with self.assertRaisesRegex(RuntimeError, "cadastros"):
            command.downgrade(self.config, "base")
        # A reversão inteira é uma transação: nem a parte que era permitida foi aplicada.
        self.assertEqual((self.version(), self.value("SELECT count(*) FROM users")), ("0003", 7))

    async def test_reversal_waits_for_whoever_is_writing(self):
        """Sem o bloqueio antes da pergunta, a reversão não veria o registro e o apagaria."""
        command.upgrade(self.config, "0003")
        with psycopg.connect(**self.settings(AdminDatabase).connection("gravando")) as writer:
            writer.execute("INSERT INTO task_results (task, key, result) VALUES ('t', 'k', '{}')")
            reversal = asyncio.create_task(asyncio.to_thread(command.downgrade, self.config, "0001"))
            waiting = "SELECT count(*) FROM pg_stat_activity WHERE datname = %s AND wait_event_type = 'Lock'"
            await eventually(lambda: self.value(waiting, self.name) == 1)
            writer.commit()
            with self.assertRaisesRegex(RuntimeError, "tarefas ou resultados"):
                await reversal
        self.assertEqual(self.value("SELECT count(*) FROM task_results"), 1)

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
        self.assertEqual((first_log() + second_log()).count("Migração 0003: aplicando."), 1)
        self.assertEqual(self.query("SELECT version_num FROM alembic_version"), [("0003",)])

    async def test_missing_roles_are_explained(self):
        """Senha errada e papel inexistente dão a mesma resposta do servidor."""
        self.environment["POSTGRES_MIGRATION_PASSWORD"] = "senha-ficticia-errada"
        shown = self.run_command(*self.command(), success=False)
        self.assertIn("ops.provision já foi executado?", shown)
        self.assertNotRegex(shown, "Traceback|errada")

    async def test_missing_configuration_is_explained(self):
        # A senha do administrador continua preenchida: ela não pode servir de reserva.
        self.environment["POSTGRES_MIGRATION_PASSWORD"] = ""
        self.assertIn("POSTGRES_MIGRATION_PASSWORD", self.run_command(*self.command(), success=False))


if __name__ == "__main__":
    unittest.main()
