"""O que alguém apagou não volta com um backup antigo, e o diário que garante isso não conta nada de ninguém."""

import contextlib
import io
import re
import unittest
import uuid
from unittest.mock import patch

import psycopg
import test_quarantine
from access_support import ANA, DAVI, A, B, identity
from cryptography.fernet import Fernet
from sqlalchemy import text
from support import PROJECT

from app.access.context import company_transaction
from app.assistant import conversations, memory
from app.assistant.retention import expire
from app.config import AdminDatabase, WorkerDatabase
from app.database.errors import DatabaseFailure
from ops import erasures, quarantine
from ops.server import OpsError

KEYS = {1: Fernet(Fernet.generate_key())}
SECRET = "Segredoirrepetivel"


class ErasureTestCase(test_quarantine.QuarantineTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        for who in (identity(ANA), identity(DAVI, B)):
            await memory.switch(self.database, who, True)

    async def talk(self, who=None) -> uuid.UUID:
        who = who or identity(ANA)
        conversation = await conversations.create(self.database, who, uuid.uuid4())
        await conversations.ask(self.database, who, conversation, uuid.uuid4(), SECRET)
        return conversation

    def in_target(self, statement: str) -> set:
        with psycopg.connect(**self.admin.settings.connection("conferencia", self.target)) as connection:
            return {row[0] for row in connection.execute(statement)}

    def lose_the_origin(self) -> dict:
        """O banco de origem se perdeu: sobra o backup e, se houver, a cópia do diário."""
        return {"trust": False}

    def export(self) -> erasures.Journal:
        path, _ = erasures.export(self.server(AdminDatabase), self.folder, KEYS)
        return erasures.open_file(path, KEYS)


class ComesBackTests(ErasureTestCase):
    async def test_what_was_erased_after_the_backup_stays_erased(self):
        kept, erased = await self.talk(), await self.talk()
        others = await self.talk(identity(DAVI, B))
        stays = await memory.add(self.database, identity(ANA), "Prefiro tabelas")
        goes = await memory.add(self.database, identity(ANA), "Prefiro listas")
        fixed = await memory.add(self.database, identity(ANA), "Trabalho no turno da noite")
        path = self.back_up()
        await conversations.erase(self.database, identity(ANA), erased)
        await memory.forget(self.database, identity(ANA), goes.id)
        await memory.edit(self.database, identity(ANA), fixed.id, "Trabalho de manhã")
        self.restore(path)
        self.release()
        self.assertEqual(self.in_target("SELECT id FROM conversations"), {kept, others})
        self.assertEqual(self.in_target("SELECT conversation_id FROM chat_questions"), {kept, others})
        # O texto corrigido não está no backup, e o antigo é o que a pessoa retirou: não fica nenhum dos dois.
        self.assertEqual(self.in_target("SELECT id FROM chat_memories"), {stays.id})

    async def test_what_the_deadline_erased_stays_erased(self):
        old = await self.talk()
        self.query("UPDATE conversations SET last_at = now() - interval '40 days'")
        path = self.back_up()
        self.assertEqual(await expire(self.worker, 30), 1)
        self.restore(path)
        self.release()
        self.assertNotIn(old, self.in_target("SELECT id FROM conversations"))

    async def test_memory_comes_back_switched_off(self):
        path = self.back_up()
        await memory.switch(self.database, identity(ANA), False)
        self.restore(path)
        self.release()
        self.assertEqual(self.in_target("SELECT enabled FROM chat_memory"), {False})

    async def test_correction_made_before_the_backup_is_kept(self):
        item = await memory.add(self.database, identity(ANA), "Trabalho à noite")
        await memory.edit(self.database, identity(ANA), item.id, "Trabalho de manhã")
        self.restore(self.back_up())
        self.release()
        self.assertEqual(self.in_target("SELECT body FROM chat_memories"), {"Trabalho de manhã"})

    async def test_nobody_reads_it_before_it_is_erased_again(self):
        """Se a reaplicação falha, o banco continua fechado, com tudo como estava."""
        erased = await self.talk()
        path = self.back_up()
        await conversations.erase(self.database, identity(ANA), erased)
        self.restore(path)
        with (
            patch.object(erasures, "erase_again", side_effect=OpsError("Ainda há dados")),
            self.assertRaisesRegex(OpsError, "Ainda há dados"),
        ):
            self.release()
        for kind in (test_quarantine.ApiDatabase, WorkerDatabase, test_quarantine.BackupDatabase):
            self.assertTrue(self.closed(kind))
        self.release()
        self.assertEqual(self.in_target("SELECT id FROM conversations"), set())


class WithoutTheOriginTests(ErasureTestCase):
    async def test_copy_of_the_journal_is_enough(self):
        kept, erased = await self.talk(), await self.talk()
        path = self.back_up()
        await conversations.erase(self.database, identity(ANA), erased)
        file = self.export()
        self.restore(path)
        self.release(**self.lose_the_origin(), erased=file)
        self.assertEqual(self.in_target("SELECT id FROM conversations"), {kept})
        # O diário recomeça: a cópia antiga não prova nada sobre o que este banco apagar daqui em diante.
        self.assertNotIn(file.id, self.in_target("SELECT target FROM erasures WHERE kind = 'journal'"))
        self.assertIn(erased, self.in_target("SELECT target FROM erasures"))

    async def test_without_any_record_nothing_private_comes_back_silently(self):
        await self.talk()
        await memory.add(self.database, identity(DAVI, B), "Prefiro listas")
        self.restore(self.back_up())
        with self.assertRaisesRegex(OpsError, "--erasures ARQUIVO ou apague todas com --forget-private"):
            self.release(**self.lose_the_origin())
        self.assertTrue(self.closed(test_quarantine.ApiDatabase))
        self.assertEqual(self.release(**self.lose_the_origin(), forget=True).erased, (1, 1))
        for table in ("conversations", "chat_questions", "chat_answers", "chat_memories"):
            self.assertEqual(self.query_in_target(f"SELECT count(*) FROM {table}"), 0)  # noqa: S608 (lista fixa)

    async def test_copy_that_cannot_answer_is_refused(self):
        await self.talk()
        before = self.export()
        path = self.back_up()
        self.restore(path)
        with self.assertRaisesRegex(OpsError, "mais antigo do que o backup"):
            self.release(**self.lose_the_origin(), erased=before)
        other = erasures.Journal(uuid.uuid4(), self.export().until, {})
        with self.assertRaisesRegex(OpsError, "outro diário"):
            self.release(**self.lose_the_origin(), erased=other)
        self.assertTrue(self.closed(test_quarantine.ApiDatabase))

    async def test_backup_from_before_the_journal(self):
        """A migração cria um diário vazio, que não sabe do que foi apagado antes dela."""
        await self.talk()
        path = self.back_up()
        self.restore(path)
        with psycopg.connect(**self.admin.settings.connection("teste", self.target)) as connection:
            erasures.begin_again(connection)
        with self.assertRaisesRegex(OpsError, "Não há como saber"):
            self.release()  # nem com a origem aberta
        self.release(forget=True)


class JournalTests(ErasureTestCase):
    async def test_it_says_nothing_about_anyone(self):
        erased = await self.talk()
        await memory.add(self.database, identity(ANA), SECRET)
        await conversations.erase(self.database, identity(ANA), erased)
        await memory.forget(self.database, identity(ANA))
        columns = "SELECT column_name FROM information_schema.columns WHERE table_name = 'erasures'"
        self.assertEqual({name for (name,) in self.query(columns)}, {"kind", "target", "erased_at"})
        path, total = erasures.export(self.server(AdminDatabase), self.folder, KEYS)
        self.assertEqual(total, 2)
        sealed, opened = path.read_bytes(), KEYS[1].decrypt(path.read_bytes())
        self.assertNotIn(str(erased).encode(), sealed)
        for private in (SECRET.encode(), str(ANA).encode(), str(A).encode()):
            self.assertNotIn(private, opened)

    async def test_application_cannot_touch_it(self):
        async def attempt(database, statement):
            async with company_transaction(database, identity(ANA)) as operation:
                await operation.session.execute(text(statement))

        for statement in (
            "SELECT * FROM erasures",
            "DELETE FROM erasures",
            "INSERT INTO erasures VALUES ('memory', gen_random_uuid(), now())",
        ):
            for database in (self.database, self.worker):
                with self.subTest(statement), self.assertRaises(DatabaseFailure):
                    await attempt(database, statement)

    async def test_erasure_that_is_undone_leaves_no_record(self):
        conversation = await self.talk()
        with self.assertRaises(ZeroDivisionError):
            async with company_transaction(self.database, identity(ANA)) as operation:
                await operation.session.execute(text("DELETE FROM conversations WHERE id = :id"), {"id": conversation})
                raise ZeroDivisionError
        self.assertEqual(self.query("SELECT count(*) FROM erasures WHERE kind <> 'journal'"), [(0,)])

    async def test_file_altered_or_of_another_key_is_refused(self):
        path, _ = erasures.export(self.server(AdminDatabase), self.folder, KEYS)
        with self.assertRaisesRegex(OpsError, "alterado"):
            erasures.open_file(path, {1: Fernet(Fernet.generate_key())})
        content = bytearray(path.read_bytes())
        content[len(content) // 2] ^= 1
        path.write_bytes(content)
        with self.assertRaisesRegex(OpsError, "alterado"):
            erasures.open_file(path, KEYS)
        with self.assertRaisesRegex(OpsError, "não pôde ser lido"):
            erasures.open_file(self.folder / "outro.cifrado", KEYS)
        with self.assertRaisesRegex(OpsError, "ERASURE_KEYS"):
            erasures.export(self.server(AdminDatabase), self.folder, {})
        self.assertEqual(list(self.folder.glob("*.parcial")), [])

    async def test_copy_waits_for_an_erasure_in_progress(self):
        """Sem a espera, a cópia diria que sabe de tudo até agora, e esta exclusão ficaria de fora."""
        conversation = await self.talk()
        settings = self.admin.settings.connection("teste", self.name)
        with psycopg.connect(**settings) as pending:
            pending.execute("DELETE FROM conversations WHERE id = %s", [conversation])
            with (
                patch.object(erasures, "LOCK_TIMEOUT", "200ms"),
                self.assertRaises(psycopg.errors.LockNotAvailable),
            ):
                erasures.export(self.server(AdminDatabase), self.folder, KEYS)
        self.assertIn(("conversation", conversation), self.export().records)


class CommandTests(ErasureTestCase):
    def run_command(self, module, *arguments: str) -> str:
        output = io.StringIO()
        with (
            patch.object(module, "require_database_settings", side_effect=self.settings),
            patch.object(erasures, "load_keys", return_value=KEYS),
            patch.object(quarantine, "load_access_settings", return_value=test_quarantine.SETTINGS),
            contextlib.redirect_stdout(output),
        ):
            module.main(["--project", PROJECT, *arguments])
        return output.getvalue()

    async def test_from_the_copy_to_the_release(self):
        erased = await self.talk()
        backup = self.back_up()
        await conversations.erase(self.database, identity(ANA), erased)
        exported = self.run_command(erasures, "export", "--folder", str(self.folder))
        self.assertIn("1 exclusões gravadas", exported)
        file = re.search(r"em (.*\.cifrado)", exported)[1]
        self.assertIn("O arquivo abre. 1 exclusões", self.run_command(erasures, "check", file))
        self.restore(backup)
        shown = self.run_command(quarantine, "review", self.target, "--without-reference")
        self.assertIn("Conversas no backup: 1. Lembranças: 0. Não se sabe", shown)
        code = re.search(r"--review (\w+)", shown)[1]
        numbers = f"1-{len(re.findall(r'· e-mail comprovado em', shown))}"
        release = ["release", self.target, "--review", code, "--keep", numbers, "--confirm-email", numbers]
        release.append("--without-reference")
        with self.assertRaisesRegex(SystemExit, "Não há como saber"):
            self.run_command(quarantine, *release)
        with self.assertRaisesRegex(SystemExit, "uma só"):
            self.run_command(quarantine, *release, "--erasures", file, "--forget-private")
        done = self.run_command(quarantine, *release, "--erasures", file)
        self.assertIn("Apagadas de novo: 1 conversas e 0 lembranças", done)
        self.assertIn("O que foi apagado depois disso voltou", done)

    async def test_new_key(self):
        self.assertRegex(self.run_command(erasures, "new-key"), r"^2:\S{44}\n$")


if __name__ == "__main__":
    unittest.main()
