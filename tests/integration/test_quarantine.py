"""Um banco restaurado não deixa ninguém entrar até ser revisado, e não devolve o que foi retirado depois do backup."""

import argparse
import contextlib
import io
import re
import unittest
import uuid
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import psycopg
import test_recovery
from access_support import ANA, AURORA, BRUNO, CARLA, DAVI, ELISA, FABIO, GABI, HUGO, A, B, identity, unit
from cryptography.fernet import Fernet
from invitation_support import NEW_PASSWORD, PASSWORD
from mail_support import code_for
from session_support import SETTINGS
from support import PROJECT, admin, test_settings

from app.access import computers, factors, invitations, links, own_account, recovery, sessions
from app.access.accounts import SignInRefused
from app.access.email_proof import ProofRefused
from app.access.factor_keys import FactorKeys
from app.access.permissions import Role
from app.access.sessions import Step
from app.config import AdminDatabase, ApiDatabase, BackupDatabase, BlingSettings, MigrationDatabase, WorkerDatabase
from app.database.errors import DatabaseError
from app.integrations.contracts import Authorization
from app.integrations.storage import DatabaseConnections
from ops import access, backup, provision, quarantine
from ops.server import OpsError, Server, is_quarantined


class QuarantineTestCase(test_recovery.RecoveryTestCase):
    factor_required = False

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder, self.origin = Path(folder.name), self.name
        self.target = f"bling_ai_test_restore_{uuid.uuid4().hex[:8]}"
        self.addCleanup(admin, "DROP DATABASE IF EXISTS {} WITH (FORCE)", self.target)
        self.admin = self.server(AdminDatabase)
        self.keys = SETTINGS.keys()
        for person in (ELISA, GABI):
            self.give_password(person)

    def back_up(self) -> Path:
        return backup.create(self.server(BackupDatabase), self.folder)

    def restore(self, path: Path) -> None:
        self.assertEqual(backup.restore(self.admin, path, self.target)[1], [])

    def review(self, keys: FactorKeys | None = None, **options) -> quarantine.Review:
        return quarantine.review(self.admin, self.target, keys or self.keys, **options)

    def notes(self, found: quarantine.Review) -> dict[tuple[uuid.UUID, uuid.UUID], tuple[str, bool]]:
        return {(item.company, item.person): (note, allowed) for item, note, allowed in found.lines}

    def release(self, *people: uuid.UUID, keys: FactorKeys | None = None, **options) -> tuple[int, int, list[str]]:
        """Confirma os acessos destas pessoas; sem nenhuma, todos os que podem ser confirmados."""
        found = self.review(keys, trust=options.get("trust", True))
        keep = {
            n
            for n, (item, _, allowed) in enumerate(found.lines, 1)
            if (item.person in people or not people and allowed)
        }
        if options.get("trust") is False:  # sem a origem, quem opera responde também pelas provas
            options = {"emails": keep, "factors": self.with_factor(found, keep)} | options
        return quarantine.release(self.admin, self.target, keys or self.keys, found.code, keep, **options)

    def with_factor(self, found: quarantine.Review, numbers: set[int]) -> set[int]:
        return {number for number in numbers if found.lines[number - 1][0].person in found.protected}

    def query_in_target(self, statement: str):
        with psycopg.connect(**self.admin.settings.connection("conferencia", self.target)) as connection:
            return connection.execute(statement).fetchone()[0]

    def move(self, name: str) -> None:
        """Daqui em diante, tudo no teste usa este banco, como se POSTGRES_DB tivesse mudado."""
        self.name = name
        self.database, self.worker = self.open(ApiDatabase), self.open(WorkerDatabase)

    def closed(self, kind) -> bool:
        try:
            psycopg.connect(**test_settings(kind, self.target).connection("intruso")).close()
        except psycopg.OperationalError:
            return True
        return False


