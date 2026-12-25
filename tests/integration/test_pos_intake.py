"""A entrada dos avisos de venda com PostgreSQL e worker reais. O Bling é simulado: só a assinatura o identifica."""

import asyncio
import unittest
import uuid
from unittest.mock import patch

import httpx
from access_support import DAVI, HUGO, identity
from pos_support import ACCOUNT, SECRET, message, signed
from session_support import ANA, SETTINGS, A, B
from sqlalchemy import text
from support import eventually
from test_bling_storage import KEY, NEXT_KEY, settings
from test_links import LinkTestCase

from app.access.permissions import AccessDenied
from app.application import create_app
from app.config import MigrationDatabase, PosSettings, WorkerDatabase
from app.database.errors import DatabaseError, DatabaseUnavailable
from app.integrations.codes import Connector
from app.jobs.queue import create_queue
from app.jobs.worker import Chore, Worker, WorkerOptions
from app.pos.intake import SourceChanged, register_source, remove_source
from app.pos.worker import housekeeping, register_pos_tasks
from ops import bling as ops_bling
from ops.server import connect

EVENTS = "SELECT event_id, state, outcome, attempts FROM bling_events WHERE company_id = %s ORDER BY id"
JOBS = "SELECT count(*) FROM fila.procrastinate_jobs WHERE status::text = ANY(%s)"


class IntakeTestCase(LinkTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.keys = settings(KEY).keys()
        self.app = create_app(SETTINGS, settings(KEY), pos=PosSettings(_env_file=None, events=True))
        self.app.state.database = self.database
        self.http = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url=SETTINGS.public_url)
        self.addAsyncCleanup(self.http.aclose)
        self.mine = await self.source()

    async def source(self, actor=ANA, company=A, account=ACCOUNT, secret=SECRET) -> uuid.UUID:
        return await register_source(
            self.database, self.keys, identity(actor, company), Connector.BLING_MCP, account, secret
        )

    async def send(self, content=None, source=None, secret=SECRET) -> int:
        answer = await self.http.post(f"/eventos/bling/{source or self.mine}", **signed(content or message(), secret))
        return answer.status_code

    def events(self, company=A) -> list[tuple]:
        return self.query(EVENTS, company)

    def jobs(self, *states) -> int:
        return self.value(JOBS, list(states or ("todo",)))

    async def work(self, database=None, **options) -> None:
        queue = create_queue(self.settings(WorkerDatabase), register_pos_tasks(database or self.worker))
        worker = Worker(
            database or self.worker, queue, WorkerOptions(poll_seconds=0.1, reconnect_seconds=0.2), **options
        )
        task = asyncio.create_task(worker.run())
        try:
            await eventually(lambda: self.jobs("todo", "doing") == 0)
        finally:
            worker.stop()
            await asyncio.wait_for(task, 30)


