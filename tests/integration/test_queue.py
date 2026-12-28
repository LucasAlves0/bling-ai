"""Fila no PostgreSQL real: transação, tentativas, concorrência, idempotência e recuperação."""

import asyncio
import contextlib
import unittest

from procrastinate.exceptions import TaskNotFound
from procrastinate.jobs import Status
from sqlalchemy import text
from support import DatabaseTestCase, eventually

from app.config import ApiDatabase, WorkerDatabase
from app.database.errors import DatabaseFailure
from app.jobs.demo import EVENT, FILE, register_demo_tasks
from app.jobs.queue import Backoff, create_queue, enqueue, idempotent_task, record_once
from app.jobs.worker import Chore, Stuck, Worker, WorkerOptions, recover_interrupted

EFFECT = text("INSERT INTO efeitos (name) VALUES (:name)")
FAST = Backoff(max_attempts=3, first_delay=0.01)
COUNT = "SELECT count(*) FROM fila.procrastinate_jobs WHERE status = ANY(%s::fila.procrastinate_job_status[])"


class QueueTestCase(DatabaseTestCase):
    async def asyncSetUp(self) -> None:
        # A API enfileira e o worker executa, cada um com o próprio papel.
        self.api, self.database = self.open(ApiDatabase), self.open(WorkerDatabase)
        self.running = self.peak = 0
        # Uma tabela só do teste: em uso, nem a API nem o worker criam empresas.
        self.query("CREATE TABLE efeitos (name text NOT NULL)")
        self.query("GRANT INSERT ON efeitos TO bling_ai_api, bling_ai_worker")

    def queue(self, *registrars):
        return create_queue(self.settings(WorkerDatabase), lambda q: register_demo_tasks(q, retry=FAST), *registrars)

    async def put(self, task: str, key: str, queue=None, **arguments) -> int | None:
        async with self.api.transaction() as session:
            return await enqueue(session, queue or self.queue(), task, key, **arguments)

    def count(self, *states: str) -> int:
        return self.value(COUNT, list(states))

    def job(self, job_id: int) -> tuple[str, int]:
        return self.query("SELECT status::text, attempts FROM fila.procrastinate_jobs WHERE id = %s", job_id)[0]

    @contextlib.asynccontextmanager
    async def worker(self, queue=None, **options):
        worker = Worker(
            self.database,
            queue or self.queue(),
            WorkerOptions(**{"reconnect_seconds": 0.2, "poll_seconds": 0.1, **options}),
        )
        task = asyncio.create_task(worker.run())
        try:
            yield worker
        finally:
            worker.stop()
            await asyncio.wait_for(task, 30)

    async def drain(self, queue=None, **options) -> None:
        async with self.worker(queue, **options):
            await eventually(lambda: self.count("todo", "doing") == 0)

    def effect_task(self, name: str, *, seconds: float = 0, timeout: float = 5, effect=None, until=None):
        """Cada execução com efeito grava uma linha em `efeitos`."""

        async def write(session, result) -> None:
            await session.execute(EFFECT, {"name": result["name"]})
            if effect is not None:
                await effect(session, result)

        def register(queue) -> None:
            @idempotent_task(queue, name, timeout=timeout, effect=write, retry=FAST)
            async def compute(*, attempt: int, label: str) -> dict:
                self.running += 1
                self.peak = max(self.peak, self.running)
                try:
                    await (eventually(until) if until else asyncio.sleep(seconds))
                finally:
                    self.running -= 1
                return {"name": label}

        return register


class EnqueueTests(QueueTestCase):
    async def test_task_exists_only_if_the_transaction_is_confirmed(self):
        with self.assertRaises(ValueError):
            async with self.api.transaction() as session:
                await session.execute(EFFECT, {"name": "Desfeita"})
                await enqueue(session, self.queue(), EVENT, "k1")
                raise ValueError
        self.assertEqual(self.count("todo"), 0)
        self.assertIsNotNone(await self.put(EVENT, "k1"))
        self.assertEqual(self.count("todo"), 1)

    async def test_waiting_duplicate_is_ignored_without_losing_the_transaction(self):
        await self.put(EVENT, "k1")
        async with self.api.transaction() as session:
            await session.execute(EFFECT, {"name": "Preservada"})
            self.assertIsNone(await enqueue(session, self.queue(), EVENT, "k1"))
            self.assertIsNotNone(await enqueue(session, self.queue(), EVENT, "k2"))
        self.assertEqual((self.count("todo"), self.value("SELECT count(*) FROM efeitos")), (2, 1))

    async def test_unknown_task_is_refused(self):
        with self.assertRaises(TaskNotFound):
            await self.put("inexistente", "k1")


