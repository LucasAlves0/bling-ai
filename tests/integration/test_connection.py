"""Conexão real: consulta, transações, limites, quedas e encerramento."""

import asyncio
import unittest
from unittest.mock import patch

import httpx
from sqlalchemy import text
from support import DatabaseTestCase, eventually

from app.config import ApiDatabase, MigrationDatabase
from app.database import engine
from app.database.errors import DatabaseFailure, DatabaseUnavailable
from app.database.models import Company
from app.main import app


class ConnectionTests(DatabaseTestCase):
    async def test_simple_query_and_session_settings(self):
        async with self.open().transaction() as session:
            self.assertEqual(await session.scalar(text("SELECT 40 + 2")), 42)
            self.assertEqual(await session.scalar(text("SELECT current_database()")), self.name)
            self.assertTrue((await session.scalar(text("SHOW server_version"))).startswith("18."))
            for setting, expected in (("timezone", "UTC"), ("statement_timeout", "30s"), ("server_encoding", "UTF8")):
                self.assertEqual(await session.scalar(text(f"SHOW {setting}")), expected)

    async def test_commit_keeps_and_error_undoes_everything(self):
        database = self.open(MigrationDatabase)
        async with database.transaction() as session:
            session.add(Company(name="Confirmada"))
        with self.assertRaisesRegex(ValueError, "falha depois de gravar"):
            async with database.transaction() as session:
                session.add(Company(name="Desfeita"))
                await session.flush()
                raise ValueError("falha depois de gravar")
        self.assertEqual(self.query("SELECT name FROM companies"), [("Confirmada",)])

    async def test_uncommitted_changes_are_invisible_to_others(self):
        async with self.open(MigrationDatabase).transaction() as session:
            session.add(Company(name="Ainda não"))
            await session.flush()
            self.assertEqual(self.value("SELECT count(*) FROM companies"), 0)

    async def test_query_errors_are_not_reported_as_unavailable(self):
        database = self.open(MigrationDatabase)
        with self.assertRaises(DatabaseFailure) as caught:
            async with database.transaction() as session:
                await session.execute(text("SELECT * FROM inexistente"))
        self.assertTrue(caught.exception.needs_setup)
        with self.assertRaises(DatabaseFailure) as caught:
            async with database.transaction() as session:
                await session.execute(text("INSERT INTO companies (name) VALUES (:name)"), {"name": " "})
        self.assertEqual(caught.exception.constraint, "ck_companies_name_filled")
        self.assertTrue(await database.is_available())

    async def test_pool_has_a_firm_limit(self):
        with patch.object(engine, "POOL_TIMEOUT_SECONDS", 0.2):
            database = self.open(pool_size=2)

        async def hold(release: asyncio.Event) -> None:
            async with database.transaction() as session:
                await session.execute(text("SELECT 1"))
                await release.wait()

        release = asyncio.Event()
        holders = [asyncio.create_task(hold(release)) for _ in range(2)]
        await eventually(lambda: database.engine.pool.checkedout() == 2)
        with self.assertRaises(DatabaseUnavailable):
            async with database.transaction() as session:
                await session.execute(text("SELECT 1"))
        release.set()
        await asyncio.gather(*holders)
        self.assertTrue(await database.is_available())

    async def test_cancelled_request_returns_its_connection(self):
        """Quem fecha a página no meio não pode consumir o pool nem deixar algo gravado pela metade."""
        database = self.open(MigrationDatabase, pool_size=1)

        async def interrupted() -> None:
            async with database.transaction() as session:
                session.add(Company(name="Interrompida"))
                await session.flush()
                await session.execute(text("SELECT pg_sleep(30)"))

        request = asyncio.create_task(interrupted())
        sleeping = "SELECT count(*) FROM pg_stat_activity WHERE datname = %s AND wait_event = 'PgSleep'"
        await eventually(lambda: self.value(sleeping, self.name) == 1)
        request.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await request
        await eventually(lambda: self.value(sleeping, self.name) == 0)
        self.assertEqual(database.engine.pool.checkedout(), 0)
        self.assertTrue(await database.is_available())
        self.assertEqual(self.value("SELECT count(*) FROM companies"), 0)

    async def test_lost_connections_are_replaced(self):
        database = self.open(pool_size=1)
        with self.assertRaises(DatabaseUnavailable):
            async with database.transaction() as session:
                pid = await session.scalar(text("SELECT pg_backend_pid()"))
                self.query("SELECT pg_terminate_backend(%s)", pid)
                await session.execute(text("SELECT 1"))
        async with database.transaction() as session:
            self.assertNotEqual(await session.scalar(text("SELECT pg_backend_pid()")), pid)


class ApplicationTests(DatabaseTestCase):
    async def test_ready_and_clean_shutdown(self):
        connections = "SELECT count(*) FROM pg_stat_activity WHERE datname = %s AND application_name = 'bling-ai'"
        with patch.object(engine, "load_database_settings", return_value=self.settings(ApiDatabase)):
            async with app.router.lifespan_context(app):
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as http:
                    response = await http.get("/ready")
                self.assertEqual((response.status_code, response.json()), (200, {"status": "OK"}))
                self.assertEqual(self.value(connections, self.name), 1)
        self.assertEqual(self.value(connections, self.name), 0)
        self.assertIsNone(app.state.database)


if __name__ == "__main__":
    unittest.main()
