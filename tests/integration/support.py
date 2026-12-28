"""Base dos testes com PostgreSQL real.

Proteções: a configuração vem só de banco.env, nunca do ambiente nem do .env; o nome do banco é
conferido; e cada classe cria e apaga o próprio banco, com um prefixo que nenhum outro usa.

O código testado usa o papel que teria em uso. O administrador só prepara e confere.
"""

import asyncio
import atexit
import copy
import os
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from collections.abc import Callable
from functools import cache
from pathlib import Path
from unittest.mock import patch

import psycopg
from alembic import command
from alembic.config import Config
from dotenv import dotenv_values
from psycopg import sql

ROOT = Path(__file__).parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from isolation import block_external_access  # noqa: E402

from app.config import AdminDatabase, ApiDatabase, DatabaseSettings, MigrationDatabase  # noqa: E402
from app.database import engine  # noqa: E402
from app.database.engine import Database  # noqa: E402
from ops.provision import ROLES, provision, provision_database  # noqa: E402
from ops.server import Server  # noqa: E402

block_external_access()
if sys.platform == "win32":
    # Só neste processo de testes: o unittest do Python 3.12 não deixa escolher o loop de outro modo.
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

ENV_FILE = Path(__file__).with_name("banco.env")
VARIABLES = dotenv_values(ENV_FILE)
PROJECT = "bling-ai-test"
_PREFIX = "bling_ai_test_"


def test_settings[T: DatabaseSettings](kind: type[T], database: str | None = None, **changes) -> T:
    # Todos os campos explícitos: valores passados aqui vencem as variáveis de ambiente.
    values = {
        "APP_ENV": "test",
        "host": VARIABLES["POSTGRES_HOST"],
        "port": VARIABLES["POSTGRES_PORT"],
        "db": database or VARIABLES["POSTGRES_DB"],
        "user": VARIABLES["POSTGRES_USER"],
        kind.credential_variable: VARIABLES[kind.credential_variable],
        "sslmode": "prefer",
        "pool_size": 5,
        **changes,
    }
    settings = kind(_env_file=None, **values)
    if settings.host != "127.0.0.1" or not settings.db.startswith("bling_ai_test"):
        raise RuntimeError("Os testes de integração só usam o banco descartável de banco.env.")
    return settings


def admin(statement: str, *names: str) -> None:
    if not all(name.startswith(_PREFIX) for name in names):
        raise RuntimeError("Os testes só criam e apagam bancos com o próprio prefixo.")
    try:
        connection = psycopg.connect(**test_settings(AdminDatabase).connection("testes"), autocommit=True)
    except psycopg.OperationalError:
        raise RuntimeError("O PostgreSQL de testes não respondeu. Veja docs/TESTING.md.") from None
    with connection:
        connection.execute(sql.SQL(statement).format(*map(sql.Identifier, names)))


def database_names() -> set[str]:
    with psycopg.connect(**test_settings(AdminDatabase).connection("testes")) as connection:
        return {name for (name,) in connection.execute("SELECT datname FROM pg_database")}


def create_database(name: str, source: str | None = None) -> None:
    """Como fica depois de `ops.provision`. O acesso ao banco não vem com o modelo, então é refeito."""
    if source:
        admin("CREATE DATABASE {} TEMPLATE {}", name, source)
    else:
        admin("CREATE DATABASE {}", name)
    with psycopg.connect(**test_settings(AdminDatabase, name).connection("testes")) as connection:
        provision_database(connection)


@cache
def provision_test_roles() -> None:
    provision(checked_server(AdminDatabase), [test_settings(kind) for kind in ROLES])


@cache
def checked_server(kind: type[DatabaseSettings]) -> Server:
    """A conferência do contêiner é lenta e igual para todos: uma por papel e por processo."""
    return Server(test_settings(kind), PROJECT)


def alembic_config(settings: MigrationDatabase, *extra_versions: Path) -> Config:
    config = Config(toml_file=ROOT / "pyproject.toml")
    config.attributes["settings"] = settings
    if extra_versions:
        config.set_main_option("path_separator", "newline")
        folders = [ROOT / "app/database/migrations/versions", *extra_versions]
        config.set_main_option("version_locations", "\n".join(map(str, folders)))
    return config


@cache
def template() -> str:
    """Um banco migrado por execução; os demais são cópias dele, o que leva milissegundos.

    `tests/parallel.py` cria um só para todos os processos: aplicar as migrações leva mais que muitos testes.
    """
    if ready := os.environ.get("TEST_TEMPLATE"):
        return ready
    name = f"{_PREFIX}modelo_{uuid.uuid4().hex[:8]}"
    provision_test_roles()
    create_database(name)
    atexit.register(admin, "DROP DATABASE IF EXISTS {} WITH (FORCE)", name)
    command.upgrade(alembic_config(test_settings(MigrationDatabase, name)), "head")
    return name


