"""Decisões da fila e da linha de comando que não dependem do PostgreSQL."""

import asyncio
import logging
import unittest
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import patch

from isolation import block_external_access
from test_database_config import settings

from app import runtime
from app.config import DatabaseConfigurationError
from app.database import seed
from app.jobs import __main__ as cli
from app.jobs.queue import MAX_DELAY_SECONDS, Backoff, PermanentFailure, create_queue, enqueue
from app.log_safety import install_sdk_log_redaction

block_external_access()


def job(attempts: int) -> SimpleNamespace:
    return SimpleNamespace(attempts=attempts)


class BackoffTests(unittest.TestCase):
    def delay(self, attempts: int, **options) -> float | None:
        with patch("app.jobs.queue.random.uniform", return_value=1):
            decision = Backoff(**options).get_retry_decision(exception=OSError(), job=job(attempts))
        return decision and decision.retry_at and self.seconds(decision)

    @staticmethod
    def seconds(decision) -> float:
        return round((decision.retry_at - datetime.now(UTC)).total_seconds())

    def test_wait_doubles_up_to_the_limit(self):
        self.assertEqual([self.delay(n) for n in range(4)], [2, 4, 8, 16])
        self.assertEqual(self.delay(20, max_attempts=99), MAX_DELAY_SECONDS)

    def test_attempts_run_out(self):
        self.assertIsNone(self.delay(4))
        self.assertIsNotNone(self.delay(3))

    def test_permanent_failure_is_not_retried(self):
        self.assertIsNone(Backoff().get_retry_decision(exception=PermanentFailure(), job=job(0)))

    def test_shutdown_returns_the_task_even_on_the_last_attempt(self):
        decision = Backoff().get_retry_decision(exception=asyncio.CancelledError(), job=job(99))
        self.assertLessEqual(self.seconds(decision), 0)


class QueueTests(unittest.TestCase):
    def test_key_is_required_and_limited(self):
        for key in ("", "x" * 201):
            with self.subTest(size=len(key)), self.assertRaises(ValueError):
                runtime.run(enqueue(None, create_queue(settings()), "tarefa", key))

    def test_library_logs_do_not_show_arguments(self):
        install_sdk_log_redaction()
        for name in ("procrastinate.worker", "sqlalchemy.engine", "psycopg.pool", "asyncio"):
            logger = logging.getLogger(name)
            handler = next(
                h for source in (logger, logger.parent, logger.parent.parent) if source for h in source.handlers
            )
            record = logger.makeRecord(name, logging.ERROR, "", 0, "tarefa(cliente=%s)", ("Fulano",), None)
            self.assertNotIn("Fulano", handler.format(record))


class CommandTests(unittest.TestCase):
    def failure(self, main, *arguments, configured) -> str:
        with (
            patch("app.config.load_database_settings", side_effect=[configured]),
            self.assertRaises(SystemExit) as caught,
        ):
            main(*arguments)
        return str(caught.exception)

    def test_demonstration_is_refused_in_production(self):
        production = settings(APP_ENV="production", sslmode="verify-full")
        self.assertIn("produção", self.failure(cli.main, ["demo", "evento"], configured=production))
        # O endereço também conta: esquecer APP_ENV em um servidor não pode liberar o comando.
        for configured in (production, settings(host="banco.exemplo.example")):
            self.assertIn("produção", self.failure(seed.main, configured=configured))
        self.assertNotIn("demo.evento", cli._queue(production).tasks)
        self.assertIn("demo.evento", cli._queue(settings()).tasks)

    def test_problems_are_explained_without_a_traceback(self):
        for main, arguments, role in ((cli.main, (["status"],), "WORKER"), (seed.main, (), "MIGRATION")):
            with self.subTest(main=main.__module__):
                self.assertRegex(self.failure(main, *arguments, configured=None), f"POSTGRES_{role}_PASSWORD")
                self.assertIn("motivo", self.failure(main, *arguments, configured=DatabaseConfigurationError("motivo")))
                self.assertIn("indisponível", self.failure(main, *arguments, configured=settings()))


if __name__ == "__main__":
    unittest.main()
