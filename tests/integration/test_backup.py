"""Backup, restauração e exclusão de verdade, sempre entre bancos descartáveis."""

import asyncio
import contextlib
import io
import json
import socket
import threading
import unittest
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import psycopg
from access_support import ANA, DAVI, ELISA, A, B
from invitation_support import CHEAP, PASSWORD, sign_in
from mail_support import code_for
from psycopg import sql
from session_support import SETTINGS
from sqlalchemy import insert, select
from support import PROJECT, DatabaseTestCase, admin, create_database, test_settings

from app.access import invitations, passwords, sessions
from app.access.context import Identity, company_transaction
from app.access.permissions import AccessDenied, Role
from app.config import AdminDatabase, ApiDatabase, BackupDatabase, MigrationDatabase, WorkerDatabase
from app.database.engine import Database
from app.database.errors import DatabaseFailure
from app.database.models import CompanyMembership, Unit
from app.database.seed import seed
from app.jobs.demo import EVENT, register_demo_tasks
from app.jobs.queue import create_queue, enqueue
from ops import backup
from ops.provision import provision_database
from ops.server import OpsError

JOBS_SEQUENCE = "fila.procrastinate_jobs_id_seq"
TEMPORARY = (
    "attachment_contents",
    "attachment_fields",
    "attachments",
    "bling_attempts",
    "bling_credentials",
    "bling_event_sources",
    "bling_events",
    "bling_turns",
    "chat_temporary_runs",
    "computers",
    "origin_attempts",
    "outgoing_emails",
    "push_subscriptions",
    "sessions",
)


class BackupTestCase(DatabaseTestCase):
    async def asyncSetUp(self) -> None:
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.target = self.new_name()
        self.reader, self.admin = (self.server(kind) for kind in (BackupDatabase, AdminDatabase))
        async with self.open(MigrationDatabase).transaction() as session:
            await seed(session)
        await self.put("pendente")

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
        return backup.restore(self.admin, path, name or self.target)[1]

    def lift(self) -> None:
        """Abre o restaurado sem a revisão. Só aqui, onde se confere a cópia; a liberação está em test_quarantine.py."""
        with backup.connect(self.admin.settings, self.target) as connection:
            provision_database(connection)

    def snapshot(self, name: str) -> dict:
        with backup.connect(self.admin.settings, name) as connection:
            return backup.describe(connection)

    def query_in(self, name: str, statement: str):
        with psycopg.connect(**self.admin.settings.connection("conferencia", name)) as connection:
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

        # Depois de aberto, a API usa o restaurado com o próprio papel, e a fila continua.
        self.lift()
        settings = test_settings(ApiDatabase, self.target)
        restored = Database(settings)
        self.addAsyncCleanup(restored.close)
        async with restored.transaction() as session:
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
            patch.object(backup, "differences", side_effect=OpsError("falha")),
            self.assertRaisesRegex(OpsError, "falha"),
        ):
            self.restore(path)
        self.assertFalse(self.exists(self.target))

        self.restore(path)
        self.query_in(self.target, "INSERT INTO companies (name) VALUES ('Marca')")
        with self.assertRaisesRegex(OpsError, "já existe"):
            self.restore(path)
        with self.assertRaisesRegex(OpsError, "formato"):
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


