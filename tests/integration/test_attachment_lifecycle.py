"""O fim de um arquivo: sair, perder o acesso, apagar duas vezes, passar do prazo e nunca voltar."""

import asyncio
import logging
import os
import unittest
import uuid
from unittest.mock import patch

from access_support import identity
from attachment_samples import SECRET, PretendReader, PretendScanner, label, manual
from session_support import ANA, FABIO, A
from sqlalchemy import text
from test_attachments import AttachmentTestCase

from app.assistant.conversations import Conflict, ask
from app.attachments.cleaning import cleaning_chore, clear
from app.attachments.processing import Processing
from app.config import ChatConfigurationError, WorkerDatabase, load_chat_settings
from app.database.errors import DatabaseFailure

NAME = "nome-particular.pdf"
MANUAL = manual("Código: 000123")


class LifecycleTests(AttachmentTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.worker = self.open(WorkerDatabase)
        self.processing = Processing(self.worker, PretendScanner(), reader=PretendReader())

    async def ready(self, content: bytes = MANUAL, **more) -> dict:
        one = await self.send(content, NAME, **more)
        await self.processing.turn()
        return one

    async def used(self, one: dict) -> uuid.UUID:
        self.query("UPDATE chat_answers SET state = 'stopped', ended_at = now() WHERE state = 'running'")
        ids = [uuid.UUID(one["id"])]
        return (await ask(self.database, identity(ANA), self.place, uuid.uuid4(), "E esta?", attachments=ids)).question

    def older(self, age: str, *files: dict) -> None:
        for one in files:
            self.query(f"UPDATE attachments SET created_at = now() - interval '{age}' WHERE id = '{one['id']}'")  # noqa: S608

    def left(self) -> tuple:
        return self.query(
            "SELECT (SELECT count(*) FROM attachments), (SELECT count(*) FROM attachment_contents), "
            "(SELECT count(*) FROM attachment_fields)"
        )[0]

    async def test_what_nobody_used_goes_after_a_day_with_everything_read_from_it(self):
        used, forgotten = await self.ready(), await self.ready(label())
        await self.used(used)
        self.older("25 hours", used, forgotten)
        await self.send()  # ainda em análise, e de hoje
        self.assertEqual(await clear(self.worker), (1, 0, 0))
        self.assertEqual(self.left(), (2, 2, 5))
        self.assertEqual(await clear(self.worker), (0, 0, 0))
        self.assertNotIn(forgotten["id"], [one["id"] for one in await self.kept()])

    async def test_an_analysis_that_ends_after_the_cleaning_brings_nothing_back(self):
        one = await self.send()
        claimed = await self.processing._claim()
        self.older("25 hours", one)
        self.assertEqual(await clear(self.worker), (1, 0, 0))
        await self.processing._one(claimed)
        self.assertEqual(self.left(), (0, 0, 0))

    async def test_there_is_no_term_until_the_owner_decides(self):
        one = await self.ready()
        question = await self.used(one)
        self.older("4000 days", one)
        await cleaning_chore(None).do(self.worker)
        self.assertEqual(self.left()[0], 1)
        await cleaning_chore(3650).do(self.worker)
        self.assertEqual(self.left(), (0, 0, 0))
        self.assertIn((question,), self.query("SELECT id FROM chat_questions"))  # a conversa fica
        for values, days in (({}, None), ({"CHAT_FILE_RETENTION_DAYS": "90"}, 90)):
            with patch.dict(os.environ, values):
                self.assertEqual(load_chat_settings(None).file_retention_days, days)
        with patch.dict(os.environ, {"CHAT_FILE_RETENTION_DAYS": "7"}), self.assertRaises(ChatConfigurationError):
            load_chat_settings(None)

    async def test_what_is_half_there_is_swept(self):
        """Só uma falha fora do programa deixaria isto: as duas tabelas mudam juntas."""
        lost, late, fine = [await self.ready() for _ in range(3)]
        self.query(f"DELETE FROM attachment_contents WHERE attachment_id = '{lost['id']}'")  # noqa: S608
        self.query(f"UPDATE attachments SET state = 'rejected', reason = 'falha' WHERE id = '{late['id']}'")  # noqa: S608
        with self.assertLogs("app.jobs", "WARNING") as logged:
            self.assertEqual(await clear(self.worker), (0, 0, 2))
        self.assertIn("pela metade", str(logged.output))
        self.assertEqual([one["id"] for one in await self.kept()], [fine["id"]])

    async def test_asking_and_cleaning_at_once_never_loses_a_file_in_use(self):
        for _ in range(5):
            one = await self.ready()
            self.older("25 hours", one)
            asked, _ = await asyncio.gather(self.used(one), clear(self.worker), return_exceptions=True)
            kept = [found["id"] for found in await self.kept() if found["pergunta"]]
            if isinstance(asked, Conflict):
                self.assertNotIn(one["id"], kept)
            else:
                self.assertIsInstance(asked, uuid.UUID)
                self.assertIn(one["id"], kept)

    async def test_leaving_or_losing_access_closes_the_file_at_once(self):
        one = await self.ready()
        path = f"/anexos/{one['id']}/conteudo"
        opened = await self.ana.get(path)
        self.assertEqual((opened.status_code, opened.headers["cache-control"]), (200, "no-store"))
        await self.ana.post("/sessao/saida")
        self.assertEqual((await self.ana.get(path)).status_code, 401)
        tab = await self.signed_in(FABIO, A)
        place = await self.talk("Minha", who=identity(FABIO))
        mine = await self.ready(tab=tab, place=place)
        self.query(f"UPDATE company_memberships SET deactivated_at = now() WHERE user_id = '{FABIO}'")  # noqa: S608
        for answer in (
            await tab.get(f"/anexos/{mine['id']}/conteudo"),
            await tab.post(f"/anexos/{mine['id']}/exclusao"),
            await tab.get(f"/conversas/{place}/anexos"),
        ):
            self.assertIn(answer.status_code, (401, 403))
            self.assertNotIn(NAME, answer.text)

    async def test_erasing_twice_at_once_is_the_same_as_once(self):
        one = await self.ready()
        answers = await asyncio.gather(*(self.ana.post(f"/anexos/{one['id']}/exclusao") for _ in range(5)))
        self.assertEqual({answer.status_code for answer in answers}, {200})
        self.assertEqual(self.left(), (0, 0, 0))
        self.assertEqual((await self.ana.get(f"/anexos/{one['id']}/conteudo")).status_code, 404)

    async def test_nothing_about_a_file_reaches_the_log_or_the_trail(self):
        with self.assertLogs(level=logging.DEBUG) as logged:
            one = await self.ready()
            await self.ana.get(f"/anexos/{one['id']}/conteudo")
            await self.ana.post(f"/anexos/{one['id']}/exclusao")
            logging.getLogger("app").info("fim")
        said = str(logged.output)
        for private in (NAME, "000123", SECRET):
            self.assertNotIn(private, said)
        self.assertNotIn(NAME, str(self.query("SELECT * FROM audit_events")))

    async def test_only_the_worker_cleans_and_only_within_limits(self):
        with self.assertRaises(DatabaseFailure):
            async with self.raw(ANA, A) as session:
                await session.execute(text("SELECT clear_attachments(NULL, 10)"))
        for days, limit in (("1", "10"), ("NULL", "0"), ("NULL", "NULL"), ("NULL", "5000")):
            with self.assertRaises(DatabaseFailure):
                async with self.worker.transaction() as session:
                    await session.execute(text(f"SELECT clear_attachments({days}, {limit})"))  # noqa: S608


if __name__ == "__main__":
    unittest.main()
