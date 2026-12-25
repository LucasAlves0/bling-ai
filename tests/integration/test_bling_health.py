"""O ritmo dividido entre processos e o que se anota da comunicação, com PostgreSQL real e um Bling simulado."""

import asyncio
import unittest
import uuid
from collections import defaultdict
from datetime import datetime
from unittest.mock import patch

from access_support import BRUNO, CARLA, DAVI, ELISA, HUGO, identity
from bling_support import PROVIDER_TEXT
from session_support import ANA, FABIO, B
from sqlalchemy import text
from test_bling_storage import StorageTestCase, access

from app.access.context import company_transaction
from app.access.permissions import AccessDenied
from app.database.errors import DatabaseFailure
from app.integrations.catalog import Catalog
from app.integrations.codes import Connector, FailureCode
from app.integrations.contracts import Call, Health
from app.integrations.resilience import PATIENCE_SECONDS, PER_SECOND, Lane, Turn, interval

SPACE = 1 / PER_SECOND


class TurnTests(StorageTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.other = self.new_store()  # outro processo da API
        self.rest = self.new_store(connector=Connector.BLING_REST)

    async def connect(self, who=None, account: str | None = None, store=None) -> None:
        await self.save(who, access(account_id=account), store)

    async def take(self, *stores, times=1, who=None, lane=Lane.COMMON) -> list[Turn]:
        who = who or identity(ANA)
        return await asyncio.gather(*(store.turn(who, lane) for store in stores for _ in range(times)))

    def queued(self) -> dict[str, float]:
        """Quanto cada fila já reservou, em segundos a partir de agora."""
        found: dict[str, float] = defaultdict(float)
        for queue, lane, seconds in self.query(
            "SELECT queue, lane, extract(epoch FROM next_at - clock_timestamp())::float FROM bling_turns"
        ):
            found[f"{queue.split(':')[0]} {lane}"] = max(found[f"{queue.split(':')[0]} {lane}"], seconds)
        return found

    async def test_two_processes_and_two_connectors_share_one_pace(self):
        """Sem saber as contas, MCP e REST da mesma empresa podem ser a mesma: contam juntos."""
        await self.connect()
        await self.connect(store=self.rest)
        started = self.value("SELECT clock_timestamp()")
        turns = await self.take(self.store, self.other, self.rest, times=5)
        self.assertTrue(all(turn.granted for turn in turns))
        ends = self.value("SELECT max(next_at) FROM bling_turns")
        # Quinze consultas ocupam quinze espaços inteiros, e nenhuma divide o horário de outra.
        self.assertGreaterEqual((ends - started).total_seconds(), 15 * SPACE - 0.01)
        self.assertGreater(max(turn.seconds for turn in turns), 14 * SPACE - 2)
        self.assertEqual(
            len({round(turn.seconds, 4) for turn in turns if turn.seconds}), sum(t.seconds > 0 for t in turns)
        )

    async def test_companies_with_different_accounts_do_not_wait_for_each_other(self):
        await self.connect()
        await self.connect(identity(DAVI, B))
        await self.take(self.store, times=12)
        (free,) = await self.take(self.other, who=identity(DAVI, B))
        self.assertEqual(free, Turn(True, 0.0))
        (busy,) = await self.take(self.other)
        self.assertGreater(busy.seconds, 1)

    async def test_the_same_proven_account_is_one_queue_in_any_company(self):
        await self.connect(account="conta-1")
        await self.connect(identity(DAVI, B), account="conta-1")
        await self.take(self.store, times=12)
        (other,) = await self.take(self.other, who=identity(DAVI, B))
        self.assertGreater(other.seconds, 1)
        self.assertEqual(set(self.queued()), {"account common"})
        self.assertEqual(self.value("SELECT count(*) FROM bling_turns WHERE position('conta-1' IN queue) > 0"), 0)

    async def test_proven_and_different_accounts_of_one_company_are_two_queues(self):
        await self.connect(account="conta-1")
        await self.connect(account="conta-2", store=self.rest)
        await self.take(self.store, times=12)
        self.assertEqual(await self.take(self.rest), [Turn(True, 0.0)])

    async def test_one_unproven_account_brings_everything_together(self):
        await self.connect(account="conta-1")
        await self.connect(store=self.rest)
        await self.take(self.rest, times=12)
        (mine,) = await self.take(self.store)
        self.assertGreater(mine.seconds, 1)

    async def test_the_queue_has_an_end(self):
        await self.connect()
        many = await self.take(self.store, self.other, times=30)
        self.assertTrue(all(turn.seconds <= PATIENCE_SECONDS for turn in many if turn.granted))
        # Encher com consultas dependeria de a máquina ser mais rápida do que a fila anda. O horário é posto direto.
        full = self.value(
            "UPDATE bling_turns SET next_at = clock_timestamp() + %s * interval '1 second' RETURNING next_at",
            PATIENCE_SECONDS + 60,
        )
        refused = await self.take(self.store, self.other, times=5)
        self.assertEqual({turn.granted for turn in refused}, {False})
        self.assertTrue(all(turn.seconds > PATIENCE_SECONDS for turn in refused))
        self.assertEqual(self.value("SELECT next_at FROM bling_turns"), full)  # uma recusa não ocupa um lugar

    async def test_urgent_calls_can_have_a_part_of_the_pace(self):
        """Desligado hoje. Com a reserva, nem as consultas atrasam os avisos, nem os avisos param as consultas."""
        await self.connect()
        with patch("app.integrations.storage.interval", lambda lane: interval(lane, 1)):
            started = self.value("SELECT clock_timestamp()")
            await self.take(self.store, times=10)
            (first, *_) = sorted(await self.take(self.other, times=3, lane=Lane.URGENT), key=lambda turn: turn.seconds)
            self.assertEqual(first.seconds, 0)
            # Pelo relógio do banco, a partir do começo: a fila nunca anda antes, e só atrasa o que o teste demorou.
            ends = dict(self.query("SELECT lane, max(next_at) FROM bling_turns GROUP BY lane"))
            late = (self.value("SELECT clock_timestamp()") - started).total_seconds()
            for lane, expected in ((Lane.COMMON, 10 / (PER_SECOND - 1)), (Lane.URGENT, 3)):
                reserved = (ends[lane] - started).total_seconds()
                self.assertGreaterEqual(reserved, expected - 0.01)
                self.assertLessEqual(reserved, expected + late)

    async def test_a_pause_holds_every_process_and_lane_for_a_while(self):
        await self.connect()
        with patch("app.integrations.storage.interval", lambda lane: interval(lane, 1)):
            await self.take(self.store)  # a via urgente ainda não foi usada, e também precisa parar
            await self.store.hold(identity(ANA), 1, 5)
            for lane in Lane:
                (turn,) = await self.take(self.other, lane=lane)
                self.assertTrue(turn.granted and 3 < turn.seconds <= 5, turn)
            await self.store.hold(identity(ANA), 1, 999_999)
            self.assertAlmostEqual(max(self.queued().values()), 86_400, delta=5)  # um dia é o máximo

    async def test_pauses_and_turns_at_the_same_time_do_not_block_each_other(self):
        """Com a conta provada em um conector e não no outro, cada operação trava duas filas."""
        await self.connect(account="conta-1")
        await self.connect(store=self.rest)
        with patch("app.integrations.storage.interval", lambda lane: interval(lane, 1)):
            stores = (self.store, self.other) * 6
            await asyncio.gather(
                *(store.hold(identity(ANA), 1, 1) for store in stores),
                *(store.turn(identity(ANA), lane) for store in stores for lane in Lane),
            )
        self.assertEqual(set(self.queued()), {f"{queue} {lane}" for queue in ("account", "company") for lane in Lane})

    async def test_only_who_belongs_takes_a_turn(self):
        await self.connect()
        for who in (identity(CARLA), identity(DAVI), identity(uuid.uuid4())):
            with self.subTest(who=who), self.assertRaises((AccessDenied, DatabaseFailure)):
                await self.store.turn(who, Lane.COMMON)
        self.assertEqual(self.value("SELECT count(*) FROM bling_turns"), 0)


class HealthTests(StorageTestCase):
    CATALOG = Catalog(("getSalesOrder", "listSalesOrders"), frozenset({"getSalesOrder"}), b"a" * 32)

    async def note(self, failure=None, generation=1, who=None, catalog=None, limited=False) -> None:
        await self.store.note(who or identity(ANA), Call(generation, failure, 0.25, 2, limited, catalog))

    async def test_a_failure_does_not_erase_the_last_answer(self):
        await self.save()
        self.assertEqual(await self.store.health(identity(ANA)), Health())
        await self.note(catalog=self.CATALOG)
        good = await self.store.health(identity(HUGO))
        self.assertEqual((good.failure, good.seconds, good.attempts), (None, 0.25, 2))
        self.assertEqual((good.tools, good.broken), (self.CATALOG.tools, self.CATALOG.broken))
        await self.note(FailureCode.LIMITED, limited=True)
        bad = await self.store.health(identity(ANA))
        self.assertEqual((bad.answered_at, bad.failure), (good.answered_at, FailureCode.LIMITED))
        self.assertGreater(bad.failed_at, bad.answered_at)
        self.assertEqual((bad.broken, bad.checked_at), (good.broken, good.checked_at))  # não releu, não esqueceu
        self.assertIsInstance(bad.limited_at, datetime)

    async def test_who_consults_writes_and_only_who_administers_reads(self):
        await self.save()
        await self.note(who=identity(FABIO))
        for person, sees in ((ANA, True), (HUGO, True), (BRUNO, False), (FABIO, False)):
            found = await self.store.health(identity(person))
            self.assertEqual(found.answered_at is not None, sees)
        self.assertEqual(await self.store.health(identity(DAVI, B)), Health())
        async with company_transaction(self.database, identity(ELISA, B)) as operation:
            self.assertEqual((await operation.session.execute(text("SELECT * FROM bling_health"))).all(), [])

    async def test_another_connection_starts_from_nothing_and_remembers_the_contract(self):
        await self.save()
        await self.note(FailureCode.TIMEOUT, catalog=self.CATALOG)
        await self.save()
        self.assertEqual(await self.store.health(identity(ANA)), Health())
        await self.note(generation=1)  # a resposta de antes chegou depois
        self.assertEqual(await self.store.health(identity(ANA)), Health())
        await self.note(generation=2, catalog=self.CATALOG)
        self.assertIsNone((await self.store.health(identity(ANA))).changed_at)
        await self.note(generation=2, catalog=Catalog((), frozenset(), b"b" * 32))
        now = await self.store.health(identity(ANA))
        self.assertIsNotNone(now.changed_at)
        self.assertEqual((now.tools, now.broken), ((), frozenset()))
        await self.note(generation=1, catalog=self.CATALOG)
        self.assertEqual((await self.store.health(identity(ANA))).tools, ())

    async def test_failures_are_a_closed_list(self):
        await self.save()
        for code in FailureCode:
            await self.note(code)
        with self.assertRaises(DatabaseFailure):
            await self.note(PROVIDER_TEXT[:20])


if __name__ == "__main__":
    unittest.main()