class StuckTests(QueueTestCase):
    """AUD-02-04: o worker dava sinal de vida e nada mais, e ninguém o substituía."""

    def older(self, minutes: int = 10) -> None:
        self.query("UPDATE fila.procrastinate_events SET at = at - make_interval(mins => %s)", minutes)

    async def test_one_that_takes_nothing_ends_and_the_next_does_the_work(self):
        await self.put(EVENT, "k1")
        self.older()
        queue, told = self.queue(), []

        async def beats_only(**_) -> None:
            await asyncio.Event().wait()

        queue.run_worker_async = beats_only  # a fila gira, dá sinal e não pega nada
        options = WorkerOptions(stuck_seconds=0.8)
        worker = Worker(self.database, queue, options, on_stuck=lambda: told.append(True))
        with self.assertRaises(Stuck):
            await asyncio.wait_for(worker.run(), 30)
        self.assertEqual((told, self.count("todo")), ([True], 1))
        await self.drain()
        self.assertEqual(self.count("succeeded"), 1)

    async def test_a_long_task_a_full_queue_and_an_empty_one_are_not_stuck(self):
        free = []
        queue = self.queue(self.effect_task("longa", timeout=60, until=lambda: free))
        async with self.worker(queue, concurrency=1, stuck_seconds=0.8) as worker:
            await asyncio.sleep(2)  # vazia
            await self.put("longa", "a", queue, label="a")
            await eventually(lambda: self.running == 1)
            await self.put("longa", "b", queue, label="b")  # não há lugar para ela
            self.older()
            await asyncio.sleep(2.5)
            self.assertFalse(worker._stopping.is_set())
            self.assertEqual((self.count("doing"), self.count("todo")), (1, 1))
            free.append(True)
            await eventually(lambda: self.count("succeeded") == 2)
        self.assertEqual(self.value("SELECT count(*) FROM efeitos"), 2)  # cada efeito, uma vez

    async def test_a_chore_that_hangs_does_not_stop_the_next_ones(self):
        turns = []

        async def hangs(_) -> None:
            turns.append(len(turns))
            if len(turns) == 1:
                await asyncio.Event().wait()

        worker = Worker(self.database, self.queue(), WorkerOptions(), [Chore("presa", 0.1, hangs, limit_seconds=0.5)])
        with self.assertLogs("app.jobs", "WARNING") as log:
            task = asyncio.create_task(worker.run())
            await eventually(lambda: len(turns) >= 3)
            worker.stop()
            await asyncio.wait_for(task, 30)
        self.assertIn("Rotina adiada: presa erro=TimeoutError", str(log.output))


