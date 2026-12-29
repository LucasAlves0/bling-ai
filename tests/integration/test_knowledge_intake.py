"""Da pasta das publicações ao banco: a troca inteira, as recusas, a validade, a revogação e a chave retirada."""

import asyncio
import unittest
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import psycopg
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from knowledge_support import KnowledgeTestCase
from session_support import ANA
from sqlalchemy import text

from app.database.errors import DatabaseFailure
from app.knowledge import intake
from app.knowledge.contract import Channel
from app.knowledge.intake import Result, knowledge_chores

TABLES = ("knowledge_entries", "knowledge_codes", "knowledge_candidates")


class IntakeTests(KnowledgeTestCase):
    def counts(self) -> list[int]:
        return [self.value(f"SELECT count(*) FROM {table}") for table in TABLES]  # noqa: S608

    def standing(self) -> list[tuple]:
        return self.query("SELECT channel, end_reason FROM knowledge_publications ORDER BY received_at")

    async def test_a_new_publication_replaces_the_whole_index(self):
        self.assertEqual(await self.refresh(), Result.NOTHING)
        first = await self.published()
        before = self.counts()
        self.assertGreater(min(before[:2]), 0)
        self.assertEqual(await self.refresh(), Result.SAME)
        await self.published("second", minutes_ago=5)
        after = self.counts()
        self.assertLess(after[0], before[0])  # a peça revogada e a compatibilidade dela saíram do índice
        self.assertEqual(self.value("SELECT count(*) FROM knowledge_codes WHERE code IN ('W7700', 'SKU0091')"), 1)
        self.assertEqual(self.standing(), [("verified", "replaced"), ("verified", None)])
        left = "SELECT count(*) FROM knowledge_entries e JOIN knowledge_publications p ON p.id = e.publication_id "
        self.assertEqual(self.value(f"{left} WHERE p.snapshot_id = %s", first), 0)

    async def test_an_older_or_repeated_publication_does_not_come_back(self):
        self.publisher.publish(minutes_ago=30)
        await self.refresh()
        old = (self.publisher.folder(Channel.VERIFIED) / "CURRENT").read_text("ascii")
        await self.published("second", minutes_ago=5)
        (self.publisher.folder(Channel.VERIFIED) / "CURRENT").write_text(old, "ascii")
        with self.assertLogs("app.jobs", "WARNING"):
            self.assertEqual(await self.refresh(), Result.REFUSED)
        self.assertEqual(self.standing(), [("verified", "replaced"), ("verified", None)])
        # Nem depois de a nova sair de uso.
        self.query("UPDATE knowledge_publications SET ended_at = now(), end_reason = 'expired' WHERE ended_at IS NULL")
        with self.assertLogs("app.jobs", "WARNING"):
            self.assertEqual(await self.refresh(), Result.REFUSED)

    async def test_a_refused_publication_keeps_the_one_in_force(self):
        await self.published()
        self.publisher.publish("second", minutes_ago=5, key=Ed25519PrivateKey.generate())
        known_bad = {}
        with self.assertLogs("app.jobs", "WARNING") as log:
            self.assertEqual(await self.refresh(known_bad=known_bad), Result.REFUSED)
            self.assertEqual(await self.refresh(known_bad=known_bad), Result.REFUSED)
        self.assertEqual(len(log.output), 1)  # a mesma não é lida nem contada de novo a cada volta
        self.assertEqual(self.standing(), [("verified", None)])

    async def test_an_expired_one_and_a_retired_key_leave_the_index(self):
        for reason, later, changes in (
            ("expired", timedelta(days=21), {}),
            ("untrusted_key", timedelta(), {"keys": self.publisher.__class__(self.publisher.root).public}),
            ("withdrawn", timedelta(), {"enabled": False}),
        ):
            with self.subTest(reason):
                self.query("DELETE FROM knowledge_publications")
                self.knowledge = self.knowledge_of()
                await self.published()
                self.knowledge = self.knowledge_of(**changes)
                with self.assertLogs("app.jobs", "WARNING"):
                    await self.refresh(now=datetime.now(UTC) + later)
                self.assertEqual((self.standing(), self.counts()[0]), ([("verified", reason)], 0))

    async def test_two_workers_at_once_receive_it_once(self):
        self.publisher.publish()
        found = await asyncio.gather(*(self.refresh() for _ in range(3)))
        self.assertEqual(sorted(found).count(Result.RECEIVED), 1)
        self.assertEqual(self.standing(), [("verified", None)])

    async def test_a_failure_in_the_middle_leaves_nothing_half_done(self):
        await self.published()
        before = self.counts()
        self.publisher.publish("second", minutes_ago=5)
        written = intake._write

        async def broken(session, table, *rest):
            if table.__tablename__ == "knowledge_codes":
                raise RuntimeError("queda fictícia")
            await written(session, table, *rest)

        changed = patch.object(intake, "_write", broken)
        changed.start()
        self.addCleanup(changed.stop)
        with self.assertRaises(RuntimeError):
            await self.refresh()
        self.assertEqual((self.counts(), self.standing()), (before, [("verified", None)]))

    async def test_the_two_channels_do_not_mix(self):
        await self.published("exploratory")
        self.assertEqual(self.counts()[:2], [0, 0])
        self.assertEqual(self.counts()[2], 4)
        await self.published()
        self.assertEqual({channel for channel, _ in self.standing()}, {"verified", "exploratory"})

    async def test_synthetic_is_refused_unless_allowed(self):
        self.knowledge = self.knowledge_of(synthetic=False)
        self.publisher.publish()
        with self.assertLogs("app.jobs", "WARNING"):
            self.assertEqual(await self.refresh(), Result.REFUSED)

    async def test_the_chore_does_both_channels(self):
        self.publisher.publish()
        self.publisher.publish("exploratory")
        (chore,) = knowledge_chores(self.knowledge)
        await chore.do(self.worker)
        self.assertEqual(len(self.standing()), 2)

    async def test_the_worker_cannot_rewrite_what_is_published(self):
        await self.published()
        for change in (
            "UPDATE knowledge_entries SET title = 'x'",
            "DELETE FROM knowledge_codes",
            "UPDATE knowledge_publications SET expires_at = now() + interval '1 year'",
        ):
            with self.subTest(change), self.assertRaises((DatabaseFailure, psycopg.Error)):
                async with self.worker.transaction() as session:
                    await session.execute(text(change))

    async def test_the_status_says_what_is_in_force(self):
        tab = await self.page(ANA)
        self.assertIsNone((await self.got(tab, ""))["publicacao"])
        await self.published()
        shown = await self.got(tab, "")
        self.assertEqual((shown["ligada"], shown["publicacao"]["simulada"]), (True, True))
        self.assertGreater(shown["publicacao"]["contagens"]["parts"], 0)


if __name__ == "__main__":
    unittest.main()
