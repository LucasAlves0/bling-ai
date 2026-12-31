"""A análise dos anexos com o banco real: quem pega, quem termina e o que acontece quando algo cai no meio."""

import asyncio
import unittest
import uuid
from unittest.mock import AsyncMock

from access_support import identity
from attachment_samples import ACTIVE, GOOD, SECRET, THREAT, PretendScanner, Scan, jpeg, png
from session_support import ANA, FABIO, A, B
from sqlalchemy import text
from test_attachments import AttachmentTestCase

from app.attachments import processing, sandbox, store
from app.attachments.files import FileKind
from app.attachments.processing import Claimed, Processing, attachment_chore
from app.attachments.sandbox import Broken, Inspected, ReaderUnavailable
from app.config import WorkerDatabase
from app.database.errors import DatabaseFailure
from app.routers.attachments import REASONS

CLEAN = Inspected(content=b"copia limpa", width=30, height=20)


class ProcessingTests(AttachmentTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.worker = self.open(WorkerDatabase)
        self.scanner, self.inspect = PretendScanner(), AsyncMock(return_value=CLEAN)
        self.processing = Processing(self.worker, self.scanner, self.inspect)

    def rows(self) -> list[tuple]:
        return self.query("SELECT state, reason, attempts FROM attachments ORDER BY created_at")

    def expire(self) -> None:
        self.query("UPDATE attachments SET lease_until = now() - interval '1 second' WHERE state = 'processing'")

    async def test_only_the_clean_copy_is_ever_served(self):
        """O caminho inteiro, com o processo isolado de verdade."""
        self.assertIn(SECRET.encode(), jpeg())
        sent = [await self.send(content, f"arquivo.{kind}") for kind, content in GOOD.items()]
        await attachment_chore(self.scanner).do(self.worker)
        kept = await self.kept()
        self.assertEqual([one["estado"] for one in kept], ["pronto"] * 3)
        self.assertEqual([one["paginas"] for one in kept], [None, None, 2])
        for one, now in zip(sent, kept, strict=True):
            answer = await self.ana.get(f"/anexos/{one['id']}/conteudo")
            self.assertNotIn(SECRET.encode(), answer.content)
            self.assertEqual(len(answer.content), now["tamanho"])

    async def test_a_refusal_erases_the_bytes_and_says_why(self):
        for content, reason in (
            (ACTIVE["abre com um script"], "conteudo_ativo"),
            (png() + THREAT, "ameaca"),
            (png()[:90], "invalido"),
        ):
            await self.send(content)
            await Processing(self.worker, self.scanner).turn()
            [one] = await self.kept()
            self.assertEqual((one["estado"], self.rows()[0][1]), ("recusado", reason))
            self.assertTrue(one["motivo"].endswith("."))
            self.assertEqual(self.count(), (1, 0))
            self.refused(await self.ana.get(f"/anexos/{one['id']}/conteudo"), 404, "nao_se_aplica")
            self.assertEqual((await self.ana.post(f"/anexos/{one['id']}/exclusao")).status_code, 200)

    async def test_without_an_answer_from_the_scanner_nothing_is_approved(self):
        await self.send()
        self.scanner.state = Scan.DOWN
        with self.assertLogs("app.attachments.processing", "WARNING") as logs:
            self.assertEqual(await self.processing.turn(), 1)
        self.assertEqual(self.rows(), [("quarantine", None, 0)])
        self.assertEqual(await self.processing.turn(), 0)  # não insiste a cada volta
        self.inspect.assert_not_awaited()
        self.assertNotIn("foto", "".join(logs.output))
        self.scanner.state = Scan.WORKING
        self.query("UPDATE attachments SET retry_at = now() - interval '1 second'")
        await self.processing.turn()
        self.assertEqual(self.rows()[0][0], "ready")

    async def test_a_worker_that_fell_is_replaced_and_its_late_answer_is_refused(self):
        await self.send()
        first = await self.processing._claim()
        self.assertIsNone(await self.processing._claim())  # ainda no prazo dele
        self.expire()
        second = await self.processing._claim()
        self.assertEqual((first.id, first.content), (second.id, second.content))
        self.assertNotEqual(first.lease, second.lease)
        with self.assertLogs("app.attachments.processing", "INFO"):
            await self.processing._finish(first, Inspected(content=b"atrasada"))
        self.assertEqual(self.rows(), [("processing", None, 2)])
        await self.processing._finish(second, CLEAN)
        self.assertEqual(self.query("SELECT content, approved FROM attachment_contents"), [(b"copia limpa", True)])
        with self.assertLogs("app.attachments.processing", "INFO"):  # repetir também não muda nada
            await self.processing._finish(second, Inspected(reason="invalido"))
        self.assertEqual(self.rows(), [("ready", None, 2)])

    async def test_three_falls_refuse_the_file(self):
        await self.send()
        self.inspect.side_effect = Broken
        for _ in range(3):
            with self.assertLogs("app.attachments.processing", "WARNING"):
                await self.processing.turn()
            self.expire()
        self.assertEqual(await self.processing.turn(), 0)
        self.assertEqual((self.rows(), self.count()), ([("rejected", "falha", 3)], (1, 0)))

    async def test_without_the_reader_the_file_waits_and_loses_no_attempt(self):
        await self.send()
        self.inspect.side_effect = ReaderUnavailable
        for _ in range(4):  # uma a mais do que recusaria o arquivo
            with self.assertLogs("app.attachments.processing", "WARNING"):
                await self.processing.turn()
            self.assertEqual(self.rows(), [("quarantine", None, 0)])
            self.query("UPDATE attachments SET retry_at = now() - interval '1 second'")
        self.inspect.side_effect = None
        await self.processing.turn()
        self.assertEqual(self.rows(), [("ready", None, 1)])

    async def test_two_workers_never_take_the_same_file(self):
        for number in range(5):
            await self.send(png() + bytes([number]))
        other = Processing(self.open(WorkerDatabase), self.scanner, self.inspect)
        done = await asyncio.gather(*(one.turn() for one in (self.processing, other, self.processing, other)))
        self.assertEqual((sum(done), self.inspect.await_count), (5, 5))
        self.assertEqual({row[0] for row in self.rows()}, {"ready"})

    async def test_erasing_during_the_analysis_is_final(self):
        found = await self.send()
        started, go = asyncio.Event(), asyncio.Event()

        async def slow(*_):
            started.set()
            await go.wait()
            return CLEAN

        self.inspect.side_effect = slow
        turn = asyncio.create_task(self.processing.turn())
        await started.wait()
        self.assertEqual((await self.kept())[0]["estado"], "em_analise")
        self.assertEqual((await self.ana.post(f"/anexos/{found['id']}/exclusao")).status_code, 200)
        go.set()
        with self.assertLogs("app.attachments.processing", "INFO"):
            await turn
        self.assertEqual(self.count(), (0, 0))

    async def test_who_lost_access_has_nothing_analysed(self):
        place = await self.talk("Oi", who=identity(FABIO))
        tab = await self.signed_in(FABIO, A)
        await self.send(tab=tab, place=place)
        self.query(
            "UPDATE company_memberships SET deactivated_at = now() WHERE user_id = %s AND company_id = %s", FABIO, A
        )
        self.assertEqual(await self.processing.turn(), 0)
        self.query(
            "UPDATE company_memberships SET deactivated_at = NULL WHERE user_id = %s AND company_id = %s", FABIO, A
        )
        claimed = await self.processing._claim()
        self.query(
            "UPDATE company_memberships SET deactivated_at = now() WHERE user_id = %s AND company_id = %s", FABIO, A
        )
        await self.processing._finish(claimed, CLEAN)  # perdeu o acesso no meio: fica pronto, mas ninguém o abre
        for who in (identity(FABIO), identity(FABIO, B), identity(ANA)):
            with self.assertRaises(Exception):  # noqa: B017 (sem vínculo, a própria transação é recusada)
                await store.content(self.database, who, claimed.id)

    async def test_each_side_only_reaches_its_own_functions(self):
        claimed = Claimed(uuid.uuid4(), uuid.uuid4(), FileKind.PNG, b"")
        with self.assertRaises(DatabaseFailure):  # a API não aprova um arquivo
            await Processing(self.database, self.scanner)._finish(claimed, CLEAN)
        with self.assertRaises(DatabaseFailure):
            await Processing(self.database, self.scanner).turn()
        for call in (
            "claim_attachment(0)",
            "claim_attachment(NULL)",
            "finish_attachment(uuidv7(), uuidv7(), NULL, NULL, NULL, NULL, NULL)",
            "finish_attachment(uuidv7(), uuidv7(), 'invalido', 'x', NULL, NULL, NULL)",
        ):
            with self.assertRaises(DatabaseFailure):
                async with self.worker.transaction() as session:
                    await session.execute(text(f"SELECT {call}"))  # noqa: S608

    async def test_every_reason_has_words(self):
        self.assertEqual(set(REASONS), {*sandbox.REASONS, *processing.REFUSED.values()})  # "falha" usa a frase comum


if __name__ == "__main__":
    unittest.main()