class ProcessingTests(QueueTestCase):
    async def test_event_and_file_are_processed(self):
        event, file = await self.put(EVENT, "e"), await self.put(FILE, "f", paginas=2, segundos_por_pagina=0)
        await self.drain()
        self.assertEqual((self.job(event)[0], self.job(file)[0]), ("succeeded", "succeeded"))
        results = dict(self.query("SELECT task, result FROM task_results"))
        self.assertEqual((results[EVENT]["tentativa"], results[FILE]["paginas"]), (1, 2))

    async def test_same_key_has_one_effect(self):
        queue = self.queue(self.effect_task("cadastro"))
        for _ in range(2):
            await self.put("cadastro", "pedido-1", queue, label="Única")
            await self.drain(queue)
        self.assertEqual((self.count("succeeded"), self.value("SELECT count(*) FROM efeitos")), (2, 1))

    async def test_simultaneous_executions_have_one_effect(self):
        async def effect(session, result) -> None:
            await session.execute(EFFECT, {"name": "Única"})
            await session.flush()
            await asyncio.sleep(0.1)

        attempts = [record_once(self.database, "t", "k", {}, effect) for _ in range(4)]
        self.assertEqual(sorted(await asyncio.gather(*attempts)), [False, False, False, True])
        self.assertEqual(self.value("SELECT count(*) FROM efeitos"), 1)

    async def test_failed_effect_is_undone_and_retried(self):
        calls = []

        async def fail_once(session, result) -> None:
            await session.flush()
            calls.append(1)
            if len(calls) == 1:
                raise OSError("falha depois de gravar")

        queue = self.queue(self.effect_task("cadastro", effect=fail_once))
        job_id = await self.put("cadastro", "k", queue, label="Única")
        await self.drain(queue)
        self.assertEqual((len(calls), self.job(job_id)[0]), (2, "succeeded"))
        self.assertEqual(self.value("SELECT count(*) FROM efeitos"), 1)

    async def test_failures_retry_run_out_or_stop_at_once(self):
        recovered = await self.put(EVENT, "a", falhas=2)
        exhausted = await self.put(EVENT, "b", falhas=99)
        invalid = await self.put(EVENT, "c", invalido=True)
        with self.assertLogs("app.jobs", "INFO") as logs:
            await self.drain()
        self.assertEqual(self.job(recovered), ("succeeded", 3))
        self.assertEqual(self.job(exhausted), ("failed", 3))
        self.assertEqual(self.job(invalid), ("failed", 1))
        self.assertEqual(self.query("SELECT key FROM task_results"), [("a",)])
        self.assertIn("erro=PermanentFailure", "".join(logs.output))

    async def test_slow_task_is_interrupted(self):
        queue = self.queue(self.effect_task("lenta", seconds=30, timeout=0.05))
        job_id = await self.put("lenta", "k", queue, label="x")
        with self.assertLogs("app.jobs", "WARNING") as logs:
            await self.drain(queue)
        self.assertEqual(self.job(job_id), ("failed", 3))
        self.assertIn("erro=TimeoutError", "".join(logs.output))

    async def test_task_that_cancels_itself_runs_out_of_attempts(self):
        """Só a parada do worker devolve a tarefa sem limite; antes, isto repetia para sempre."""
        calls = []

        def register(queue) -> None:
            @idempotent_task(queue, "cancelada", timeout=5, retry=FAST)
            async def compute(*, attempt: int) -> dict:
                calls.append(attempt)
                raise asyncio.CancelledError

        queue = self.queue(register)
        job_id = await self.put("cancelada", "k", queue)
        await self.drain(queue)
        self.assertEqual((self.job(job_id), calls), (("failed", 3), [1, 2, 3]))

    async def test_two_workers_share_the_work_within_the_limit(self):
        # A primeira só termina depois de outra começar: a sobreposição não depende da velocidade da máquina.
        queues = [self.queue(self.effect_task("cadastro", until=lambda: self.peak > 1)) for _ in range(2)]
        for number in range(30):
            await self.put("cadastro", f"k{number}", queues[0], label=f"Empresa {number}")
        async with self.worker(queues[0], concurrency=3), self.worker(queues[1], concurrency=3):
            await eventually(lambda: self.count("succeeded") == 30)
        self.assertEqual(self.value("SELECT count(DISTINCT name) FROM efeitos"), 30)
        self.assertEqual(self.value("SELECT count(*) FROM efeitos"), 30)
        self.assertGreater(self.peak, 1)
        self.assertLessEqual(self.peak, 6)

    async def test_logs_do_not_show_arguments(self):
        queue = self.queue(self.effect_task("cadastro"))
        await self.put("cadastro", "chave-reservada", queue, label="Nome Reservado")
        with self.assertLogs("app.jobs", "DEBUG") as logs:
            await self.drain(queue)
        self.assertNotRegex("".join(logs.output), "(?i)reservad")


class MissingStructureTests(QueueTestCase):
    async def test_worker_stops_with_an_explanation(self):
        """Uma tabela ou permissão que falta não volta sozinha: insistir esconderia a causa."""
        for statement in ("REVOKE ALL ON fila.procrastinate_jobs FROM bling_ai_worker", "DROP SCHEMA fila CASCADE"):
            self.query(statement)
            worker = Worker(self.database, self.queue(), WorkerOptions(reconnect_seconds=0.1))
            with self.subTest(statement=statement), self.assertRaises(DatabaseFailure) as caught:
                await asyncio.wait_for(worker.run(), 20)
            self.assertTrue(caught.exception.needs_setup)