class IntakeTests(IntakeTestCase):
    async def test_answers_only_after_the_event_and_its_task_are_kept(self):
        self.assertEqual(await self.send(message(501, "ev-1")), 204)
        self.assertEqual((self.events(), self.jobs()), ([("ev-1", "pending", None, 0)], 1))
        kept = self.query(
            "SELECT connector, generation, kind, order_ref, store_ref, seller_ref, status_ref, total::text "
            "FROM bling_events WHERE company_id = %s",
            A,
        )
        self.assertEqual(kept, [("bling_mcp", 1, "updated", "501", "101", "7", "6", "150.500000")])
        self.assertNotIn(ACCOUNT, str(self.query("SELECT args::text FROM fila.procrastinate_jobs WHERE %s = 1", 1)))
        with self.assertLogs("app.jobs", "INFO"):
            await self.work()
        self.assertEqual(self.events(), [("ev-1", "done", "accepted", 1)])

    async def test_a_repeated_event_counts_once_and_different_events_never_merge(self):
        same = message(501, "ev-1")
        self.assertEqual(await asyncio.gather(*(self.send(same) for _ in range(8))), [204] * 8)
        self.assertEqual((len(self.events()), self.jobs()), (1, 1))
        # O mesmo pedido, com os mesmos valores, em outro aviso: é outra mudança, talvez de um item.
        self.assertEqual(await self.send(same | {"eventId": "ev-2"}), 204)
        self.assertEqual((len(self.events()), self.jobs()), (2, 2))
        with self.assertLogs("app.jobs", "INFO"):
            await self.work()
        self.assertEqual(await self.send(same), 204)  # depois de processado, continua sendo o mesmo
        self.assertEqual((len(self.events()), self.jobs()), (2, 0))

    async def test_only_the_right_secret_opens_the_own_door(self):
        theirs = await self.source(DAVI, B, "conta-ficticia-2", "outro-segredo")
        for source, secret in ((self.mine, "outro-segredo"), (theirs, SECRET), (uuid.uuid4(), SECRET)):
            with self.subTest(source=source):
                self.assertEqual(await self.send(source=source, secret=secret), 401)
        # Assinado com o segredo certo, mas dizendo ser de outra conta.
        with self.assertLogs("uvicorn.error", "WARNING") as logs:
            self.assertEqual(await self.send(source=theirs, secret="outro-segredo"), 409)  # noqa: S106
        self.assertIn("other_account", logs.output[0])
        self.assertEqual((self.events(), self.events(B), self.jobs()), ([], [], 0))

    async def test_equal_codes_of_two_companies_do_not_meet(self):
        theirs = await self.source(DAVI, B, "conta-ficticia-2", "outro-segredo")
        self.assertEqual(await self.send(message(501, "ev-1")), 204)
        other = message(501, "ev-1") | {"companyId": "conta-ficticia-2"}
        self.assertEqual(await self.send(other, theirs, "outro-segredo"), 204)
        self.assertEqual((len(self.events()), len(self.events(B)), self.jobs()), (1, 1, 2))

    async def test_a_failure_to_keep_is_never_a_confirmation(self):
        for failing in ("app.pos.intake.enqueue",):
            with patch(failing, side_effect=DatabaseUnavailable()):
                self.assertEqual(await self.send(), 503)
            self.assertEqual((self.events(), self.jobs()), ([], 0))  # nem o aviso sem a tarefa
        self.assertEqual(await self.send(), 204)  # o Bling envia de novo
        self.assertEqual((len(self.events()), self.jobs()), (1, 1))

    async def test_the_clock_limits_what_enters(self):
        day = 86_400
        with self.assertLogs("uvicorn.error", "WARNING") as logs:
            self.assertEqual(await self.send(message(event_id="velho", ago=6 * day)), 409)
            self.assertEqual(await self.send(message(event_id="futuro", ago=-2 * day)), 409)
        self.assertEqual([line.rsplit(" ", 1)[1] for line in logs.output], ["too_old", "from_the_future"])
        # O Bling insiste por até 3 dias, e o relógio dele pode estar adiantado.
        for name, ago in (("atrasado", 3 * day), ("adiantado", -300)):
            self.assertEqual(await self.send(message(event_id=name, ago=ago)), 204)
        self.assertEqual(sorted(row[0] for row in self.events()), ["adiantado", "atrasado"])


class ConnectionTests(IntakeTestCase):
    async def test_an_event_does_not_cross_a_reconnection(self):
        """D6-03: o que estava na fila era da conta anterior, e os códigos podem se repetir na nova."""
        self.assertEqual(await self.send(message(501, "antes")), 204)
        self.reconnect()
        with self.assertLogs("uvicorn.error", "WARNING") as logs:
            self.assertEqual(await self.send(message(501, "depois")), 409)
        self.assertIn("confirm_again", logs.output[0])
        self.mine = await self.source()
        self.assertEqual(await self.send(message(501, "nova")), 204)
        with self.assertLogs("app.jobs", "INFO"):
            await self.work()
        self.assertEqual(
            [row[:3] for row in self.events()], [("antes", "ignored", "old_connection"), ("nova", "done", "accepted")]
        )
        self.assertEqual(
            self.query("SELECT generation FROM bling_events WHERE company_id = %s ORDER BY id", A), [(1,), (2,)]
        )

    async def test_a_proven_account_keeps_the_door_open(self):
        self.query("UPDATE bling_connections SET account_id = 'provada' WHERE company_id = %s", A)
        self.mine = await self.source()
        self.reconnect("provada")
        self.assertEqual(await self.send(), 204)
        self.reconnect("outra")
        with self.assertLogs("uvicorn.error", "WARNING"):
            self.assertEqual(await self.send(message(event_id="ev-2")), 409)

    async def test_disconnecting_or_removing_closes_the_door(self):
        self.query("UPDATE bling_connections SET status = 'disconnected', ended_at = now() WHERE company_id = %s", A)
        with self.assertLogs("uvicorn.error", "WARNING"):
            self.assertEqual(await self.send(), 409)
        with self.assertLogs("app.access", "WARNING"), self.assertRaises(SourceChanged):
            await self.source()
        await remove_source(self.database, identity(ANA), Connector.BLING_MCP)
        self.assertEqual(await self.send(), 401)
        self.assertEqual(
            self.query("SELECT secret, key_version FROM bling_event_sources WHERE company_id = %s", A), [(None, None)]
        )
        with self.assertLogs("app.access", "WARNING"), self.assertRaises(SourceChanged):
            await remove_source(self.database, identity(ANA), Connector.BLING_MCP)

    async def test_registering_again_replaces_the_secret(self):
        before, self.mine = self.mine, await self.source(secret="segredo-novo")  # noqa: S106
        self.assertEqual(await self.send(source=before), 401)
        self.assertEqual(await self.send(secret="segredo-novo"), 204)  # noqa: S106
        self.assertEqual(self.trail_of(), [("event_source.registered", "succeeded")] * 2)

    async def test_only_the_owner_registers_and_the_secret_stays_sealed(self):
        with self.assertLogs("app.access", "WARNING"):
            for call in (self.source(HUGO), remove_source(self.database, identity(HUGO), Connector.BLING_MCP)):
                with self.assertRaises(AccessDenied):
                    await call
        stored = self.query("SELECT secret, account FROM bling_event_sources WHERE company_id = %s", A)
        self.assertNotIn(SECRET.encode(), bytes(stored[0][0]))
        for database in (self.database, self.worker):
            for table in ("bling_event_sources", "bling_events"):
                with self.subTest(table=table), self.assertRaises(DatabaseError):
                    async with self.raw(ANA, A, database) as session:
                        await session.execute(text(f"SELECT * FROM {table}"))  # noqa: S608

    async def test_a_new_key_takes_the_secret_along(self):
        both = settings(KEY, NEXT_KEY).keys()
        with connect(self.settings(MigrationDatabase)) as connection:
            self.assertEqual(ops_bling.check(connection, self.keys), {1: (1, 1)})
            self.assertEqual((ops_bling.rekey(connection, both), ops_bling.rekey(connection, both)), (1, 0))
        self.app.state.bling_keys = both
        self.assertEqual(await self.send(), 204)


