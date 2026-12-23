"""Nenhum erro do banco mostra os valores que o causaram: resposta, log, traceback ou mensagem."""

import io
import logging
import traceback
import unittest

import httpx
import psycopg
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from support import DatabaseTestCase

from app.config import ApiDatabase, MigrationDatabase
from app.database.engine import Database, install_database
from app.database.errors import DatabaseError, DatabaseFailure, DatabaseUnavailable, translate
from app.jobs.demo import EVENT, register_demo_tasks
from app.jobs.queue import create_queue, enqueue

SECRET = "reservado"
EMAIL = f"{SECRET}@demo.example"
USER = "INSERT INTO users (id, name, email) VALUES (gen_random_uuid(), :name, :email)"
# nome: (comando, valores, categoria, sqlstate, restrição, resposta HTTP)
FAILURES = {
    "unicidade": (USER, {"name": SECRET, "email": EMAIL}, "registro repetido", "23505", "uq_users_email", 409),
    "chave estrangeira": (
        "INSERT INTO units (company_id, name) VALUES (gen_random_uuid(), :name)",
        {"name": SECRET},
        "registro relacionado inexistente ou em uso",
        "23503",
        "fk_units_companies",
        409,
    ),
    "regra": (
        USER,
        {"name": SECRET, "email": SECRET.upper()},
        "valor fora da regra",
        "23514",
        "ck_users_email_normalized",
        422,
    ),
    "obrigatório": (USER, {"name": None, "email": f"2{EMAIL}"}, "campo obrigatório vazio", "23502", None, 422),
    "formato": ("SELECT CAST(:value AS uuid)", {"value": SECRET}, "valor em formato inválido", "22P02", None, 422),
    "permissão": (
        "SELECT * FROM pg_authid WHERE rolname = 'reservado'",
        {},
        "permissão negada",
        "42501",
        None,
        500,
    ),
    "estrutura": ("SELECT reservado FROM users", {}, "estrutura diferente da esperada", "42703", None, 500),
}


class ErrorTests(DatabaseTestCase):
    async def asyncSetUp(self) -> None:
        # A API não cria pessoas; o tratamento dos erros é o mesmo para qualquer papel.
        self.database = self.open(MigrationDatabase)
        await self.execute(USER, FAILURES["unicidade"][1])

    async def execute(self, statement: str, values: dict) -> None:
        async with self.database.transaction() as session:
            await session.execute(text(statement), values)

    def assert_safe(self, shown: str) -> None:
        passwords = [self.settings(kind).password.get_secret_value() for kind in (ApiDatabase, MigrationDatabase)]
        for value in (SECRET, SECRET.upper(), *passwords, "bling_ai_api:", "bling_ai_migracao:"):
            self.assertNotIn(value, shown)

    async def test_failures_keep_the_category_and_lose_the_values(self):
        for name, (statement, values, category, sqlstate, constraint, _) in FAILURES.items():
            with self.subTest(name=name), self.assertRaises(DatabaseFailure) as caught:
                await self.execute(statement, values)
            error = caught.exception
            self.assertEqual((error.category, error.sqlstate, error.constraint), (category, sqlstate, constraint))
            self.assertRegex(error.diagnosis, rf"sqlstate={sqlstate} .*ocorrencia={error.reference}")
            self.assert_safe("".join(traceback.format_exception(error)) + error.diagnosis + repr(error))

    async def test_even_a_direct_use_of_the_engine_is_safe(self):
        """O erro bruto, sem `transaction`, com toda a cadeia de causas no traceback."""
        statement, values, *_ = FAILURES["unicidade"]
        with self.assertRaises(DBAPIError) as caught:
            async with self.database.engine.begin() as connection:
                await connection.execute(text(statement), values)
        shown = "".join(traceback.format_exception(caught.exception))
        self.assertIn("detalhes omitidos (sqlstate=23505)", shown)
        self.assert_safe(shown)
        self.assertEqual(translate(caught.exception).constraint, "uq_users_email")

    async def test_http_responses_and_logs(self):
        app = FastAPI()
        install_database(app)

        @app.get("/falha/{name}")
        async def fail(name: str) -> None:
            await self.execute(*FAILURES[name][:2])

        @app.get("/direto/{kind}")
        async def direct(kind: str) -> None:
            if kind == "psycopg":
                raise psycopg.errors.UniqueViolation(f"Key (email)=({SECRET}) already exists")
            async with self.database.engine.begin() as connection:
                await connection.execute(text(FAILURES["unicidade"][0]), FAILURES["unicidade"][1])

        output = io.StringIO()
        handler = logging.StreamHandler(output)
        logging.getLogger().addHandler(handler)
        self.addCleanup(logging.getLogger().removeHandler, handler)
        expected = {f"/falha/{name}": case[5] for name, case in FAILURES.items()}
        expected |= {"/direto/psycopg": 409, "/direto/sqlalchemy": 409}
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as http:
            for path, status in expected.items():
                with self.subTest(path=path), self.assertLogs("uvicorn.error", "ERROR") as logs:
                    response = await http.get(path)
                self.assertEqual(response.status_code, status)
                body, log = response.json(), "".join(logs.output)
                self.assertEqual(set(body), {"detail", "ocorrencia"})
                self.assertIn(body["ocorrencia"], log)  # a resposta leva à linha do log
                self.assertNotIn("sqlstate", response.text)
                self.assert_safe(response.text + log)
        self.assert_safe(output.getvalue())

    async def test_connection_failures(self):
        for changes in ({"POSTGRES_API_PASSWORD": f"senha-{SECRET}"}, {"port": 1}):
            database = Database(self.settings(ApiDatabase, **changes))
            self.addAsyncCleanup(database.close)
            with self.subTest(changes=list(changes)), self.assertRaises(DatabaseUnavailable) as caught:
                async with database.transaction() as session:
                    await session.execute(text("SELECT 1"))
            self.assert_safe("".join(traceback.format_exception(caught.exception)))

    async def test_queue_errors_do_not_show_arguments(self):
        queue = create_queue(self.settings(ApiDatabase), register_demo_tasks)
        self.query("ALTER TABLE fila.procrastinate_jobs ADD CONSTRAINT recusa CHECK (args->>'key' IS NULL)")
        with self.assertRaises(DatabaseError) as caught:
            async with self.open().transaction() as session:
                await enqueue(session, queue, EVENT, SECRET)
        self.assertEqual(caught.exception.constraint, "recusa")
        self.assert_safe("".join(traceback.format_exception(caught.exception)))


if __name__ == "__main__":
    unittest.main()
