"""Backup, restauração e exclusão de verdade, sempre entre bancos descartáveis."""

import asyncio
import contextlib
import copy
import io
import json
import threading
import unittest
import uuid
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import psycopg
from psycopg import sql
from support import PROJECT, DatabaseTestCase, admin, create_database, test_settings

from app.config import AdminDatabase, ApiDatabase, BackupDatabase
from app.database.engine import Database
from app.database.models import Company
from app.database.seed import seed
from app.jobs.demo import EVENT, register_demo_tasks
from app.jobs.queue import create_queue, enqueue
from ops import backup

JOBS_SEQUENCE = "fila.procrastinate_jobs_id_seq"


@cache
def checked_server(kind) -> backup.Server:
    return backup.Server(test_settings(kind), PROJECT)


class BackupTestCase(DatabaseTestCase):
    async def asyncSetUp(self) -> None:
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.target = self.new_name()
        self.reader, self.server = (self.connected(kind) for kind in (BackupDatabase, AdminDatabase))
        async with self.open().transaction() as session:
            await seed(session)
        await self.put("pendente")

    def connected(self, kind) -> backup.Server:
        """A conferência do contêiner é lenta e igual para todos: uma por papel, e só o banco muda."""
        server = copy.copy(checked_server(kind))
        server.settings = self.settings(kind)
        return server

    def new_name(self) -> str:
        name = f"bling_ai_test_restore_{uuid.uuid4().hex[:8]}"
        self.addCleanup(admin, "DROP DATABASE IF EXISTS {} WITH (FORCE)", name)
        return name

    async def put(self, key: str) -> None:
        async with self.open().transaction() as session:
            await enqueue(session, create_queue(self.settings(ApiDatabase), register_demo_tasks), EVENT, key)

    def create(self) -> Path:
        return backup.create(self.reader, self.folder)

    def restore(self, path: Path, name: str | None = None) -> list[str]:
        return backup.restore(self.server, path, name or self.target)[1]

    def snapshot(self, name: str) -> dict:
        with backup.connect(self.server.settings, name) as connection:
            return backup.describe(connection)

    def query_in(self, name: str, statement: str):
        with psycopg.connect(**self.server.settings.connection("conferencia", name)) as connection:
            cursor = connection.execute(statement)
            return cursor.fetchone()[0] if cursor.description else None

    def exists(self, name: str) -> bool:
        return self.value("SELECT EXISTS (SELECT FROM pg_database WHERE datname = %s)", name)


class RestoreTests(BackupTestCase):
    async def test_restored_database_is_equal_and_usable(self):
        before = self.snapshot(self.name)
        path = self.create()
        self.assertEqual(sorted(p.name for p in path.iterdir()), [backup.DUMP, backup.MANIFEST])
        self.assertNotIn("Ana Exemplo", (path / backup.MANIFEST).read_text(encoding="utf-8"))
        # O que entra depois do backup não pode aparecer na restauração nem ser alterado por ela.
        self.query("INSERT INTO companies (name) VALUES ('Depois do backup')")
        changed = self.snapshot(self.name)

        self.assertEqual(self.restore(path), [])
        self.assertEqual(backup.differences(before, self.snapshot(self.target)), [])
        self.assertEqual(backup.differences(changed, self.snapshot(self.name)), [])

        # A API entra no restaurado com o próprio papel, sem provisionar de novo, e a fila continua.
        settings = test_settings(ApiDatabase, self.target)
        restored = Database(settings)
        self.addAsyncCleanup(restored.close)
        async with restored.transaction() as session:
            session.add(Company(name="Gravada no restaurado"))
            self.assertEqual(await enqueue(session, create_queue(settings, register_demo_tasks), EVENT, "nova"), 2)
        with self.assertRaises(psycopg.errors.RestrictViolation):
            self.query_in(self.target, "DELETE FROM companies")

    async def test_recovery_after_a_bad_update(self):
        before = self.snapshot(self.name)
        path = self.create()
        # Uma atualização que terminou sem erro, mas estragou os dados: reverter não os traria de volta.
        self.query("UPDATE users SET name = 'Estragado'")
        self.query("ALTER TABLE unit_memberships DROP CONSTRAINT fk_unit_memberships_units")
        self.query("GRANT DELETE ON users TO bling_ai_api")
        damaged = backup.differences(before, self.snapshot(self.name))
        for item in (
            "tabelas: public.users",
            "restricoes: public.unit_memberships.fk_unit_memberships_units",
            "donos_e_permissoes: public.users",
        ):
            self.assertIn(item, damaged)
        self.assertEqual(self.restore(path), [])
        self.assertEqual(backup.differences(before, self.snapshot(self.target)), [])

    async def test_failed_restore_removes_only_what_it_created(self):
        path = self.create()
        with (
            patch.object(backup, "differences", side_effect=backup.BackupError("falha")),
            self.assertRaisesRegex(backup.BackupError, "falha"),
        ):
            self.restore(path)
        self.assertFalse(self.exists(self.target))

        self.restore(path)
        self.query_in(self.target, "INSERT INTO companies (name) VALUES ('Marca')")
        with self.assertRaisesRegex(backup.BackupError, "já existe"):
            self.restore(path)
        with self.assertRaisesRegex(backup.BackupError, "formato"):
            self.restore(path, self.name)
        self.assertEqual(self.query_in(self.target, "SELECT count(*) FROM companies"), 3)

    async def test_commands(self):
        def run(*arguments: str) -> str:
            output = io.StringIO()
            configured = patch.object(backup, "require_database_settings", side_effect=self.settings)
            with configured, contextlib.redirect_stdout(output):
                backup.main(["--project", PROJECT, *arguments])
            return output.getvalue()

        self.assertIn("proteja-o", run("create", "--folder", str(self.folder)))
        path = str(next(self.folder.iterdir()))
        self.assertIn("iguais", run("restore", path, "--into", self.target))
        self.assertIn("apagado", run("discard", self.target))
        different = patch.object(backup, "differences", return_value=["tabelas: public.users"])
        with different, self.assertRaisesRegex(SystemExit, "difere do original"):
            run("restore", path, "--into", self.target)
        with (
            patch.object(backup, "describe", side_effect=psycopg.errors.UniqueViolation("Key (email)=(ana@x)")),
            self.assertRaisesRegex(SystemExit, "sqlstate=23505") as caught,
        ):
            run("create", "--folder", str(self.folder))
        self.assertNotIn("ana@x", str(caught.exception))