class ClosedTests(QuarantineTestCase):
    async def test_nobody_enters_at_any_moment_of_the_restore(self):
        seen = []

        def watch(moment, action):
            def run(*arguments, **options):
                seen.append((moment, [self.closed(kind) for kind in (ApiDatabase, WorkerDatabase, BackupDatabase)]))
                return action(*arguments, **options)

            return run

        path = self.back_up()
        with (
            patch.object(backup, "provision_database", watch("criado", backup.provision_database)),
            patch.object(Server, "tool", watch("antes dos dados", Server.tool)),
            patch.object(backup, "describe", watch("com os dados", backup.describe)),
        ):
            self.restore(path)
        self.assertEqual({moment for moment, _ in seen}, {"criado", "antes dos dados", "com os dados"})
        self.assertEqual({all(closed) for _, closed in seen}, {True}, seen)
        for kind in (ApiDatabase, WorkerDatabase, BackupDatabase):
            self.assertTrue(self.closed(kind), kind)
        # Um backup antigo ainda precisa das migrações.
        self.assertFalse(self.closed(MigrationDatabase))

    async def test_everything_is_refused_while_closed(self):
        link = await self.link(FABIO)
        self.restore(self.back_up())
        self.move(self.target)
        self.assertFalse(await self.database.is_available())
        for attempt in (
            self.open_session(ANA),
            recovery.request_reset(self.database, "ana@demo.example"),
            recovery.reset_password(self.database, SETTINGS, link, NEW_PASSWORD, ""),
            invitations.list_pending(self.database, identity(ANA)),
        ):
            with self.assertRaises(DatabaseError), self.assertNoLogs("app", "INFO"):
                await attempt
        # Os comandos locais também não abrem nem mexem no que ainda não foi revisado.
        settings = [test_settings(kind, self.target) for kind in provision.ROLES]
        with self.assertRaisesRegex(OpsError, "quarentena"):
            provision.provision(self.server(AdminDatabase), settings)
        with self.assertRaisesRegex(OpsError, "quarentena"):
            access.execute(self.server(MigrationDatabase), access.parse(["companies"]))
        self.assertTrue(self.closed(ApiDatabase))

    async def test_only_a_finished_restore_can_be_released(self):
        with self.assertRaisesRegex(OpsError, "formato"):
            quarantine.review(self.admin, self.origin, self.keys)
        self.restore(self.back_up())
        with psycopg.connect(**self.admin.settings.connection("teste", self.target), autocommit=True) as connection:
            self.assertTrue(is_quarantined(connection))
            connection.execute(f"COMMENT ON DATABASE {self.target} IS NULL")
        with self.assertRaisesRegex(OpsError, "Não há prova"):
            self.review()

    async def test_backup_of_an_older_version_is_updated_before_the_review(self):
        self.query("UPDATE alembic_version SET version_num = '0016'")
        self.restore(self.back_up())
        with self.assertRaisesRegex(OpsError, "alembic upgrade head"):
            self.review()