class RecoveryTests(IntakeTestCase):
    async def test_a_worker_that_dies_after_starting_leaves_the_event_to_the_next(self):
        await self.send()
        async with self.worker.transaction() as session:
            event = await session.scalar(text("SELECT args ->> 'evento' FROM fila.procrastinate_jobs"))
            self.assertEqual(await session.scalar(text("SELECT begin_bling_event(:id)"), {"id": event}), "process")
        # O primeiro worker caiu aqui: contou a execução e não gravou o fim.
        with self.assertLogs("app.jobs", "INFO"):
            await self.work()
        self.assertEqual(self.events(), [("ev-1", "done", "accepted", 2)])
        async with self.worker.transaction() as session:
            self.assertEqual(await session.scalar(text("SELECT begin_bling_event(:id)"), {"id": event}), "finished")

    async def test_cleaning_keeps_what_is_pending_and_what_a_replay_would_need(self):
        for name in ("antigo", "parado", "recente"):
            await self.send(message(event_id=name))
        old = "now() - interval '40 days'"
        self.query(
            "UPDATE bling_events SET state = 'done', outcome = 'accepted', finished_at = now() "
            "WHERE event_id <> 'parado'"
        )
        self.query(f"UPDATE bling_events SET received_at = {old} WHERE event_id <> 'recente'")  # noqa: S608
        self.query(
            "INSERT INTO task_results (task, key, completed_at) SELECT task_name, args ->> 'key', "  # noqa: S608
            f"{old} FROM fila.procrastinate_jobs"
        )
        self.query("INSERT INTO task_results (task, key) VALUES ('pdv.evento', 'nova')")
        jobs = "SELECT j.id FROM fila.procrastinate_jobs j JOIN bling_events e ON e.id::text = j.args ->> 'evento'"
        finished = self.value(f"{jobs} WHERE e.event_id = %s", "antigo")
        self.query("UPDATE fila.procrastinate_jobs SET status = 'succeeded' WHERE id = %s", finished)
        self.query(f"UPDATE fila.procrastinate_events SET at = {old} WHERE job_id = %s", finished)  # noqa: S608
        with self.assertLogs("app.jobs", "INFO") as logs:
            await housekeeping(self.worker)
        self.assertIn("1 avisos, 1 tarefas e 1 resultados", logs.output[0])
        self.assertEqual({row[0] for row in self.events()}, {"parado", "recente"})
        self.assertEqual((self.jobs(), self.value("SELECT count(*) FROM task_results")), (2, 3))
        await housekeeping(self.worker)  # de novo, não há mais o que apagar

    async def test_a_chore_that_fails_does_not_stop_the_worker(self):
        calls = []

        async def broken(_) -> None:
            calls.append(1)
            raise DatabaseUnavailable()

        await self.send()
        with self.assertLogs("app.jobs", "WARNING") as logs:
            await self.work(chores=[Chore("quebrada", 0.05, broken)])
            await eventually(lambda: bool(calls))
        self.assertIn("Rotina adiada: quebrada", logs.output[0])
        self.assertEqual(self.events()[0][1], "done")


if __name__ == "__main__":
    unittest.main()