class SimultaneousBackupTests(BackupTestCase):
    async def test_two_at_the_same_moment_do_not_interfere(self):
        """As duas ficam no meio ao mesmo tempo, no mesmo segundo."""
        meeting, original = threading.Barrier(2, timeout=60), backup.describe

        def describe_together(connection):
            meeting.wait()
            return original(connection)

        moment = patch.object(backup, "datetime", wraps=datetime)
        with patch.object(backup, "describe", describe_together), moment as clock:
            clock.now.return_value = datetime(2026, 12, 23, tzinfo=UTC)
            paths = await asyncio.gather(*(asyncio.to_thread(self.create) for _ in range(2)))
        self.assertEqual(len(set(paths)), 2)
        self.assertEqual(sorted(self.folder.iterdir()), sorted(paths))
        for path in paths:
            backup._read_manifest(path)  # confere o par: o resumo do manifesto é o do próprio dump
            self.assertEqual(self.restore(path, self.new_name()), [])

    async def test_failure_of_one_does_not_affect_the_other(self):
        inside, release, original = threading.Event(), threading.Event(), backup.describe
        failing = threading.local()

        def describe(connection):
            if getattr(failing, "now", False):
                raise backup.BackupError("falha")
            inside.set()
            release.wait(60)
            return original(connection)

        def fail() -> None:
            failing.now = True
            with self.assertRaisesRegex(backup.BackupError, "falha"):
                self.create()

        with patch.object(backup, "describe", describe):
            slow = asyncio.create_task(asyncio.to_thread(self.create))
            await asyncio.to_thread(inside.wait, 60)
            await asyncio.to_thread(fail)
            release.set()
            path = await slow
        self.assertEqual(list(self.folder.iterdir()), [path])
        backup._read_manifest(path)

    async def test_failure_at_any_step_leaves_nothing(self):
        steps = {
            "pg_dump": patch.object(backup.Server, "tool", side_effect=backup.BackupError("falha")),
            "retrato": patch.object(backup, "describe", side_effect=backup.BackupError("falha")),
            "manifesto": patch.object(backup, "_write_durably", side_effect=OSError("disco cheio")),
            "publicação": patch.object(Path, "rename", side_effect=OSError("acesso negado")),
        }
        for step, failing in steps.items():
            with self.subTest(step=step):
                with failing, self.assertRaises((backup.BackupError, OSError)):
                    self.create()
                self.assertEqual(list(self.folder.iterdir()), [])

    async def test_leftovers_of_others_are_kept(self):
        other = self.folder / ".parcial-de-outra-execucao"
        other.mkdir()
        self.create()
        self.assertTrue(other.exists())

    async def test_backup_does_not_run_during_a_migration(self):
        with psycopg.connect(**self.server.settings.connection("migrando")) as connection:
            connection.execute("SELECT pg_advisory_xact_lock(7303001)")
            with self.assertRaisesRegex(backup.BackupError, "migração em andamento"):
                self.create()
        self.assertEqual(list(self.folder.iterdir()), [])