class ReleaseTests(QuarantineTestCase):
    async def test_what_changed_after_the_backup_does_not_come_back(self):
        """Desligamento, perfil, unidade, senha, aparelho e endereço, todos mudados depois do backup."""
        await self.protected(ANA)
        await self.protected(HUGO)
        old_phone = self.code(HUGO, 5)
        path = self.back_up()
        self.query("DELETE FROM unit_memberships WHERE user_id = %s AND company_id = %s", BRUNO, A)
        self.query("UPDATE company_memberships SET role = 'admin' WHERE user_id = %s", BRUNO)
        self.query(
            "UPDATE company_memberships SET deactivated_at = now() WHERE user_id = %s AND company_id = %s", FABIO, A
        )
        self.query("UPDATE users SET deactivated_at = now() WHERE id = %s", ELISA)
        self.query(
            "UPDATE users SET email = 'davi.novo@demo.example', email_verified_at = clock_timestamp() WHERE id = %s",
            DAVI,
        )
        self.query("DELETE FROM totp_factors WHERE user_id = %s", HUGO)
        self.lose_the_wait()
        await self.protected(HUGO)
        origin = self.state(self.origin)

        self.restore(path)
        found = self.review()
        notes = self.notes(found)
        self.assertEqual(notes[A, ANA], ("igual a hoje", True))
        self.assertEqual(notes[A, FABIO], ("hoje não tem acesso", False))
        self.assertEqual(notes[B, ELISA], ("hoje não tem acesso", False))
        self.assertEqual(notes[B, FABIO], ("igual a hoje", True))
        self.assertRegex(notes[A, BRUNO][0], r"hoje é diferente \(Administrador\)")
        self.assertRegex(notes[B, DAVI][0], "davi.novo@demo.example")
        self.assertNotIn((A, CARLA), notes)  # já estava desligada no backup
        refused = [n for n, (item, *_) in enumerate(found.lines, 1) if (item.company, item.person) == (A, FABIO)]
        with self.assertRaisesRegex(OpsError, "não podem ser confirmados"):
            quarantine.release(self.admin, self.target, self.keys, found.code, set(refused))
        kept, dropped, lost, _ = self.release()
        self.assertEqual((kept, dropped, lost), (len(found.lines) - 3, 3, []))

        self.move(self.target)
        self.lose_the_wait()
        # Quem foi desligado: nenhuma senha serve, e a conta recuperada não tem empresa nenhuma.
        for person in (ELISA, FABIO, BRUNO):
            with self.assertRaises(SignInRefused):
                await self.sign_in(person, PASSWORD)
        await self.reset(await self.link(BRUNO))
        self.lose_the_wait()
        opened = await sessions.open_session(self.database, SETTINGS, self.email(BRUNO), NEW_PASSWORD)
        self.assertEqual((opened.step, await self.choose(opened.token, A)), (Step.COMPANY, None))
        self.assertIsNone(await self.ask(ELISA))
        await self.reset(await self.link(FABIO))
        self.assertIs(await self.sign_in(FABIO, NEW_PASSWORD), Step.READY)  # só a outra empresa
        self.assertEqual(self.link_of(FABIO, A), (False, False, 0))
        # O endereço de hoje recebe o link; o antigo não identifica mais ninguém.
        self.assertEqual(self.email(DAVI), "davi.novo@demo.example")
        await recovery.request_reset(self.database, "davi@demo.example")
        self.assertEqual(self.value("SELECT count(*) FROM outgoing_emails WHERE user_id = %s", DAVI), 0)
        # O aparelho de hoje serve, e o que foi trocado, não.
        link = await self.link(HUGO)
        with self.assertRaises(factors.FactorRefused):
            await self.reset(link, old_phone)
        self.lose_the_wait()
        await self.reset(link, self.code(HUGO))
        self.assertEqual(self.state(self.origin), origin)

    async def test_addresses_changed_after_the_backup(self):
        """Davi e Elisa trocaram de endereço entre si. Um pedido de troca feito antes do backup não vale mais."""
        ana = (await self.open_session(ANA)).token
        await own_account.request_change(self.database, SETTINGS, ana, "ana.nova@demo.example")
        asked = self.value("SELECT id FROM outgoing_emails WHERE kind = 'change_email'")
        code = await code_for(self.worker, asked)
        path = self.back_up()
        change = "UPDATE users SET email = %s, email_verified_at = clock_timestamp() WHERE id = %s"
        elisa, davi = self.email(ELISA), self.email(DAVI)
        for person, email in ((ELISA, "provisorio@demo.example"), (DAVI, elisa), (ELISA, davi)):
            self.query(change, email, person)
        today = self.query("SELECT id, email, email_verified_at FROM users ORDER BY id")

        self.restore(path)
        self.release()
        self.move(self.target)
        self.assertEqual(self.query("SELECT id, email, email_verified_at FROM users ORDER BY id"), today)
        self.assertIsNone(await own_account.pending_change(self.database, ANA))
        await self.reset(await self.link(ANA))
        self.lose_the_wait()
        entered = await sessions.open_session(self.database, SETTINGS, self.email(ANA), NEW_PASSWORD)
        with self.assertRaises(ProofRefused):
            await own_account.confirm_change(self.database, SETTINGS, entered.token, code)
        self.assertEqual(self.email(ANA), "ana@demo.example")

    async def test_company_closed_after_the_backup_with_another_owner(self):
        """O proprietário de hoje não está no backup, e o de antes saiu: não há quem ponha no lugar, nem é preciso."""
        path = self.back_up()
        owner = self.value("INSERT INTO users (name, email) VALUES ('Nova Dona', 'dona@demo.example') RETURNING id")
        self.query("INSERT INTO company_memberships (company_id, user_id, role) VALUES (%s, %s, 'owner')", B, owner)
        self.query("UPDATE companies SET deactivated_at = now() WHERE id = %s", B)
        self.query("UPDATE users SET deactivated_at = now() WHERE id = %s", DAVI)
        self.restore(path)
        self.release()
        self.move(self.target)
        self.assertIsNotNone(self.value("SELECT deactivated_at FROM users WHERE id = %s", DAVI))
        self.assertIsNotNone(self.value("SELECT deactivated_at FROM companies WHERE id = %s", B))
        with self.assertRaisesRegex(Exception, "proprietário"):  # a regra voltou a valer
            self.query("UPDATE users SET deactivated_at = now() WHERE id = %s", ANA)

    def state(self, name: str) -> dict:
        with backup.connect(self.admin.settings, name) as connection:
            return backup.describe(connection)

    def link_of(self, person: uuid.UUID, company: uuid.UUID) -> tuple:
        return self.query(
            "SELECT m.deactivated_at IS NULL, m.can_view_costs OR m.can_curate, "
            "(SELECT count(*) FROM unit_memberships l WHERE l.user_id = m.user_id AND l.company_id = m.company_id) "
            "FROM company_memberships m WHERE m.user_id = %s AND m.company_id = %s",
            person,
            company,
        )[0]

    async def test_old_proofs_are_closed_and_the_person_recovers_alone(self):
        saved = (await self.protected(ANA)).recovery_codes
        issued = await self.issue("convite@demo.example", Role.SELLER, ["Norte"])
        await self.enter(GABI, B)
        self.restore(self.back_up())
        self.release()
        self.move(self.target)
        self.assertEqual(self.status(issued), "cancelled")
        counts = "SELECT (SELECT count(*) FROM sessions), (SELECT count(*) FROM recovery_codes)"
        self.assertEqual(self.query(counts), [(0, 0)])
        jobs = "SELECT DISTINCT status::text FROM fila.procrastinate_jobs WHERE task_name = 'acesso.email'"
        self.assertEqual(self.query(jobs), [("cancelled",)])
        (group,) = self.query("SELECT DISTINCT correlation_id FROM audit_events WHERE action = 'company.restored'")
        trail = self.query("SELECT DISTINCT action FROM audit_events WHERE correlation_id = %s ORDER BY 1", *group)
        self.assertEqual([action for (action,) in trail], ["company.restored", "invitation.cancelled"])
        self.assertIn(("password.suspended", "succeeded"), self.trail(ANA))

        with self.assertRaises(SignInRefused):
            await self.sign_in(ANA, PASSWORD)
        link = await self.link(ANA)
        with self.assertRaises(recovery.FactorRequired):
            await self.reset(link)
        with self.assertRaises(factors.FactorRefused):
            await self.reset(link, saved[0])
        self.lose_the_wait()
        await self.reset(link, self.code(ANA))
        self.counter += 1
        self.assertIs(await self.sign_in(ANA, NEW_PASSWORD), Step.SECOND_FACTOR)

    async def test_connections_do_not_come_back(self):
        """O acesso pode ter sido desligado depois do backup. Nem a chave certa o traz de volta."""
        keys = BlingSettings(_env_file=None, token_keys=f"1:{Fernet.generate_key().decode()}").keys()
        who, attempt = identity(ANA), uuid.uuid4()
        session = (await sessions.read_session(self.database, SETTINGS, await self.enter(ANA))).identity().mark
        store = DatabaseConnections(lambda: self.database, SETTINGS, keys)
        await store.begin(who, session, attempt)
        address = "https://bling.com.br/x"
        fresh = Authorization("acesso", "renovacao", "{}", address, address, frozenset({"bling:read"}), None)
        await store.save(who, attempt, fresh)
        path = self.back_up()
        await store.withdraw(who)
        self.restore(path)
        self.assertEqual(self.query_in_target("SELECT count(*) FROM bling_credentials"), 0)
        self.release()
        self.move(self.target)
        self.assertIsNone(await store.load(who))
        found = "SELECT status, generation, ended_at IS NOT NULL FROM bling_connections"
        self.assertEqual(self.query(found), [("reconnect", 2, True)])

    async def test_the_signal_of_the_former_worker_does_not_come_back(self):
        self.query("INSERT INTO fila.procrastinate_workers DEFAULT VALUES")
        self.restore(self.back_up())
        self.assertEqual(self.query_in_target("SELECT count(*) FROM fila.procrastinate_workers"), 1)
        self.release()
        self.move(self.target)
        self.assertEqual(self.value("SELECT count(*) FROM fila.procrastinate_workers"), 0)

    async def test_links_ask_again_and_computers_are_forgotten(self):
        """Um vínculo desligado ou um computador retirado depois do backup não volta a valer sozinho."""
        self.query(
            "INSERT INTO bling_connections (company_id, connector, status, generation, scopes, token_endpoint, "
            "resource, connected_by, connected_at) VALUES (%s, 'bling_mcp', 'active', 1, '{bling:read}', 'x', 'x', "
            "%s, now())",
            A,
            ANA,
        )
        owner = identity(ANA)
        await links.link_place(self.database, owner, links.PlaceKind.STORE, 1, "101", unit(AURORA, "Norte"))
        await links.link_person(self.database, owner, 1, links.PersonKind.SELLER, "7", ANA)
        await computers.request_computer(self.database, SETTINGS, await self.enter(ANA), "Caixa 1")
        path = self.back_up()
        self.restore(path)
        self.assertEqual(self.query_in_target("SELECT count(*) FROM computers"), 0)
        self.release()
        self.move(self.target)
        self.query("UPDATE bling_connections SET status = 'active', ended_at = NULL, generation = generation + 1")
        found = await links.list_links(self.database, owner)
        self.assertEqual([link.holds for link in (*found.stores, *found.people)], [False, False])

    async def test_without_the_origin_the_operator_answers_for_each_access(self):
        self.restore(self.back_up())
        with patch.object(quarantine, "_read_reference", return_value=None):
            found = self.review()
            with self.assertRaisesRegex(OpsError, "--without-reference"):
                quarantine.release(self.admin, self.target, self.keys, found.code, {1})
        self.assertTrue(all("e-mail comprovado em" in note for _, note, _ in self.review(trust=False).lines))
        kept, dropped, *_ = self.release(ANA, DAVI, trust=False)
        self.assertEqual(kept, 2)
        self.assertGreater(dropped, 2)
        active = self.query_in_target("SELECT count(*) FROM company_memberships WHERE deactivated_at IS NULL")
        self.assertEqual(active, 2)

    async def test_origin_that_cannot_be_trusted_is_not_a_reference(self):
        self.restore(self.back_up())
        for damage in ("ALTER TABLE totp_factors RENAME TO perdida", "TRUNCATE companies CASCADE"):
            self.query("ALTER TABLE IF EXISTS perdida RENAME TO totp_factors")
            self.query("ALTER TABLE audit_events DISABLE TRIGGER append_only")
            self.query(damage)
            with self.subTest(damage=damage):
                self.assertIsNone(self.review().reference)

    async def test_failure_undoes_everything_and_keeps_it_closed(self):
        self.restore(self.back_up())
        for step in ("_close_old_proofs", "provision_database", "write_mark"):
            with self.subTest(step=step), patch.object(quarantine, step, side_effect=OpsError("falha")):
                with self.assertRaisesRegex(OpsError, "falha"):
                    self.release()
                self.assertTrue(self.closed(ApiDatabase))
        # Nada mudou: ainda é uma cópia intacta, que pode ser apagada.
        backup.discard(self.admin, self.target)

    async def test_released_database_is_never_taken_for_a_copy(self):
        self.restore(self.back_up())
        self.release()
        self.assertFalse(self.closed(ApiDatabase))
        with self.assertRaisesRegex(OpsError, "Não há prova"):
            backup.discard(self.admin, self.target)
        with self.assertRaisesRegex(OpsError, "não está em quarentena"):
            self.review()

    async def test_review_must_be_the_one_that_was_read(self):
        self.restore(self.back_up())
        found = self.review()
        self.query("UPDATE company_memberships SET deactivated_at = now() WHERE user_id = %s", GABI)
        with self.assertRaisesRegex(OpsError, "mudou"):
            quarantine.release(self.admin, self.target, self.keys, found.code, {1})
        with self.assertRaisesRegex(OpsError, "não podem ser confirmados: 99"):
            quarantine.release(self.admin, self.target, self.keys, self.review().code, {99})