class IsolationTests(BackupTestCase):
    """O filtro por empresa não pode deixar o backup incompleto nem faltar no banco restaurado."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.query(
            "INSERT INTO audit_events (company_id, actor_id, action, resource_type, outcome, correlation_id) "
            "SELECT company_id, user_id, 'unit.created', 'unit', 'succeeded', gen_random_uuid() "
            "FROM company_memberships WHERE role = 'owner'"
        )

    def by_company(self, name: str) -> dict:
        """Registros de cada empresa, tabela por tabela, vistos pelo administrador."""
        with psycopg.connect(**self.settings(AdminDatabase).connection("conferencia", name)) as connection:
            return {
                table: dict(connection.execute(f"SELECT company_id, count(*) FROM {table} GROUP BY 1").fetchall())  # noqa: S608
                for table in ("units", "company_memberships", "unit_memberships", "audit_events")
            }

    async def test_all_companies_are_restored_and_stay_apart(self):
        original = self.by_company(self.name)
        self.assertEqual({len(companies) for companies in original.values()}, {2})
        self.assertNotEqual(original["units"][A], original["units"][B])
        self.assertEqual(self.restore(self.create()), [])
        self.assertEqual(self.by_company(self.target), original)

        self.lift()
        restored = Database(test_settings(ApiDatabase, self.target))
        self.addAsyncCleanup(restored.close)
        for actor, company in ((ANA, A), (DAVI, B)):
            async with company_transaction(restored, Identity(actor, company)) as operation:
                self.assertEqual(operation.access.role, "owner")
                self.assertEqual(set(await operation.session.scalars(select(Unit.company_id))), {company})
                operation.session.add(Unit(company_id=company, name="Criada no restaurado"))
        with self.assertRaises(AccessDenied):
            async with company_transaction(restored, Identity(ANA, B)):
                pass
        async with restored.transaction() as session:
            self.assertEqual((await session.scalars(select(Unit.id))).all(), [])
        with self.assertRaisesRegex(psycopg.Error, "sem proprietário"):
            self.query_in(self.target, "UPDATE company_memberships SET role = 'seller'")
        with self.assertRaisesRegex(psycopg.Error, "só aceita acréscimos"):
            self.query_in(self.target, "DELETE FROM audit_events")

    async def test_passwords_and_invitations_work_after_the_restore(self):
        day, password = timedelta(days=1), "frase fictícia de teste"
        with patch.object(passwords, "_HASHER", CHEAP):
            database, ana = self.open(), Identity(ANA, A)
            for name in ("aceita", "pendente"):
                issued = await invitations.issue(database, ana, f"{name}@demo.example", Role.SELLER, ["Norte"], day)
                message = self.value("SELECT id FROM outgoing_emails WHERE invitation_id = %s", issued.id)
                link = await code_for(self.open(WorkerDatabase), message)
                if name == "aceita":
                    self.assertEqual(await invitations.accept(database, link, password, "Aceita"), "accepted")
            self.assertEqual(self.restore(self.create()), [])

            self.lift()
            restored = Database(test_settings(ApiDatabase, self.target))
            self.addAsyncCleanup(restored.close)
            person = await sign_in(restored, "aceita@demo.example", password)
            async with company_transaction(restored, Identity(person, A)) as operation:
                self.assertEqual(operation.access.role, "seller")
            # Os links não voltam: quem tinha um convite pendente precisa de outro.
            worker = self.open(WorkerDatabase, db=self.target)
            self.assertEqual(await invitations.accept(restored, link, password, "Pendente"), "invalid")
            (pending,) = await invitations.list_pending(restored, ana)
            self.assertEqual((pending.email, pending.delivery), ("pendente@demo.example", "failed"))
            self.assertEqual(await code_for(worker, message), "")  # a tarefa antiga, se voltar, não envia nada
            await invitations.reissue(restored, ana, "pendente@demo.example", day)
            again = self.query_in(self.target, "SELECT id FROM outgoing_emails WHERE closed_at IS NULL")
            link = await code_for(worker, again)
            self.assertEqual(await invitations.accept(restored, link, password, "Pendente"), "accepted")
        with self.assertRaises(DatabaseFailure) as caught:
            async with company_transaction(restored, ana) as operation:
                await operation.session.execute(
                    insert(CompanyMembership).values(company_id=A, user_id=DAVI, role="seller")
                )
        self.assertEqual(caught.exception.sqlstate, "42501")
        # Usar o restaurado não alcança o original.
        self.assertEqual(self.value("SELECT status FROM invitations WHERE id = %s", issued.id), "pending")

    async def test_filtered_reading_is_an_error_and_not_a_smaller_backup(self):
        """Um papel de backup sem BYPASSRLS, como o da entrega 3, leria só uma parte das linhas."""

        class FilteredBackup(BackupDatabase):
            role = f"bling_ai_test_leitor_{uuid.uuid4().hex[:8]}"

        role = FilteredBackup.role  # sorteado aqui: só letras, números e _
        secret = self.settings(BackupDatabase).password.get_secret_value()
        self.query(f"CREATE ROLE {role} LOGIN PASSWORD '{secret}'")
        self.addCleanup(self.query, f"DROP OWNED BY {role}; DROP ROLE {role}")
        self.query(f"GRANT pg_read_all_data TO {role}; GRANT CONNECT ON DATABASE {self.name} TO {role}")

        settings = self.settings(FilteredBackup)
        with psycopg.connect(**settings.connection("filtrado")) as connection:
            # É isto que o backup copiaria sem a proteção: nenhum erro e nenhuma linha.
            self.assertEqual(connection.execute("SELECT count(*) FROM units").fetchone(), (0,))
        with (
            backup.connect(settings) as connection,
            self.assertRaisesRegex(psycopg.errors.InsufficientPrivilege, "row-level security"),
        ):
            backup.describe(connection)
        reader = self.server(BackupDatabase)
        reader.settings = settings
        with self.assertRaisesRegex(OpsError, "pg_dump falhou"):
            backup.create(reader, self.folder)
        self.assertEqual(list(self.folder.iterdir()), [])

    async def test_sessions_do_not_come_back(self):
        """Quem estava dentro entra de novo. A trilha da conta e a estrutura da tabela voltam inteiras.

        Elisa é vendedora: a senha basta para ela.
        """
        with patch.object(passwords, "_HASHER", CHEAP):
            stored = passwords.compute_hash(PASSWORD)
            self.query("INSERT INTO user_credentials (user_id, password_hash) VALUES (%s, %s)", ELISA, stored)
            self.query("UPDATE users SET email_verified_at = now() WHERE id = %s", ELISA)
            opened = await sessions.open_session(self.open(), SETTINGS, "elisa@demo.example", PASSWORD)
            path = self.create()
            manifest = json.loads((path / backup.MANIFEST).read_text(encoding="utf-8"))
            without = [f"public.{name}" for name in TEMPORARY]
            self.assertEqual(manifest["sem_dados"], without)
            self.assertEqual(manifest["conteudo"]["tabelas"]["public.sessions"], {"linhas": 0, "resumo": "0"})
            self.assertEqual(self.restore(path), [])
            self.assertEqual(self.value("SELECT count(*) FROM sessions"), 1)  # a origem não muda
            counts = "SELECT (SELECT count(*) FROM sessions) || ' ' || (SELECT count(*) FROM account_events)"
            self.assertEqual(self.query_in(self.target, counts), "0 1")

            self.lift()
            restored = self.open(ApiDatabase, db=self.target)
            self.assertIs((await sessions.read_session(restored, SETTINGS, opened.token)).step, sessions.Step.NONE)
            again = await sessions.open_session(restored, SETTINGS, "elisa@demo.example", PASSWORD)
            self.assertTrue((await sessions.read_session(restored, SETTINGS, again.token)).identity())
        # Uma sessão aberta no restaurado é uso de verdade: ele não pode mais ser apagado como cópia.
        with self.assertRaises(OpsError):
            backup.discard(self.admin, self.target)
        self.assertTrue(self.exists(self.target))

    async def test_dates_of_the_links_are_kept_and_still_protected(self):
        """Sem elas, uma senha antiga valeria para um vínculo novo. O gatilho não pode redatá-las ao restaurar."""
        dates = "SELECT array_agg(access_since ORDER BY company_id, user_id) FROM company_memberships"
        before = self.value(dates)
        self.assertEqual(self.restore(self.create()), [])
        self.assertEqual(self.query_in(self.target, dates), before)
        self.query_in(self.target, "UPDATE company_memberships SET access_since = '-infinity'")
        self.assertEqual(self.query_in(self.target, dates), before)
        self.query_in(self.target, "UPDATE company_memberships SET role = 'admin' WHERE role = 'seller'")
        self.assertGreater(max(self.query_in(self.target, dates)), max(before))

    async def test_session_found_after_the_restore_is_a_problem(self):
        """Se um dia o pg_dump copiar as sessões, a restauração acusa, sem depender da comparação."""
        with patch.object(passwords, "_HASHER", CHEAP):
            stored = passwords.compute_hash(PASSWORD)
            self.query("INSERT INTO user_credentials (user_id, password_hash) VALUES (%s, %s)", ANA, stored)
            self.query("UPDATE users SET email_verified_at = now() WHERE id = %s", ANA)
            await sessions.open_session(self.open(), SETTINGS, "ana@demo.example", PASSWORD)
        tool = backup.Server.tool

        def copy_everything(server, name, *arguments, **options):
            kept = [value for value in arguments if not str(value).startswith("--exclude-table-data")]
            return tool(server, name, *kept, **options)

        with patch.object(backup.Server, "tool", copy_everything):
            path = self.create()
        with patch.object(backup, "differences", return_value=[]):
            self.assertEqual(self.restore(path), ["dados temporários: public.sessions deveria voltar vazia"])

    async def test_backup_of_a_previous_version_has_no_sessions_table(self):
        for number, table in enumerate(TEMPORARY, 1):
            without = [f"public.{name}" for name in TEMPORARY[number:]]
            self.query(f"DROP TABLE {table} CASCADE")  # com as funções que recebem uma linha dela
            path, self.target = self.create(), self.new_name()
            manifest = json.loads((path / backup.MANIFEST).read_text(encoding="utf-8"))
            with self.subTest(table=table):
                self.assertEqual((manifest["sem_dados"], self.restore(path)), (without, []))

    async def test_missing_protection_is_a_difference(self):
        before = self.snapshot(self.name)
        for statement, expected in (
            ("ALTER TABLE units DISABLE ROW LEVEL SECURITY", "isolamento: public.units"),
            ("DROP POLICY current_company ON units", "politicas: public.units.current_company"),
            ("ALTER POLICY oneself ON users USING (true)", "politicas: public.users.oneself"),
            ("ALTER TABLE audit_events DISABLE TRIGGER append_only", "gatilhos: public.audit_events.append_only"),
            ("GRANT EXECUTE ON FUNCTION actor_role() TO PUBLIC", "funcoes: public.actor_role()"),
        ):
            self.query(statement)
            with self.subTest(statement=statement):
                self.assertIn(expected, backup.differences(before, self.snapshot(self.name)))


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
            backup.read_manifest(path)  # confere o par: o resumo do manifesto é o do próprio dump
            self.assertEqual(self.restore(path, self.new_name()), [])

    async def test_failure_of_one_does_not_affect_the_other(self):
        inside, release, original = threading.Event(), threading.Event(), backup.describe
        failing = threading.local()

        def describe(connection):
            if getattr(failing, "now", False):
                raise OpsError("falha")
            inside.set()
            release.wait(60)
            return original(connection)

        def fail() -> None:
            failing.now = True
            with self.assertRaisesRegex(OpsError, "falha"):
                self.create()

        with patch.object(backup, "describe", describe):
            slow = asyncio.create_task(asyncio.to_thread(self.create))
            await asyncio.to_thread(inside.wait, 60)
            await asyncio.to_thread(fail)
            release.set()
            path = await slow
        self.assertEqual(list(self.folder.iterdir()), [path])
        backup.read_manifest(path)

    async def test_failure_at_any_step_leaves_nothing(self):
        steps = {
            "pg_dump": patch.object(backup.Server, "tool", side_effect=OpsError("falha")),
            "retrato": patch.object(backup, "describe", side_effect=OpsError("falha")),
            "manifesto": patch.object(backup, "_write_durably", side_effect=OSError("disco cheio")),
            "publicação": patch.object(Path, "rename", side_effect=OSError("acesso negado")),
        }
        for step, failing in steps.items():
            with self.subTest(step=step):
                with failing, self.assertRaises((OpsError, OSError)):
                    self.create()
                self.assertEqual(list(self.folder.iterdir()), [])

    async def test_leftovers_of_others_are_kept(self):
        other = self.folder / ".parcial-de-outra-execucao"
        other.mkdir()
        self.create()
        self.assertTrue(other.exists())

    async def test_backup_does_not_run_during_a_migration(self):
        with psycopg.connect(**self.admin.settings.connection("migrando")) as connection:
            connection.execute("SELECT pg_advisory_xact_lock(7303001)")
            with self.assertRaisesRegex(OpsError, "migração em andamento"):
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
                backup.connect(self.admin.settings) as connection,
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
            self.assertRaisesRegex(OpsError, "reiniciada"),
        ):
            self.create()


class DiscardTests(BackupTestCase):
    def refused(self, name: str, reason: str, server: backup.Server | None = None) -> None:
        with self.assertRaisesRegex(OpsError, reason):
            backup.discard(server or self.admin, name)
        self.assertTrue(self.exists(name))

    def comment(self, name: str) -> str:
        return self.value("SELECT shobj_description(oid, 'pg_database') FROM pg_database WHERE datname = %s", name)

    def set_comment(self, name: str, text: str) -> None:
        statement = sql.SQL("COMMENT ON DATABASE {} IS {}").format(sql.Identifier(name), sql.Literal(text))
        self.query(statement.as_string())

    async def test_restored_database_is_deleted(self):
        self.restore(self.create())
        backup.discard(self.admin, self.target)
        self.assertFalse(self.exists(self.target))
        self.assertTrue(self.exists(self.name))
        with self.assertRaisesRegex(OpsError, "não existe"):
            backup.discard(self.admin, self.target)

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
        with psycopg.connect(**self.admin.settings.connection("em-uso", self.target)):
            self.refused(self.target, "em uso")
        self.query_in(self.target, "INSERT INTO companies (name) VALUES ('Trabalho novo')")
        self.refused(self.target, "mudou depois da restauração")
        self.query_in(self.target, "SELECT 1")  # uma recusa deixa o banco aberto como estava

    async def test_nothing_enters_between_the_check_and_the_deletion(self):
        """Quem conectasse, gravasse e saísse nesse intervalo perderia o que gravou (DT-30)."""
        self.restore(self.create())
        check, entered = backup._fingerprint, []

        def check_and_write(connection):
            found = check(connection)
            with contextlib.suppress(psycopg.OperationalError):
                self.query_in(self.target, "INSERT INTO companies (name) VALUES ('Trabalho novo')")
                entered.append(self.target)
            return found

        with patch.object(backup, "_fingerprint", side_effect=check_and_write):
            backup.discard(self.admin, self.target)
        self.assertEqual((entered, self.exists(self.target)), ([], False))

    async def test_whoever_was_entering_is_waited_for(self):
        """A conexão começou antes de a porta fechar e ainda não disse em que banco quer entrar."""
        self.restore(self.create())
        settings = self.admin.settings
        asked = b"\x00\x03\x00\x00" + f"user\0{settings.username}\0database\0{self.target}\0\0".encode()
        with socket.create_connection((settings.host, settings.port), 5) as entering:
            entering.sendall((len(asked) + 4).to_bytes(4) + asked)
            self.assertTrue(entering.recv(1))  # o servidor pediu a senha, e ninguém responde
            with patch.object(backup, "ENTERING_SECONDS", 0.5):
                self.refused(self.target, "em uso")
        backup.discard(self.admin, self.target)
        self.assertFalse(self.exists(self.target))

    async def test_a_second_deletion_does_not_open_the_door_of_the_first(self):
        self.restore(self.create())
        check, entered = backup._fingerprint, []

        def check_and_try_again(connection):
            found = check(connection)
            with self.assertRaisesRegex(OpsError, "outra exclusão"):
                backup.discard(self.admin, self.target)
            with contextlib.suppress(psycopg.OperationalError):
                self.query_in(self.target, "INSERT INTO companies (name) VALUES ('Trabalho novo')")
                entered.append(self.target)
            return found

        with patch.object(backup, "_fingerprint", side_effect=check_and_try_again) as counted:
            backup.discard(self.admin, self.target)
        self.assertEqual((entered, counted.call_count, self.exists(self.target)), ([], 1, False))

    async def test_an_interrupted_deletion_can_be_repeated(self):
        """O computador desligou com a porta já fechada: repetir o comando termina o trabalho."""
        self.restore(self.create())
        admin("ALTER DATABASE {} ALLOW_CONNECTIONS false", self.target)
        backup.discard(self.admin, self.target)
        self.assertFalse(self.exists(self.target))

    async def test_other_servers_are_refused_before_anything(self):
        self.restore(self.create())
        settings = self.settings(AdminDatabase)
        with self.assertRaisesRegex(OpsError, "não está em execução"):
            backup.Server(settings, "projeto-inexistente")
        with patch.object(backup.Server, "tool") as tool:
            tool.return_value.stdout = b"123\n"
            with self.assertRaisesRegex(OpsError, "outro servidor"):
                backup.Server(settings, PROJECT)
        configured = patch.object(backup, "require_database_settings", side_effect=self.settings)
        with configured, self.assertRaisesRegex(SystemExit, "não está em execução"):
            backup.main(["--project", "projeto-inexistente", "discard", self.target])
        self.assertTrue(self.exists(self.target))


if __name__ == "__main__":
    unittest.main()