class SequenceTests(BackupTestCase):
    async def test_activity_during_the_backup_is_not_a_difference(self):
        """`nextval` ignora a fotografia: antes, uma tarefa nova bastava para acusar diferença."""
        original = backup.Server.tool

        def busy(server, name, *arguments, **options):
            self.query("INSERT INTO fila.procrastinate_jobs (queue_name, task_name) VALUES ('default', 'antes')")
            result = original(server, name, *arguments, **options)
            self.query("INSERT INTO fila.procrastinate_jobs (queue_name, task_name) VALUES ('default', 'depois')")
            return result

        with patch.object(backup.Server, "tool", busy):
            path = self.create()
        low, high = json.loads((path / backup.MANIFEST).read_text(encoding="utf-8"))["sequencias"][JOBS_SEQUENCE]
        self.assertEqual((low, high), (1, 3))
        self.assertEqual(self.restore(path), [])
        self.assertEqual(self.query_in(self.target, "SELECT count(*) FROM fila.procrastinate_jobs"), 1)
        inserted = "INSERT INTO fila.procrastinate_jobs (queue_name, task_name) VALUES ('default', 'x') RETURNING id"
        self.assertEqual(self.query_in(self.target, inserted), 3)

    async def test_unsafe_positions_are_reported(self):
        limits = {JOBS_SEQUENCE: [1, 1]}
        for position, called, expected in (
            (1, "true", []),
            (1, "false", ["fora do intervalo", "repetiria números"]),
            (50, "true", ["fora do intervalo"]),
        ):
            self.query(f"SELECT setval('{JOBS_SEQUENCE}', {position}, {called})")
            with (
                self.subTest(position=position, called=called),
                backup.connect(self.server.settings) as connection,
            ):
                found = [p for p in backup._sequence_problems(limits, connection) if JOBS_SEQUENCE in p]
                self.assertEqual(len(found), len(expected))
                for text, problem in zip(expected, found, strict=True):
                    self.assertIn(text, problem)

    async def test_changed_definition_is_a_difference(self):
        before = self.snapshot(self.name)
        self.query(f"ALTER SEQUENCE {JOBS_SEQUENCE} INCREMENT BY 2")
        self.assertEqual(backup.differences(before, self.snapshot(self.name)), [f"sequencias: {JOBS_SEQUENCE}"])

    async def test_restarted_sequence_invalidates_the_backup(self):
        positions = [{JOBS_SEQUENCE: 9}, {JOBS_SEQUENCE: 1}]
        with (
            patch.object(backup, "_sequence_positions", side_effect=positions),
            self.assertRaisesRegex(backup.BackupError, "reiniciada"),
        ):
            self.create()


class DiscardTests(BackupTestCase):
    def refused(self, name: str, reason: str, server: backup.Server | None = None) -> None:
        with self.assertRaisesRegex(backup.BackupError, reason):
            backup.discard(server or self.server, name)
        self.assertTrue(self.exists(name))

    def comment(self, name: str) -> str:
        return self.value("SELECT shobj_description(oid, 'pg_database') FROM pg_database WHERE datname = %s", name)

    def set_comment(self, name: str, text: str) -> None:
        statement = sql.SQL("COMMENT ON DATABASE {} IS {}").format(sql.Identifier(name), sql.Literal(text))
        self.query(statement.as_string())

    async def test_restored_database_is_deleted(self):
        self.restore(self.create())
        backup.discard(self.server, self.target)
        self.assertFalse(self.exists(self.target))
        self.assertTrue(self.exists(self.name))
        with self.assertRaisesRegex(backup.BackupError, "não existe"):
            backup.discard(self.server, self.target)

    async def test_name_alone_proves_nothing(self):
        """Um banco de outra origem com nome compatível: a versão anterior o apagava."""
        create_database(self.target)
        self.refused(self.target, "Não há prova")

    async def test_copied_mark_proves_nothing(self):
        self.restore(self.create())
        mark = json.loads(self.comment(self.target))
        copy = self.new_name()
        admin("CREATE DATABASE {} TEMPLATE {}", copy, self.target)
        self.assertIsNone(self.comment(copy))
        self.refused(copy, "Não há prova")
        # A marca aponta para o oid do banco em que nasceu e para o servidor dele.
        self.set_comment(copy, json.dumps(mark))
        self.refused(copy, "Não há prova")
        for forged in ({**mark, "servidor": "1"}, {k: v for k, v in mark.items() if k != "conteudo"}, [], "texto"):
            self.set_comment(self.target, json.dumps(forged))
            self.refused(self.target, "Não há prova")

    async def test_used_database_is_kept(self):
        self.restore(self.create())
        with psycopg.connect(**self.server.settings.connection("em-uso", self.target)):
            self.refused(self.target, "em uso")
        self.query_in(self.target, "INSERT INTO companies (name) VALUES ('Trabalho novo')")
        self.refused(self.target, "mudou depois da restauração")

    async def test_other_servers_are_refused_before_anything(self):
        self.restore(self.create())
        settings = self.settings(AdminDatabase)
        with self.assertRaisesRegex(backup.BackupError, "não está em execução"):
            backup.Server(settings, "projeto-inexistente")
        with patch.object(backup.Server, "tool") as tool:
            tool.return_value.stdout = b"123\n"
            with self.assertRaisesRegex(backup.BackupError, "outro servidor"):
                backup.Server(settings, PROJECT)
        configured = patch.object(backup, "require_database_settings", side_effect=self.settings)
        with configured, self.assertRaisesRegex(SystemExit, "não está em execução"):
            backup.main(["--project", "projeto-inexistente", "discard", self.target])
        self.assertTrue(self.exists(self.target))


if __name__ == "__main__":
    unittest.main()