class WithoutOriginTests(QuarantineTestCase):
    """O backup é a única informação, e pode ser anterior a tudo o que mudou nas provas de cada pessoa."""

    def number(self, found: quarantine.Review, person: uuid.UUID, company: uuid.UUID) -> int:
        return next(n for n, (i, *_) in enumerate(found.lines, 1) if (i.company, i.person) == (company, person))

    async def ask_for(self, address: str) -> int:
        await recovery.request_reset(self.database, address)
        return self.value("SELECT count(*) FROM outgoing_emails WHERE kind = 'reset'")

    async def test_old_address_does_not_recover_the_account(self):
        """Fábio trocou de e-mail depois do backup. O vínculo dele é confirmado; o endereço antigo, não."""
        self.restore(self.back_up())
        found = self.review(trust=False)
        ana, davi, fabio = (self.number(found, *who) for who in ((ANA, A), (DAVI, B), (FABIO, B)))
        keep = {ana, davi, fabio}
        with self.assertRaisesRegex(OpsError, f"Falta confirmar o e-mail destes acessos: {fabio}\\."):
            quarantine.release(self.admin, self.target, self.keys, found.code, keep, trust=False, emails={ana, davi})
        self.assertTrue(self.closed(ApiDatabase))
        self.release(ANA, DAVI, trust=False)
        self.move(self.target)
        self.assertEqual(await self.ask_for("fabio@demo.example"), 0)
        with self.assertRaises(SignInRefused):
            await self.sign_in(FABIO, PASSWORD)
        self.assertEqual(self.value("SELECT count(*) FROM user_credentials WHERE user_id = %s", FABIO), 0)
        # Quem foi confirmado se recupera pelo caminho de sempre.
        await self.reset(await self.link(ANA))
        self.assertIs(await self.sign_in(ANA, NEW_PASSWORD), Step.READY)

    async def test_whoever_was_left_out_comes_back_only_by_invitation(self):
        """Pelo endereço de hoje, como pessoa nova. O antigo não volta a valer."""
        self.restore(self.back_up())
        self.release(ANA, DAVI, trust=False)
        self.move(self.target)
        issued = await self.issue("fabio.hoje@demo.example")
        self.assertEqual((await self.accept(issued, NEW_PASSWORD, "Fábio Exemplo")).value, "accepted")
        self.assertEqual(await self.ask_for("fabio@demo.example"), 0)
        self.assertEqual(await self.ask_for("fabio.hoje@demo.example"), 1)

    async def test_old_phone_needs_its_own_confirmation(self):
        await self.protected(ANA)
        old_phone = self.query("SELECT id, secret FROM totp_factors WHERE user_id = %s", ANA)
        self.restore(self.back_up())
        found = self.review(trust=False)
        self.assertRegex(self.notes(found)[A, ANA][0], r"segundo fator de \d\d/\d\d/\d{4}$")
        self.assertRegex(self.notes(found)[B, DAVI][0], "sem segundo fator no backup$")
        ana, davi = self.number(found, ANA, A), self.number(found, DAVI, B)
        attempt = {"trust": False, "emails": {ana, davi}}
        with self.assertRaisesRegex(OpsError, f"Falta confirmar o segundo fator destes acessos: {ana}\\."):
            quarantine.release(self.admin, self.target, self.keys, found.code, {ana, davi}, **attempt)
        # Sem a única proprietária, a empresa não abre. Nenhuma opção desativa o aparelho no lugar dela.
        with self.assertRaisesRegex(OpsError, "sem proprietário"):
            quarantine.release(self.admin, self.target, self.keys, found.code, {davi}, trust=False, emails={davi})
        self.assertTrue(self.closed(ApiDatabase))
        with self.assertRaisesRegex(OpsError, "não têm segundo fator"):
            quarantine.release(
                self.admin, self.target, self.keys, found.code, {ana, davi}, **attempt, factors={ana, davi}
            )
        quarantine.release(self.admin, self.target, self.keys, found.code, {ana, davi}, **attempt, factors={ana})
        self.move(self.target)
        self.assertEqual(self.query("SELECT id, secret FROM totp_factors WHERE user_id = %s", ANA), old_phone)
        with self.assertRaises(recovery.FactorRequired):  # confirmado, e ainda pedido
            await self.reset(await self.link(ANA))

    async def test_factor_of_whoever_was_left_out_is_not_removed(self):
        await self.protected(HUGO)
        self.restore(self.back_up())
        self.release(ANA, DAVI, trust=False)
        self.assertEqual(self.query_in_target("SELECT count(*) FROM totp_factors"), 1)

    async def test_suspended_factor_is_not_released(self):
        await self.protected(ANA)
        self.query("UPDATE totp_factors SET suspended_at = now()")
        self.restore(self.back_up())
        self.assertRegex(self.notes(self.review(trust=False))[A, ANA][0], "está suspenso")
        with self.assertRaisesRegex(OpsError, "sem proprietário"):
            self.release(trust=False)

    async def test_confirmations_belong_to_what_was_reviewed(self):
        self.restore(self.back_up())
        found = self.review(trust=False)
        ana, davi, fabio = (self.number(found, *who) for who in ((ANA, A), (DAVI, B), (FABIO, B)))
        with self.assertRaisesRegex(OpsError, f"de um acesso que fica: {fabio}\\."):
            quarantine.release(
                self.admin, self.target, self.keys, found.code, {ana, davi}, trust=False, emails={ana, davi, fabio}
            )
        compared = self.review()
        with self.assertRaisesRegex(OpsError, "não há o que confirmar"):
            quarantine.release(self.admin, self.target, self.keys, compared.code, {ana}, emails={ana})
        # Um cadastro que mude entre a revisão e a liberação derruba o código, mesmo sem mudar nenhum acesso.
        with psycopg.connect(**self.admin.settings.connection("mudanca", self.target)) as connection:
            connection.execute("UPDATE users SET email_verified_at = '2020-01-01' WHERE id = %s", [ANA])
        with self.assertRaisesRegex(OpsError, "mudou"):
            quarantine.release(self.admin, self.target, self.keys, found.code, {ana, davi}, trust=False)

    async def test_failure_undoes_the_closed_addresses_too(self):
        self.restore(self.back_up())
        verified = "SELECT count(*) FROM users WHERE email_verified_at IS NOT NULL"
        before = self.query_in_target(verified)
        with (
            patch.object(quarantine, "provision_database", side_effect=OpsError("falha")),
            self.assertRaisesRegex(OpsError, "falha"),
        ):
            self.release(ANA, DAVI, trust=False)
        self.assertEqual(self.query_in_target(verified), before)
        self.assertTrue(self.closed(ApiDatabase))

    async def test_company_waiting_for_its_owner_does_not_stop_the_release(self):
        self.query("INSERT INTO companies (name) VALUES ('Ainda sem ativação')")
        self.restore(self.back_up())
        for trust in (True, False):
            with (
                self.subTest(trust=trust),
                patch.object(quarantine, "write_mark", side_effect=OpsError("até aqui")),
                self.assertRaisesRegex(OpsError, "até aqui"),
            ):
                self.release(trust=trust)

    async def test_link_suspended_before_the_backup(self):
        """Todas as senhas são suspensas, então o link reabre. As recusas de antes continuam contando."""
        await self.protected(ANA)
        self.query("UPDATE recovery_codes SET used_at = now()")
        self.query("UPDATE totp_factors SET consecutive_refusals = 90, reset_suspended_at = now()")
        self.restore(self.back_up())
        self.release(trust=False)
        self.move(self.target)
        self.refusals("totp_factors", ANA, 99)
        link = await self.link(ANA)
        with self.assertLogs("app.access", "WARNING"), self.assertRaises(factors.FactorRefused):
            await self.reset(link, self.wrong(ANA))
        self.lose_the_wait()
        with self.assertRaisesRegex(factors.FactorRefused, "suspenso"):
            await self.reset(link, self.code(ANA))


