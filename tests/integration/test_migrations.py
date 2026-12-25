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
HEAD = "0060"
# Uma sessão como a API abriria na versão atual.
OPENED = (
    "SELECT open_session(email, '$argon2id$ficticio', NULL, clock_timestamp(), sha256(email::bytea), NULL, false, "
    "NULL, 12, 30, 60, gen_random_uuid()) FROM users WHERE name"
)
# Em SQL, porque os modelos já são os da versão atual.
PREVIOUS_RECORDS = """
WITH c AS (INSERT INTO companies (name) VALUES ('Empresa da versão anterior') RETURNING id),
     u AS (INSERT INTO users (name, email, deactivated_at) VALUES
           ('Ana', 'ana@demo.example', NULL), ('Carla', 'carla@demo.example', now()) RETURNING id, deactivated_at)
INSERT INTO company_memberships (company_id, user_id, deactivated_at) SELECT c.id, u.id, u.deactivated_at FROM c, u
"""


# Ana, Bruno e Davi com senha, em uma empresa, e Carla já desligada. Serve para versões sem access_since.
FORMER_RECORDS = """
WITH c AS (INSERT INTO companies (name) VALUES ('Empresa fictícia') RETURNING id),
     u AS (INSERT INTO users (name, email) SELECT n, lower(n) || '@demo.example'
           FROM unnest(ARRAY['Ana', 'Bruno', 'Carla', 'Davi']) AS n RETURNING id, name),
     k AS (INSERT INTO user_credentials SELECT id, '$argon2id$ficticio' FROM u WHERE name <> 'Carla')
INSERT INTO company_memberships (company_id, user_id, role, deactivated_at)
SELECT c.id, u.id, CASE u.name WHEN 'Ana' THEN 'owner' ELSE 'manager' END, CASE u.name WHEN 'Carla' THEN now() END
FROM c, u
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
        self.assertEqual(self.value(tables), 63)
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
            "INSERT INTO invitations (company_id, email, role, expires_at) "
            "SELECT id, 'x@demo.example', 'owner', now() + interval '1 day' FROM companies LIMIT 1"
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
        # Estas tabelas ganham colunas, então a volta é que confere o conteúdo delas.
        changed = {f"public.{name}" for name in ("alembic_version", "company_memberships", "user_credentials", "users")}
        self.assertEqual(
            {name: after[name] for name in before["tabelas"].keys() - changed},
            {name: before["tabelas"][name] for name in before["tabelas"].keys() - changed},
        )
        self.assertEqual(self.value("SELECT count(*) FROM company_memberships WHERE access_since IS NULL"), 0)
        self.assertEqual((after["public.sessions"]["linhas"], after["public.account_events"]["linhas"]), (0, 0))
        command.downgrade(self.config, "0009")
        self.assertEqual(differences(before, self.snapshot()), [])  # inclui funções, gatilhos e permissões

        command.upgrade(self.config, HEAD)
        self.query(OPENED + " LIKE %s", "Ana%")
        with self.assertRaisesRegex(RuntimeError, "trilha da conta"):
            command.downgrade(self.config, "0009")
        self.assertEqual((self.version(), self.value("SELECT count(*) FROM sessions")), (HEAD, 1))

    async def test_sessions_from_0010_are_ended(self):
        await self.upgrade_with_sessions("0010")

    async def test_sessions_from_0011_are_ended(self):
        await self.upgrade_with_sessions("0011")

    async def upgrade_with_sessions(self, start: str) -> None:
        """O banco não sabe quando os vínculos antigos mudaram: ninguém continua dentro sem uma senha nova."""
        command.upgrade(self.config, start)
        self.query(FORMER_RECORDS)
        login = (
            "SELECT open_session(email, '$argon2id$ficticio', NULL, sha256(email::bytea), 12, gen_random_uuid()) "
            "FROM users WHERE name LIKE %s"
        )
        self.query(login, "%")
        # Bruno está parado há duas horas, e o prazo total de Davi já passou.
        for name, hours in (("Bruno", 2), ("Davi", 13)):
            self.query(
                "UPDATE sessions SET created_at = created_at - h, password_confirmed_at = password_confirmed_at - h, "
                "last_activity_at = last_activity_at - h, expires_at = expires_at - h FROM (SELECT %s * interval "
                "'1 hour' AS h) AS t WHERE user_id = (SELECT id FROM users WHERE name = %s)",
                hours,
                name,
            )
        choice = (
            "SELECT choose_company(token_hash, sha256('novo'), company_id, 30, 60, gen_random_uuid()) FROM sessions "
            "WHERE user_id = (SELECT id FROM users WHERE name = %s)"
        )
        self.assertEqual(self.query(choice, "Ana"), [("ready",)])
        before, people = self.snapshot(), self.value("SELECT count(*) FROM company_memberships")

        command.upgrade(self.config, HEAD)
        reasons = "SELECT u.name, s.end_reason FROM sessions s JOIN users u ON u.id = s.user_id ORDER BY 1"
        self.assertEqual(self.query(reasons), [("Ana", "access_changed"), ("Bruno", "idle"), ("Davi", None)])
        self.assertEqual(self.value("SELECT count(*) FROM account_events WHERE action = 'session.revoked'"), 1)
        # Todos os vínculos, inclusive o desativado, são mais novos que qualquer senha já conferida.
        newer = (
            "SELECT count(*) FROM company_memberships "
            "WHERE access_since > (SELECT max(password_confirmed_at) FROM sessions)"
        )
        self.assertEqual((self.value(newer), people), (4, 4))
        command.downgrade(self.config, start)
        # Estrutura, funções, regras, gatilhos e permissões voltam iguais. Só o que aconteceu com as sessões fica.
        changed = ["tabelas: public.account_events", "tabelas: public.sessions"]
        self.assertEqual(differences(before, self.snapshot()), changed)

        command.upgrade(self.config, HEAD)
        self.query("DELETE FROM sessions WHERE %s", True)
        # A senha certa já não basta: a conta é antiga, e ninguém provou que o e-mail é dela.
        self.assertEqual(self.query(OPENED + " = %s", "Ana"), [("email",)])
        self.query("UPDATE users SET email_verified_at = now() WHERE name = %s", "Bruno")
        # Bruno é gerente: comprovado o e-mail, falta cadastrar o segundo fator.
        self.assertEqual(self.query(OPENED + " = %s", "Bruno"), [("enrollment",)])

    async def test_attempts_from_0012_keep_their_waits(self):
        """Atualizar não perdoa quem estava em espera, e não encerra as sessões. Voltar também não."""
        command.upgrade(self.config, "0012")
        self.query(FORMER_RECORDS)
        self.query(
            "SELECT open_session(email, '$argon2id$ficticio', NULL, clock_timestamp(), sha256(email::bytea), 12, 30, "
            "60, gen_random_uuid()) FROM users WHERE name = %s",
            "Ana",
        )
        self.query(
            "INSERT INTO password_attempts (purpose, email_hash, failures, last_attempt_at, blocked_until) "
            "SELECT p, sha256('x'), 5, now(), now() + interval '1 minute' FROM unnest(%s::text[]) AS p",
            ["sign_in", "invitation"],
        )
        before = self.snapshot()
        command.upgrade(self.config, HEAD)
        waiting = "SELECT purpose, failures, blocked_until > now(), reserved_at FROM password_attempts ORDER BY 1"
        self.assertEqual(self.query(waiting), [("invitation", 5, True, []), ("sign_in", 5, True, [])])
        self.assertEqual(self.value("SELECT count(*) FROM sessions WHERE ended_at IS NULL"), 1)
        self.assertEqual(self.value("SELECT sum(consecutive_refusals) FROM user_credentials"), 0)
        self.query("INSERT INTO password_attempts VALUES ('reauthentication', sha256('y'), 1, now())")
        command.downgrade(self.config, "0012")
        self.assertEqual(differences(before, self.snapshot()), [])

    async def test_links_known_by_who_invited_stop_working(self):
        """Até a 0013, quem convidava recebia o link: aceitá-lo não provaria nada sobre o e-mail."""
        command.upgrade(self.config, "0013")
        self.query(FORMER_RECORDS)
        self.query(
            "INSERT INTO invitations (company_id, email, role, token_hash, expires_at, invited_by) "
            "SELECT m.company_id, 'x' || lower(u.name) || '@demo.example', 'owner', sha256(u.email::bytea), "
            "now() + interval '1 day', CASE u.name WHEN 'Ana' THEN u.id END "
            "FROM users u JOIN company_memberships m ON m.user_id = u.id WHERE u.name IN ('Ana', 'Bruno')"
        )
        command.upgrade(self.config, HEAD)
        self.assertEqual(self.query("SELECT DISTINCT status FROM invitations"), [("cancelled",)])
        told = "SELECT action, resource_type FROM audit_events ORDER BY 1"
        self.assertEqual(
            self.query(told), [("activation.cancelled", "activation"), ("invitation.cancelled", "invitation")]
        )
        self.assertEqual(self.value("SELECT count(*) FROM users WHERE email_verified_at IS NOT NULL"), 0)
        self.assertEqual(self.value("SELECT count(*) FROM outgoing_emails"), 0)

        before = self.snapshot()
        command.downgrade(self.config, "0013")
        self.assertEqual(self.value("SELECT count(DISTINCT token_hash) FROM invitations"), 2)
        command.upgrade(self.config, HEAD)
        # Um diário refeito é outro diário, porque não sabe do que foi apagado enquanto não existia.
        self.assertEqual(differences(before, self.snapshot()), ["tabelas: public.erasures"])

    async def test_reversal_that_would_forget_proven_emails_is_refused(self):
        command.upgrade(self.config, HEAD)
        self.query("INSERT INTO users (name, email, email_verified_at) VALUES ('Ana', 'ana@demo.example', now())")
        with self.assertRaisesRegex(RuntimeError, "e-mails comprovados"):
            command.downgrade(self.config, "0013")
        self.assertEqual(self.version(), HEAD)

    async def test_reversal_that_would_reopen_a_recovery_is_refused(self):
        command.upgrade(self.config, HEAD)
        self.query(FORMER_RECORDS)
        self.query(
            "INSERT INTO totp_factors (user_id, secret, key_version, activated_at, last_counter, reset_suspended_at) "
            "SELECT id, sha512('x') || sha512('y'), 1, now(), 1, now() FROM users WHERE name = 'Ana'"
        )
        with self.assertRaisesRegex(RuntimeError, "recuperações por link suspensas"):
            command.downgrade(self.config, "0019")
        self.assertEqual(self.version(), HEAD)

    async def test_reversal_to_0013_leaves_everything_as_it_was(self):
        command.upgrade(self.config, "0013")
        self.query(FORMER_RECORDS)
        before = self.snapshot()
        command.upgrade(self.config, HEAD)
        command.downgrade(self.config, "0013")
        self.assertEqual(differences(before, self.snapshot()), [])

    async def test_every_published_version_updates_and_goes_back_with_records(self):
        """Quem parou em qualquer versão da entrega 4 chega à atual e, se nada novo foi gravado, volta igual."""
        command.upgrade(self.config, "0012")
        self.query(FORMER_RECORDS)
        for revision in (
            "0014",
            "0015",
            "0016",
            "0017",
            "0018",
            "0019",
            "0020",
            "0021",
            "0022",
            "0023",
            "0024",
            "0025",
        ):
            with self.subTest(revision=revision):
                command.upgrade(self.config, revision)
                before = self.snapshot()
                command.upgrade(self.config, HEAD)
                self.assertEqual(self.value("SELECT count(*) FROM company_memberships"), 4)
                command.downgrade(self.config, revision)
                self.assertEqual((self.version(), differences(before, self.snapshot())), (revision, []))

    async def test_what_was_spent_is_kept_and_goes_to_the_question(self):
        """Antes da 0056, cada tentativa apontava para a própria resposta. Uma, aqui, é de uma conversa já apagada."""
        command.upgrade(self.config, "0055")
        self.query(FORMER_RECORDS)
        self.query("""
            SET session_replication_role = replica;
            WITH who AS (SELECT company_id, user_id FROM company_memberships LIMIT 1),
                 talk AS (INSERT INTO conversations (company_id, user_id, request_key)
                          SELECT company_id, user_id, gen_random_uuid() FROM who RETURNING *),
                 asked AS (INSERT INTO chat_questions (company_id, user_id, conversation_id, request_key, number, body)
                           SELECT company_id, user_id, id, gen_random_uuid(), 1, 'Oi' FROM talk RETURNING *),
                 tries AS (INSERT INTO chat_answers (company_id, user_id, question_id, conversation_id, attempt, state,
                                                     started_at, deadline_at, ended_at, failure)
                           SELECT company_id, user_id, id, conversation_id, n, 'failed', now(), now(), now(), 'interno'
                           FROM asked, generate_series(1, 2) n RETURNING *)
            INSERT INTO ai_usage (id, company_id, user_id, feature, origin_id, provider, model, price_version,
                                  simulated, state, reserved, cost, input_tokens, output_tokens, cached_tokens,
                                  created_at, expires_at, ended_at)
            SELECT gen_random_uuid(), company_id, user_id, 'conversation', origin, 'simulado', 'simulado', 'v1',
                   true, 'settled', 9, 7, 1, 1, 0, now(), now(), now()
            FROM who, (SELECT id FROM tries UNION ALL SELECT gen_random_uuid()) AS made (origin);
            SET session_replication_role = DEFAULT
        """)
        kept = "SELECT id, cost, counted, origin_id FROM ai_usage ORDER BY id"
        before = self.query(kept)
        command.upgrade(self.config, "0056")
        after = self.query("SELECT id, cost, counted, attempt_id FROM ai_usage ORDER BY id")
        self.assertEqual(after, before)
        found = self.query(
            "SELECT count(*), count(DISTINCT u.origin_id) FROM ai_usage u JOIN chat_questions q ON q.id = u.origin_id"
        )
        self.assertEqual(found, [(2, 1)])  # as duas tentativas são da mesma pergunta
        self.assertEqual(self.value("SELECT count(*) FROM ai_usage WHERE origin_id = attempt_id"), 1)
        command.downgrade(self.config, "0055")
        self.assertEqual(self.query(kept), before)

    async def test_a_session_already_open_starts_to_be_counted(self):
        """Quem estava dentro continua, e a primeira troca depois da 0057 já é outro contexto."""
        command.upgrade(self.config, "0056")
        self.query(FORMER_RECORDS)
        self.query(OPENED + " = 'Ana'")
        command.upgrade(self.config, "0057")
        epoch = "SELECT epoch FROM sessions"
        self.assertEqual(self.value(epoch), 1)
        self.query("UPDATE sessions SET company_id = NULL")  # só há uma empresa, e a sessão já nasceu nela
        self.assertEqual(self.value(epoch), 2)
        command.downgrade(self.config, "0056")
        command.upgrade(self.config, "0057")
        self.assertEqual(self.value(epoch), 1)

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
