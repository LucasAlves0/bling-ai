"""Configuração, loop de eventos e comportamento da API sem banco. Nada aqui precisa do PostgreSQL."""

import asyncio
import os
import sys
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch

import httpx
from app_support import app
from isolation import block_external_access

from app import runtime
from app.config import (
    AdminDatabase,
    ApiDatabase,
    BackupDatabase,
    DatabaseConfigurationError,
    DatabaseSettings,
    MigrationDatabase,
    WorkerDatabase,
    load_database_settings,
)
from app.database import engine
from app.database.engine import Database
from app.database.errors import DatabaseError, DatabaseUnavailable

block_external_access()

PASSWORD = "s3nh@/ficticia"


def settings[T: DatabaseSettings](kind: type[T] = ApiDatabase, **values) -> T:
    # Os valores passados aqui vencem variáveis de ambiente e arquivos.
    complete = {"host": "127.0.0.1", "port": 1, "db": "bling_ai_test", kind.credential_variable: PASSWORD}
    return kind(_env_file=None, **{**complete, "APP_ENV": "test", **values})


class LoadSettingsTests(unittest.TestCase):
    def setUp(self) -> None:
        clean = {k: v for k, v in os.environ.items() if not k.upper().startswith(("POSTGRES_", "APP_ENV"))}
        patcher = patch.dict(os.environ, clean, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def load(self, **variables: str) -> DatabaseSettings | None:
        with patch.dict(os.environ, variables):
            return load_database_settings(ApiDatabase, env_file=None)

    def test_defaults_are_local(self):
        loaded = self.load(POSTGRES_API_PASSWORD=PASSWORD)
        self.assertEqual((loaded.host, loaded.port, loaded.db), ("127.0.0.1", 5433, "bling_ai"))
        self.assertEqual(loaded.environment, "development")

    def test_missing_password_means_not_configured(self):
        self.assertIsNone(self.load())
        self.assertIsNone(self.load(POSTGRES_API_PASSWORD=""))  # como vem no .env.example

    def test_each_role_only_accepts_its_own_password(self):
        """O administrador não pode servir de reserva: a API voltaria a administrar o banco sem aviso."""
        kinds = AdminDatabase, MigrationDatabase, ApiDatabase, WorkerDatabase, BackupDatabase
        self.assertEqual(len({settings(kind).username for kind in kinds}), 5)
        for kind in kinds:
            others = {other.credential_variable: PASSWORD for other in kinds if other is not kind}
            with self.subTest(kind=kind.__name__), patch.dict(os.environ, {**others, "POSTGRES_USER": "outro"}):
                self.assertIsNone(load_database_settings(kind, env_file=None))
                self.assertEqual(settings(kind).username, "outro" if kind is AdminDatabase else kind.role)

    def test_file_is_read_and_unrelated_variables_are_ignored(self):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder, "exemplo.env")
            lines = f"POSTGRES_API_PASSWORD={PASSWORD}", "POSTGRES_DB=outro", "OPENAI_API_KEY=x"
            file.write_text("\n".join(lines), encoding="utf-8")
            self.assertEqual(load_database_settings(ApiDatabase, file).db, "outro")

    def test_errors_name_the_variable_and_hide_the_value(self):
        for variables, name in (
            ({"POSTGRES_PORT": "segredo-1"}, "POSTGRES_PORT"),
            ({"APP_ENV": "segredo-2"}, "APP_ENV"),
            ({"POSTGRES_POOL_SIZE": "0"}, "POSTGRES_POOL_SIZE"),
        ):
            with self.subTest(name=name), self.assertRaises(DatabaseConfigurationError) as caught:
                self.load(**{"POSTGRES_API_PASSWORD": PASSWORD, **variables})
            self.assertIn(name, str(caught.exception))
            self.assertNotIn("segredo", str(caught.exception))
            self.assertNotIn(PASSWORD, str(caught.exception))

    def test_production_requires_a_verified_connection(self):
        production = {"POSTGRES_API_PASSWORD": PASSWORD, "APP_ENV": "production"}
        with self.assertRaisesRegex(DatabaseConfigurationError, "verify-full"):
            self.load(**production)
        self.assertEqual(self.load(**production, POSTGRES_SSLMODE="verify-full").sslmode, "verify-full")

    def test_password_is_hidden_and_special_characters_survive(self):
        example = settings()
        self.assertNotIn(PASSWORD, repr(example) + str(example.url()))
        self.assertEqual(example.url().password, PASSWORD)
        self.assertEqual(example.connection("teste", "outro")["dbname"], "outro")


class RuntimeTests(unittest.TestCase):
    def test_chosen_loop_supports_the_database(self):
        async def check() -> bool:
            return runtime.loop_supports_database()

        self.assertTrue(runtime.run(check()))

    @unittest.skipUnless(sys.platform == "win32", "só o Windows tem o ProactorEventLoop")
    def test_default_windows_loop_is_detected(self):
        async def check() -> bool:
            return runtime.loop_supports_database()

        with asyncio.Runner(loop_factory=asyncio.ProactorEventLoop) as runner:
            self.assertFalse(runner.run(check()))


class WithoutDatabaseTests(unittest.TestCase):
    """A API precisa funcionar sem banco: nada do MVP depende dele ainda."""

    @asynccontextmanager
    async def running(self, configured):
        with patch.object(engine, "load_database_settings", side_effect=[configured]):
            async with app.router.lifespan_context(app):
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as http:
                    yield http

    def statuses(self, configured, *, supported: bool = True) -> tuple[int, dict, int]:
        async def check():
            with patch.object(engine, "loop_supports_database", return_value=supported):
                async with self.running(configured) as http:
                    ready = await http.get("/ready")
                    return ready.status_code, ready.json(), (await http.get("/health")).status_code

        with self.assertLogs("uvicorn.error", "INFO") as logs:
            result = runtime.run(check())
        self.assertNotIn(PASSWORD, "".join(logs.output))
        self.log = "".join(logs.output)
        return result

    def test_not_configured(self):
        self.assertEqual(self.statuses(None), (503, {"status": "UNAVAILABLE"}, 200))
        self.assertIn("não configurado", self.log)

    def test_invalid_configuration(self):
        self.assertEqual(self.statuses(DatabaseConfigurationError("motivo")), (503, {"status": "UNAVAILABLE"}, 200))
        self.assertIn("motivo", self.log)

    def test_incompatible_loop(self):
        self.assertEqual(self.statuses(settings(), supported=False), (503, {"status": "UNAVAILABLE"}, 200))
        self.assertIn("--loop app.runtime:new_event_loop", self.log)

    def test_server_down_does_not_leak_the_address(self):
        async def check():
            database = Database(settings())
            try:
                with self.assertRaises(DatabaseUnavailable) as caught:
                    async with database.transaction() as session:
                        await session.connection()
                return caught.exception
            finally:
                await database.close()

        error = runtime.run(check())
        self.assertEqual(str(error), "Banco de dados indisponível.")
        self.assertTrue(error.__suppress_context__)

    def test_unavailable_database_becomes_503(self):
        async def check():
            handler = app.exception_handlers[DatabaseError]
            return await handler(None, DatabaseUnavailable())

        response = runtime.run(check())
        self.assertEqual(response.status_code, 503)
        self.assertRegex(
            response.body.decode(), r'^{"detail":"Banco de dados indisponível.","ocorrencia":"[0-9a-f]{12}"}$'
        )


if __name__ == "__main__":
    unittest.main()
