"""O compose.yaml real, em um projeto descartável: exposição, persistência, queda e volta do banco."""

import asyncio
import json
import os
import shutil
import socket
import subprocess
import unittest
import uuid
from unittest.mock import patch

import httpx
import psycopg
from alembic import command
from support import ROOT, VARIABLES, alembic_config, eventually, test_settings

from app.config import AdminDatabase, ApiDatabase, MigrationDatabase, WorkerDatabase
from app.database import engine
from app.database.engine import Database
from app.database.errors import DatabaseFailure, DatabaseUnavailable
from app.database.models import User
from app.database.seed import seed
from app.jobs.demo import EVENT, register_demo_tasks
from app.jobs.queue import create_queue, enqueue
from app.jobs.worker import Worker, WorkerOptions
from app.main import app
from ops.provision import ROLES, provision


class ContainerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        # Nome sorteado: os comandos abaixo, inclusive o que apaga o volume, só alcançam este projeto.
        self.project = f"bling-ai-descartavel-{uuid.uuid4().hex[:8]}"
        with socket.socket() as server:
            server.bind(("127.0.0.1", 0))
            self.port = server.getsockname()[1]
        self.addCleanup(self.compose, "down", "--volumes")
        self.compose("up", "--wait", "--wait-timeout", "90")

    def settings(self, kind, **changes):
        return test_settings(kind, port=self.port, **changes)

    def compose(self, *arguments: str, check: bool = True, **variables: str) -> subprocess.CompletedProcess:
        inherited = {k: v for k, v in os.environ.items() if not k.upper().startswith(("POSTGRES_", "COMPOSE_"))}
        values = {**VARIABLES, "POSTGRES_PORT": str(self.port), **variables}
        return subprocess.run(  # noqa: S603
            # Pasta de testes como projeto: o Compose não procura o .env da raiz.
            [
                shutil.which("docker"),
                "compose",
                "-p",
                self.project,
                "-f",
                str(ROOT / "compose.yaml"),
                "--project-directory",
                str(ROOT / "tests"),
                *arguments,
            ],
            env=inherited | values,
            capture_output=True,
            encoding="utf-8",
            check=check,
            timeout=120,
        )

    async def test_life_of_the_database(self):
        await asyncio.to_thread(self.check_exposure)
        await asyncio.to_thread(self.prepare)
        database = Database(self.settings(ApiDatabase))
        self.addAsyncCleanup(database.close)
        async with database.transaction() as session:
            await seed(session)

        queue = create_queue(self.settings(WorkerDatabase), register_demo_tasks)
        worker_database = Database(self.settings(WorkerDatabase))
        self.addAsyncCleanup(worker_database.close)
        worker = Worker(worker_database, queue, WorkerOptions(reconnect_seconds=0.3, stalled_seconds=2))
        logs = self.enterContext(self.assertLogs("app.jobs", "INFO"))
        working = asyncio.create_task(worker.run())
        with patch.object(engine, "load_database_settings", return_value=self.settings(ApiDatabase)):
            async with app.router.lifespan_context(app):
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as http:

                    async def statuses() -> tuple[int, int, int]:
                        paths = "/health", "/ready", "/auth/bling/status"
                        return tuple([(await http.get(path)).status_code for path in paths])

                    self.assertEqual(await statuses(), (200, 200, 200))
                    await asyncio.to_thread(self.compose, "stop")
                    self.assertEqual(await statuses(), (200, 503, 200))
                    with self.assertRaises(DatabaseUnavailable):
                        async with database.transaction() as session:
                            await seed(session)
                    await eventually(lambda: "indisponível" in "".join(logs.output), 40)
                    self.assertFalse(working.done())

                    # Remove o contêiner e o cria de novo; só o volume continua.
                    await asyncio.to_thread(self.compose, "down")
                    await asyncio.to_thread(self.compose, "up", "--wait", "--wait-timeout", "90")
                    self.assertEqual(await statuses(), (200, 200, 200))

        async with database.transaction() as session:
            self.assertEqual(await seed(session), 0)  # os 32 registros continuam lá
            await enqueue(session, queue, EVENT, "depois-da-queda")
        await eventually(lambda: self.finished_tasks() == 1, 30)
        self.assertIn("Banco de dados de volta.", "".join(logs.output))
        worker.stop()
        await asyncio.wait_for(working, 30)
        await self.check_server_log(database)

    def prepare(self) -> None:
        roles = [self.settings(kind) for kind in ROLES]
        provision(self.settings(AdminDatabase), roles)
        command.upgrade(alembic_config(self.settings(MigrationDatabase)), "head")
        # Repetir troca as senhas. Só dá para testar aqui: os papéis valem para o servidor inteiro.
        old = self.settings(ApiDatabase, POSTGRES_API_PASSWORD="senha-ficticia-antiga")
        provision(self.settings(AdminDatabase), [old if kind is ApiDatabase else self.settings(kind) for kind in ROLES])
        provision(self.settings(AdminDatabase), roles)
        with self.assertRaises(psycopg.OperationalError):
            psycopg.connect(**old.connection("senha-antiga"))

    async def check_server_log(self, database: Database) -> None:
        with self.assertRaises(DatabaseFailure):
            async with database.transaction() as session:
                session.add(User(name="Reservada", email="reservada@demo.example"))
                await session.flush()
                session.add(User(name="Reservada", email="reservada@demo.example"))
        log = (await asyncio.to_thread(self.compose, "logs", "postgres")).stdout
        self.assertIn("ready to accept connections", log)  # o log do próprio servidor continua
        self.assertNotRegex(log, "reservada|senha-ficticia|duplicate key")

    def finished_tasks(self) -> int:
        with psycopg.connect(**self.settings(AdminDatabase).connection("conferencia")) as connection:
            return connection.execute("SELECT count(*) FROM task_results").fetchone()[0]

    def check_exposure(self) -> None:
        container = json.loads(self.compose("ps", "--format", "json").stdout)
        self.assertEqual(container["Health"], "healthy")
        self.assertEqual({port["URL"] for port in container["Publishers"] if port["PublishedPort"]}, {"127.0.0.1"})
        refused = self.compose("config", check=False, POSTGRES_PASSWORD="")
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("preencha POSTGRES_PASSWORD", refused.stderr)


if __name__ == "__main__":
    unittest.main()