class DatabaseTestCase(unittest.IsolatedAsyncioTestCase):
    """Um banco novo, já migrado, por teste."""

    migrated = True
    # Em uso, quem espera 5 s por uma conexão recebe 503. Aqui, isso transformaria uma máquina ocupada em um defeito que
    # não existe. Os testes que são sobre esse prazo o escolhem.
    pool_seconds = 60

    def setUp(self) -> None:
        self.name = f"{_PREFIX}{uuid.uuid4().hex[:12]}"
        self.addCleanup(admin, "DROP DATABASE IF EXISTS {} WITH (FORCE)", self.name)
        provision_test_roles()
        create_database(self.name, template() if self.migrated else None)

    def settings[T: DatabaseSettings](self, kind: type[T], **changes) -> T:
        return test_settings(kind, self.name, **changes)

    def server(self, kind: type[DatabaseSettings] = AdminDatabase) -> Server:
        """O servidor já conferido, apontado para o banco deste teste."""
        server = copy.copy(checked_server(kind))
        server.settings = self.settings(kind)
        return server

    def open(self, kind: type[DatabaseSettings] = ApiDatabase, **changes) -> Database:
        with patch.object(engine, "POOL_TIMEOUT_SECONDS", self.pool_seconds):
            database = Database(self.settings(kind, **changes))
        self.addAsyncCleanup(database.close)
        self.addAsyncCleanup(self._end_tasks)  # antes de fechar: a última registrada roda primeiro
        return database

    @staticmethod
    async def _end_tasks() -> None:
        """Um `gather` que falha deixa as outras tarefas vivas, com transações abertas que impedem apagar o banco."""
        left = asyncio.all_tasks() - {asyncio.current_task()}
        for task in left:
            task.cancel()
        await asyncio.gather(*left, return_exceptions=True)

    def query(self, statement: str, *parameters) -> list[tuple]:
        """Confere pelo lado de fora, sem passar pelo código testado."""
        with psycopg.connect(**self.settings(AdminDatabase).connection("conferencia"), autocommit=True) as connection:
            cursor = connection.execute(statement, parameters)
            return cursor.fetchall() if cursor.description else []

    def value(self, statement: str, *parameters):
        return self.query(statement, *parameters)[0][0]

    def waiting(self) -> int:
        """Quantos esperam uma trava, só neste banco: outros testes rodam no mesmo servidor."""
        return self.value(
            "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
        )


async def eventually(condition: Callable[[], object], seconds: float = 60) -> None:
    """Espera uma condição, em vez de dormir um tempo fixo que falharia em uma máquina lenta.

    O limite só existe para um teste quebrado não travar: não mede desempenho. Com oito processos de teste ao mesmo
    tempo, 5 segundos de trabalho já levaram 21.
    """
    limit = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > limit:
            raise AssertionError("A condição esperada não aconteceu a tempo.")
        await asyncio.sleep(0.05)


class ProcessTestCase(DatabaseTestCase):
    """Executa os comandos como o usuário, em uma pasta vazia para nenhum .env ser carregado."""

    def setUp(self) -> None:
        super().setUp()
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        inherited = {
            k: v
            for k, v in os.environ.items()
            if not k.upper().startswith(("POSTGRES_", "OPENAI_", "BLING_", "ACCESS_", "MAIL_", "APP_ENV"))
        }
        self.environment = inherited | {
            **VARIABLES,
            "POSTGRES_DB": self.name,
            "APP_ENV": "test",
            "PYTHONPATH": str(ROOT),
            "PYTHONUTF8": "1",
            "PYTHONUNBUFFERED": "1",
        }

    def run_command(self, *arguments: str, success: bool = True) -> str:
        result = subprocess.run(  # noqa: S603
            [sys.executable, "-m", *arguments],
            cwd=self.folder,
            env=self.environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
            timeout=60,
        )
        self.assertEqual(result.returncode == 0, success, result.stdout)
        return result.stdout

    def start(self, *arguments: str) -> tuple[subprocess.Popen, Callable[[], str]]:
        log = self.folder / f"{uuid.uuid4().hex}.log"
        # Grupo próprio no Windows: o Ctrl+Break do teste não pode atingir o processo dos testes.
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0
        with log.open("wb") as output:
            process = subprocess.Popen(  # noqa: S603
                [sys.executable, "-m", *arguments],
                cwd=self.folder,
                env=self.environment,
                stdout=output,
                stderr=subprocess.STDOUT,
                creationflags=flags,
            )
        self.addCleanup(self.kill, process)
        return process, lambda: log.read_text(encoding="utf-8", errors="replace")

    @staticmethod
    def kill(process: subprocess.Popen) -> None:
        if process.poll() is None:
            process.kill()
        process.wait(10)