class StopTests(QueueTestCase):
    async def test_stop_waits_for_the_current_task(self):
        job_id = await self.put(FILE, "f", paginas=5, segundos_por_pagina=0.1)
        waiting = await self.put(FILE, "g", paginas=1, segundos_por_pagina=0)
        async with self.worker(concurrency=1):
            await eventually(lambda: self.count("doing") == 1)
        self.assertEqual((self.job(job_id)[0], self.job(waiting)[0]), ("succeeded", "todo"))

    async def test_task_longer_than_the_grace_period_goes_back_to_the_queue(self):
        job_id = await self.put(FILE, "f", paginas=100, segundos_por_pagina=0.1)
        async with self.worker(grace_seconds=0.1):
            await eventually(lambda: self.count("doing") == 1)
        self.assertEqual(self.job(job_id), ("todo", 1))
        self.assertEqual(self.value("SELECT count(*) FROM task_results"), 0)


class RecoveryTests(QueueTestCase):
    def abandon(self, job_id: int, attempts: int = 0, task: str = EVENT) -> None:
        """Deixa a tarefa como fica quando o processo do worker morre no meio dela."""
        self.query(
            "WITH dead AS (INSERT INTO fila.procrastinate_workers (last_heartbeat) "
            "VALUES (now() - interval '1 hour') RETURNING id) "
            "UPDATE fila.procrastinate_jobs SET status = 'doing', attempts = %s, task_name = %s, "
            "worker_id = (SELECT id FROM dead) WHERE id = %s",
            attempts,
            task,
            job_id,
        )

    async def test_abandoned_tasks_return_until_the_attempts_run_out(self):
        first, last, unknown = [await self.put(EVENT, key) for key in "abc"]
        self.abandon(first)
        self.abandon(last, attempts=2)
        self.abandon(unknown, task="removida")
        queue = self.queue()
        async with queue.open_async():
            self.assertEqual(await recover_interrupted(self.database, queue, 30), 3)
            self.assertEqual(await recover_interrupted(self.database, queue, 30), 0)
        self.assertEqual(self.job(first), ("todo", 1))
        self.assertEqual((self.job(last)[0], self.job(unknown)[0]), ("failed", "failed"))

    async def test_finished_task_that_could_not_report_is_recovered(self):
        """O banco caiu na hora de registrar o fim, e o worker continua vivo."""
        late, running = await self.put(EVENT, "a"), await self.put(EVENT, "b")
        self.query(
            "WITH alive AS (INSERT INTO fila.procrastinate_workers DEFAULT VALUES RETURNING id) "
            "UPDATE fila.procrastinate_jobs SET status = 'doing', worker_id = (SELECT id FROM alive)"
        )
        self.query(
            "UPDATE fila.procrastinate_events SET at = now() - interval '1 hour' "
            "WHERE type = 'started' AND job_id = %s",
            late,
        )
        queue = self.queue()
        async with queue.open_async():
            self.assertEqual(await recover_interrupted(self.database, queue, 30), 1)
        self.assertEqual((self.job(late), self.job(running)[0]), (("todo", 1), "doing"))

    async def test_only_one_worker_recovers_at_a_time(self):
        job_id = await self.put(EVENT, "a")
        self.abandon(job_id)
        queue = self.queue()
        async with queue.open_async(), self.database.transaction() as session:
            await session.execute(text("SELECT pg_advisory_xact_lock(7303002)"))
            self.assertEqual(await recover_interrupted(self.database, queue, 30), 0)
        self.assertEqual(self.job(job_id)[0], Status.DOING.value)

    async def test_running_worker_recovers_by_itself(self):
        job_id = await self.put(EVENT, "a")
        self.abandon(job_id)
        await self.drain(stalled_seconds=1)
        self.assertEqual(self.job(job_id)[0], "succeeded")

    async def test_lost_queue_connections_do_not_stop_the_worker(self):
        async with self.worker():
            await eventually(lambda: self.value("SELECT count(*) FROM fila.procrastinate_workers") == 1)
            self.query(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid()",
                self.name,
            )
            job_id = await self.put_retrying(EVENT, "depois")
            await eventually(lambda: self.job(job_id)[0] == "succeeded")

    async def put_retrying(self, task: str, key: str) -> int:
        self.assertTrue(await self.database.is_available())
        return await self.put(task, key)


if __name__ == "__main__":
    unittest.main()