class OnlyOwnerTests(QuarantineTestCase):
    """O que acontece quando só há um proprietário, e com quais provas."""

    async def test_company_is_never_released_without_an_owner(self):
        self.restore(self.back_up())
        with self.assertRaisesRegex(OpsError, "sem proprietário"):
            self.release(DAVI)
        self.assertTrue(self.closed(ApiDatabase))

    async def test_missing_key_stops_the_release_before_locking_the_owner_out(self):
        await self.protected(ANA)
        self.restore(self.back_up())
        other = FactorKeys({1: Fernet(Fernet.generate_key())})
        note, allowed = self.notes(self.review(other))[A, ANA]
        self.assertFalse(allowed)
        self.assertRegex(note, "a chave configurada não abre")
        with self.assertRaisesRegex(OpsError, "sem proprietário"):
            self.release(keys=other)
        self.release()  # com a chave certa, segue

    async def test_suspended_factor_leaves_no_proof(self):
        await self.protected(ANA)
        self.query("UPDATE totp_factors SET suspended_at = now()")
        self.restore(self.back_up())
        self.assertRegex(self.notes(self.review())[A, ANA][0], "está suspenso")
        with self.assertRaisesRegex(OpsError, "sem proprietário"):
            self.release()

    async def test_unproven_address_needs_a_password_set_in_person(self):
        self.query("UPDATE users SET email_verified_at = NULL WHERE id = %s", ANA)
        self.restore(self.back_up())
        self.assertEqual(self.release()[2], ["ana@demo.example"])
        self.move(self.target)
        with self.assertRaises(SignInRefused):
            await self.sign_in(ANA, PASSWORD)
        self.assertIsNone(await self.ask(ANA))
        with psycopg.connect(**self.settings(MigrationDatabase).connection("teste")) as connection:
            connection.execute("SET row_security = off")
            access.set_first_password(connection, "ana@demo.example", NEW_PASSWORD)
        self.assertIs(await self.sign_in(ANA, NEW_PASSWORD), Step.EMAIL)  # e ainda precisa comprovar o endereço


