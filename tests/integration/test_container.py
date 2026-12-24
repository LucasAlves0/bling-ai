"""O compose.yaml real, em um projeto descartável: exposição, persistência, queda e volta do banco."""

import asyncio
import contextlib
import copy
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
from app_support import BASE, app
from support import PROJECT, ROOT, VARIABLES, alembic_config, checked_server, eventually, test_settings

from app.config import AdminDatabase, ApiDatabase, MigrationDatabase, WorkerDatabase
from app.database import engine
from app.database.engine import Database
from app.database.errors import DatabaseFailure, DatabaseUnavailable
from app.database.models import User
from app.database.seed import seed
from app.http_security import SESSION_COOKIE
from app.jobs.demo import EVENT, register_demo_tasks
from app.jobs.queue import create_queue, enqueue
from app.jobs.worker import Worker, WorkerOptions
from ops.provision import ROLES, provision
from ops.server import OpsError, Server


class ContainerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        # Nome sorteado: os comandos abaixo, inclusive o que apaga o volume, só alcançam este projeto.
        self.project = f"bling-ai-descartavel-{uuid.uuid4().hex[:8]}"
        with contextlib.ExitStack() as stack:  # abertas juntas, para o sistema não sortear a mesma duas vezes
            servers = [stack.enter_context(socket.socket()) for _ in range(3)]
            for server in servers:
                server.bind(("127.0.0.1", 0))
            self.port, *self.mail_ports = (server.getsockname()[1] for server in servers)
        self.addCleanup(self.compose, "down", "--volumes")
        self.compose("up", "--wait", "--wait-timeout", "90")

    def settings(self, kind, **changes):
        return test_settings(kind, port=self.port, **changes)

    def compose(self, *arguments: str, check: bool = True, **variables: str) -> subprocess.CompletedProcess:
        inherited = {
            k: v for k, v in os.environ.items() if not k.upper().startswith(("POSTGRES_", "MAIL_", "COMPOSE_"))
        }
        ports = dict(zip(("POSTGRES_PORT", "MAIL_PORT", "MAIL_UI_PORT"), (self.port, *self.mail_ports), strict=True))
        values = {**VARIABLES, **{name: str(port) for name, port in ports.items()}, **variables}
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
        # Dados de demonstração são criados pela dona das tabelas; a API não cria empresas nem pessoas.
        database = Database(self.settings(MigrationDatabase))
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
                cookie = {"cookie": f"{SESSION_COOKIE}={'x' * 43}"}  # um código bem formado, que não existe
                async with httpx.AsyncClient(transport=transport, base_url=BASE, headers=cookie) as http:

                    async def statuses() -> tuple[int, int, int]:
                        paths = "/health", "/ready", "/sessao"
                        return tuple([(await http.get(path)).status_code for path in paths])

                    # 401 é uma resposta do banco: ele procurou a sessão. Sem ele, 503, e não "você saiu".
                    self.assertEqual(await statuses(), (200, 200, 401))
                    await asyncio.to_thread(self.compose, "stop")
                    self.assertEqual(await statuses(), (200, 503, 503))
                    with self.assertRaises(DatabaseUnavailable):
                        async with database.transaction() as session:
                            await seed(session)
                    # A frase inteira: "Conexão com a fila perdida: indisponível" vem antes, e religar o banco
                    # nesse intervalo faria o worker nem perceber a falta dele.
                    await eventually(lambda: "Banco de dados indisponível." in "".join(logs.output), 40)
                    self.assertFalse(working.done())

                    # Remove o contêiner e o cria de novo; só o volume continua.
                    await asyncio.to_thread(self.compose, "down")
                    await asyncio.to_thread(self.compose, "up", "--wait", "--wait-timeout", "90")
                    self.assertEqual(await statuses(), (200, 200, 401))

        async with database.transaction() as session:
            self.assertEqual(await seed(session), 0)  # os registros continuam lá
        api = Database(self.settings(ApiDatabase))
        self.addAsyncCleanup(api.close)
        async with api.transaction() as session:
            await enqueue(session, queue, EVENT, "depois-da-queda")
        await eventually(lambda: self.finished_tasks() == 1, 30)
        self.assertIn("Banco de dados de volta.", "".join(logs.output))
        worker.stop()
        await asyncio.wait_for(working, 30)
        await self.check_server_log(database)

    def prepare(self) -> None:
        roles = [self.settings(kind) for kind in ROLES]
        self.check_other_project_is_untouched(roles)
        server = Server(self.settings(AdminDatabase), self.project)
        provision(server, roles)
        command.upgrade(alembic_config(self.settings(MigrationDatabase)), "head")
        # Repetir troca as senhas. Só dá para testar aqui: os papéis valem para o servidor inteiro.
        old = self.settings(ApiDatabase, POSTGRES_API_PASSWORD="senha-ficticia-antiga")
        provision(server, [old if kind is ApiDatabase else self.settings(kind) for kind in ROLES])
        provision(server, roles)
        with self.assertRaises(psycopg.OperationalError):
            psycopg.connect(**old.connection("senha-antiga"))

    def check_other_project_is_untouched(self, roles: list) -> None:
        """Dois servidores de verdade, com as mesmas senhas: só a identidade os separa."""
        elsewhere = self.settings(AdminDatabase)
        with self.assertRaisesRegex(OpsError, "outro servidor"):
            Server(elsewhere, PROJECT)
        # A porta muda de dono depois da conferência: a conexão que altera confere de novo.
        server = copy.copy(checked_server(AdminDatabase))
        server.settings = elsewhere
        with self.assertRaisesRegex(OpsError, "outro servidor"):
            provision(server, roles)
        with psycopg.connect(**elsewhere.connection("conferencia")) as connection:
            found = connection.execute("SELECT rolname FROM pg_roles WHERE rolname LIKE 'bling\\_ai\\_%'").fetchall()
        self.assertEqual(found, [(elsewhere.user,)])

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
        containers = [json.loads(line) for line in self.compose("ps", "--format", "json").stdout.splitlines()]
        self.assertEqual({container["Service"] for container in containers}, {"postgres", "mail"})
        for container in containers:
            with self.subTest(service=container["Service"]):
                self.assertEqual(container["Health"], "healthy")
                published = {port["URL"] for port in container["Publishers"] if port["PublishedPort"]}
                self.assertEqual(published, {"127.0.0.1"})
        refused = self.compose("config", check=False, POSTGRES_PASSWORD="")
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("preencha POSTGRES_PASSWORD", refused.stderr)


if __name__ == "__main__":
    unittest.main()
