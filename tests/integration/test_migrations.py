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
HEAD = "0011"
# Em SQL, porque os modelos já são os da versão atual.
PREVIOUS_RECORDS = """
WITH c AS (INSERT INTO companies (name) VALUES ('Empresa da versão anterior') RETURNING id),
     u AS (INSERT INTO users (name, email, deactivated_at) VALUES
           ('Ana', 'ana@demo.example', NULL), ('Carla', 'carla@demo.example', now()) RETURNING id, deactivated_at)
INSERT INTO company_memberships (company_id, user_id, deactivated_at) SELECT c.id, u.id, u.deactivated_at FROM c, u
"""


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
        command.upgrade(self.config, HEAD)
        # Falha se os modelos tiverem algo que as migrações não têm.
        command.check(alembic_config(self.settings(MigrationDatabase)))
        tables = "SELECT count(*) FROM pg_tables WHERE schemaname IN ('public', 'fila')"
        functions = "SELECT count(*) FROM pg_proc WHERE pronamespace = 'public'::regnamespace"
        self.assertEqual(self.value(tables), 18)
        command.downgrade(self.config, "base")
        # Sobra só a tabela de controle, vazia.
        self.assertEqual((self.value(tables), self.value(functions)), (1, 0))
        command.upgrade(self.config, HEAD)
        self.assertEqual(self.version(), HEAD)

    async def test_first_records_survive_the_queue_and_the_permissions(self):
        command.upgrade(self.config, "0001")
        self.query(PREVIOUS_RECORDS)
        before = self.snapshot()
        command.upgrade(self.config, "0003")
        added = ("task_results", "fila", "alembic_version", "donos_e_permissoes")
        changed = [d for d in differences(before, self.snapshot()) if not any(name in d for name in added)]
        self.assertEqual(changed, [])

    async def test_previous_version_receives_the_lowest_role_and_can_go_back(self):
        """Um banco da entrega 3, com cadastros e uma pessoa já desligada."""
        command.upgrade(self.config, "0003")
        self.query(PREVIOUS_RECORDS)
        before = self.snapshot()
        people = "SELECT name, email, deactivated_at IS NULL FROM users ORDER BY name"
        previous = self.query(people)
        command.upgrade(self.config, HEAD)
        roles = "SELECT DISTINCT role, can_view_costs, can_curate FROM company_memberships"
        self.assertEqual(self.query(roles), [("seller", False, False)])
        self.assertEqual(self.query(people), previous)
        # Sem ninguém promovido e sem auditoria, a volta não perde nada: tudo fica igual, até as permissões.
        command.downgrade(self.config, "0003")
        self.assertEqual(differences(before, self.snapshot()), [])

    async def test_catalog_keeps_known_actions_and_refuses_the_others(self):
        command.upgrade(self.config, "0005")
        self.query(PREVIOUS_RECORDS.replace("user_id, d", "user_id, role, d").replace("u.id, u", "u.id, 'seller', u"))
        event = (
            "INSERT INTO audit_events (company_id, action, resource_type, outcome, correlation_id) "
            "SELECT id, %s, %s, 'succeeded', gen_random_uuid() FROM companies"
        )
        actions = "SELECT action FROM audit_events ORDER BY id"
        self.query(event, "unit.renamed", "unit")
        before = self.snapshot()
        command.upgrade(self.config, "0006")
        self.assertEqual(self.query(actions), [("unit.renamed",)])
        command.downgrade(self.config, "0005")
        self.assertEqual(differences(before, self.snapshot()), [])

        self.query(event, "ana.silva", "ana")
        with self.assertRaisesRegex(CommandError, "ck_audit_events_action_known"):
            command.upgrade(self.config, "0006")
        self.assertEqual((self.version(), len(self.query(actions))), ("0005", 2))

    async def test_invitation_stuck_by_an_interruption_works_again(self):
        """Na 0008, uma queda na quinta tentativa deixava o convite pendente e sem nenhuma."""
        command.upgrade(self.config, "0008")
        self.query(PREVIOUS_RECORDS.replace("user_id, d", "user_id, role, d").replace("u.id, u", "u.id, 'seller', u"))
        self.query(
            "INSERT INTO invitations (company_id, email, role, token_hash, expires_at, failed_attempts) "
            "SELECT id, 'dona@demo.example', 'owner', sha256('x'), now() + interval '1 day', 5 FROM companies"
        )
        denied = (
            "INSERT INTO audit_events (company_id, action, resource_type, resource_id, outcome, correlation_id) "
            "SELECT company_id, 'activation.accepted', 'activation', id, 'denied', gen_random_uuid() FROM invitations"
        )
        for _ in range(3):
            self.query(denied)
        attempts = "SELECT status, failed_attempts FROM invitations"
        command.upgrade(self.config, "0009")
        self.assertEqual(self.query(attempts), [("pending", 3)])
        before = self.snapshot()
        command.downgrade(self.config, "0008")
        command.upgrade(self.config, "0009")
        self.assertEqual(differences(before, self.snapshot()), [])

    async def test_going_back_restores_the_previous_functions(self):
        command.upgrade(self.config, "0008")
        before = self.snapshot()
        command.upgrade(self.config, "0009")
        self.assertNotEqual(differences(before, self.snapshot()), [])
        command.downgrade(self.config, "0008")
        self.assertEqual(differences(before, self.snapshot()), [])

    async def test_future_update_and_reversal_keep_existing_records(self):
        command.upgrade(self.config, HEAD)
        await self.fill()
        current = self.snapshot()
        command.upgrade(self.config, "t001")
        self.assertEqual(self.value("SELECT count(*) FROM companies WHERE short_name = left(name, 20)"), 2)
        command.downgrade(self.config, HEAD)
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
        self.query(PREVIOUS_RECORDS)
        with self.assertRaisesRegex(RuntimeError, "cadastros"):
            command.downgrade(self.config, "base")
        # A reversão inteira é uma transação: nem a parte que era permitida foi aplicada.
        self.assertEqual((self.version(), self.value("SELECT count(*) FROM users")), ("0003", 2))

    async def test_reversal_that_would_erase_roles_or_the_audit_is_refused(self):
        command.upgrade(self.config, HEAD)
        self.query(PREVIOUS_RECORDS.replace("user_id, d", "user_id, role, d").replace("u.id, u", "u.id, 'seller', u"))
        promote = "UPDATE company_memberships SET role = 'admin'"
        demote = "UPDATE company_memberships SET role = 'seller'"
        event = (
            "INSERT INTO audit_events (company_id, action, resource_type, outcome, correlation_id) "
            "SELECT id, 'unit.created', 'unit', 'succeeded', gen_random_uuid() FROM companies"
        )
        for statement, undo in ((promote, demote), (event, "SELECT 1")):
            self.query(statement)
            with self.subTest(statement=statement), self.assertRaisesRegex(RuntimeError, "perfis ou registros"):
                command.downgrade(self.config, "0003")
            # A recusa desfez tudo: o isolamento, que sai antes, continua ligado.
            self.assertEqual(self.version(), HEAD)
            self.assertTrue(self.value("SELECT relrowsecurity FROM pg_class WHERE relname = 'users'"))
            self.query(undo)

    async def test_invitations_arrive_and_leave_without_touching_the_rest(self):
        """A partir de um banco da base da entrega 4, com cadastros e trilha."""
        command.upgrade(self.config, "0006")
        await self.fill()
        self.query(
            "INSERT INTO audit_events (company_id, action, resource_type, outcome, correlation_id) "
            "SELECT id, 'unit.created', 'unit', 'succeeded', gen_random_uuid() FROM companies"
        )
        before = self.snapshot()
        command.upgrade(self.config, HEAD)
        self.assertEqual(self.value("SELECT count(*) FROM user_credentials"), 0)  # ninguém ganha uma senha
        command.downgrade(self.config, "0006")
        self.assertEqual(differences(before, self.snapshot()), [])

        command.upgrade(self.config, HEAD)
        password = "INSERT INTO user_credentials SELECT id, '$argon2id$ficticio' FROM users LIMIT 1"
        invitation = (
            "INSERT INTO invitations (company_id, email, role, token_hash, expires_at) "
            "SELECT id, 'x@demo.example', 'owner', sha256('x'), now() + interval '1 day' FROM companies LIMIT 1"
        )
        event = (
            "INSERT INTO audit_events (company_id, action, resource_type, outcome, correlation_id) "
            "SELECT id, 'company.created', 'company', 'succeeded', gen_random_uuid() FROM companies LIMIT 1"
        )
        for statement, undo in (
            (password, "DELETE FROM user_credentials"),
            (invitation, "DELETE FROM invitations"),
            (event, "SELECT 1"),
        ):
            self.query(statement)
            with self.subTest(statement=statement), self.assertRaisesRegex(RuntimeError, "senhas, convites"):
                command.downgrade(self.config, "0006")
            # A recusa desfez a reversão inteira: a API continua sem poder criar vínculos.
            self.assertEqual(self.version(), HEAD)
            allowed = "SELECT has_table_privilege('bling_ai_api', 'company_memberships', 'INSERT')"
            self.assertFalse(self.value(allowed))
            self.query(undo)

    async def test_sessions_arrive_and_leave_without_touching_the_rest(self):
        """A partir de um banco da 4.1, com cadastros, senhas e trilha."""
        command.upgrade(self.config, "0009")
        await self.fill()
        self.query("INSERT INTO user_credentials SELECT id, '$argon2id$ficticio' FROM users")
        self.query(
            "INSERT INTO audit_events (company_id, action, resource_type, outcome, correlation_id) "
            "SELECT id, 'unit.created', 'unit', 'succeeded', gen_random_uuid() FROM companies"
        )
        before = self.snapshot()
        command.upgrade(self.config, HEAD)
        after = self.snapshot()["tabelas"]
        self.assertEqual(
            {name: after[name] for name in before["tabelas"] if name != "public.alembic_version"},
            {name: found for name, found in before["tabelas"].items() if name != "public.alembic_version"},
        )
        self.assertEqual((after["public.sessions"]["linhas"], after["public.account_events"]["linhas"]), (0, 0))
        command.downgrade(self.config, "0009")
        self.assertEqual(differences(before, self.snapshot()), [])  # inclui funções, gatilhos e permissões

        command.upgrade(self.config, HEAD)
        opened = "SELECT open_session(email, '$argon2id$ficticio', NULL, sha256('x'), 12, gen_random_uuid()) FROM users"
        self.query(opened + " WHERE name LIKE 'Ana%%' AND %s", True)
        with self.assertRaisesRegex(RuntimeError, "trilha da conta"):
            command.downgrade(self.config, "0009")
        self.assertEqual((self.version(), self.value("SELECT count(*) FROM sessions")), (HEAD, 1))

    async def test_sessions_opened_before_the_correction_keep_working(self):
        """Um banco que já tinha recebido a 0010, com sessões abertas e trilha."""
        command.upgrade(self.config, "0010")
        await self.fill()
        self.query("INSERT INTO user_credentials SELECT id, '$argon2id$ficticio' FROM users")
        opening = "SELECT open_session(email, '$argon2id$ficticio', NULL, sha256(email::bytea), 12, gen_random_uuid()) "
        self.query(opening + "FROM users WHERE deactivated_at IS NULL")
        columns = "id, token_hash, user_id, company_id, created_at, expires_at, last_activity_at, ended_at"
        opened = f"SELECT {columns} FROM sessions ORDER BY id"  # noqa: S608
        sessions, before = self.query(opened), self.snapshot()
        self.assertGreater(len(sessions), 1)

        command.upgrade(self.config, HEAD)
        self.assertEqual(self.query(opened), sessions)
        self.assertEqual(self.value("SELECT count(*) FROM sessions WHERE rotated_at IS NULL"), len(sessions))
        # A volta é permitida com a trilha preenchida, porque não apaga nenhum registro dela.
        command.downgrade(self.config, "0010")
        self.assertEqual(differences(before, self.snapshot()), [])  # inclui funções, regras e permissões
        self.assertEqual(self.query(opened), sessions)

        command.upgrade(self.config, HEAD)
        leaving = "SELECT close_session(token_hash, 30, 60, gen_random_uuid()) FROM sessions"
        self.assertEqual({row[0] for row in self.query(leaving)}, {"closed"})
        self.assertEqual(
            self.value("SELECT count(*) FROM account_events WHERE action = 'session.closed'"), len(sessions)
        )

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
        self.assertEqual((first_log() + second_log()).count(f"Migração {HEAD}: aplicando."), 1)
        self.assertEqual(self.query("SELECT version_num FROM alembic_version"), [(HEAD,)])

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