class CommandTests(QuarantineTestCase):
    def run_command(self, *arguments: str) -> str:
        output = io.StringIO()
        with (
            patch.object(quarantine, "require_database_settings", side_effect=self.settings),
            patch.object(quarantine, "load_access_settings", return_value=SETTINGS),
            contextlib.redirect_stdout(output),
        ):
            quarantine.main(["--project", PROJECT, *arguments])
        return output.getvalue()

    async def test_review_shows_what_to_type_and_release_obeys(self):
        self.query("UPDATE users SET email_verified_at = NULL WHERE id = %s", GABI)
        await self.issue("convite@demo.example", Role.SELLER, ["Norte"])
        self.restore(self.back_up())
        shown = self.run_command("review", self.target)
        self.assertIn("Comparado com o banco de origem", shown)
        self.assertIn("Ana Exemplo <ana@demo.example> · Proprietário", shown)
        code = re.search(r"--review (\w+)", shown)[1]
        total = len(re.findall(r"· igual a hoje", shown))
        with self.assertRaisesRegex(SystemExit, "não podem ser confirmados"):
            self.run_command("release", self.target, "--review", code, "--keep", "1-99")
        done = self.run_command("release", self.target, "--review", code, "--keep", f"1-{total}")
        self.assertIn(f"{total} acessos mantidos e 0 desativados", done)
        self.assertIn("gabi@demo.example", done)
        with self.assertRaisesRegex(SystemExit, "não está em quarentena"):
            self.run_command("review", self.target)

    async def test_review_without_comparison_warns(self):
        self.restore(self.back_up())
        shown = self.run_command("review", self.target, "--without-reference")
        self.assertIn("SEM COMPARAÇÃO", shown)
        self.assertRegex(shown, r"--keep NÚMEROS --confirm-email NÚMEROS --confirm-factor NÚMEROS --without-reference")
        self.assertRegex(shown, "sem segundo fator no backup")
        code = re.search(r"--review (\w+)", shown)[1]
        total = len(re.findall(r"· e-mail comprovado em", shown))
        release = ["release", self.target, "--review", code, "--keep", f"1-{total}", "--without-reference"]
        with self.assertRaisesRegex(SystemExit, "Falta confirmar o e-mail"):
            self.run_command(*release)
        done = self.run_command(*release, "--confirm-email", f"1-{total}")
        self.assertIn(f"{total} acessos mantidos e 0 desativados", done)

    async def test_numbers(self):
        self.assertEqual(quarantine.numbers("1, 3,5-7"), {1, 3, 5, 6, 7})
        for wrong in ("a", "1-", "-2", "1-99999999"):
            with self.subTest(wrong=wrong), self.assertRaises(argparse.ArgumentTypeError):
                quarantine.numbers(wrong)


if __name__ == "__main__":
    unittest.main()
