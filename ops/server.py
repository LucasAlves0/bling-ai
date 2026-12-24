"""O servidor local deste projeto, conferido antes de qualquer operação administrativa.

O endereço do .env não prova nada: na mesma porta pode estar o PostgreSQL de outro projeto. A prova
é a identidade que cada servidor recebe ao ser criado, comparada com a do contêiner do projeto.
"""

import argparse
import os
import shutil
import subprocess
from typing import Any

import psycopg

from app.config import ApiDatabase, DatabaseSettings

_IDENTITY = "SELECT system_identifier FROM pg_control_system()"


class OpsError(Exception):
    """Falha com uma explicação que pode ser mostrada."""


def add_project_option(parser: argparse.ArgumentParser) -> None:
    project = os.environ.get("COMPOSE_PROJECT_NAME", "bling-ai")
    parser.add_argument("--project", default=project, help="projeto do Compose")


def is_quarantined(connection: psycopg.Connection) -> bool:
    """Um banco restaurado nasce fechado para a API, e só `ops.quarantine release` o abre.

    A pergunta é ao próprio PostgreSQL, que recusa a conexão: não depende de um aviso que alguém possa esquecer de
    ler. Sem o papel da API, o servidor ainda não foi preparado, e não há o que proteger.
    """
    closed = connection.execute(
        "SELECT NOT has_database_privilege(oid, current_database(), 'CONNECT') FROM pg_roles WHERE rolname = %s",
        [ApiDatabase.role],
    ).fetchone()
    return bool(closed and closed[0])


def refuse_quarantined(connection: psycopg.Connection) -> None:
    if is_quarantined(connection):
        raise OpsError(
            f"O banco {connection.info.dbname} foi restaurado de um backup e está em quarentena. "
            "Reveja os acessos com: python -m ops.quarantine review"
        )


def connect(settings: DatabaseSettings, database: str | None = None, **options: Any) -> psycopg.Connection:
    try:
        connection = psycopg.connect(**settings.connection("bling-ai-ops", database), **options)
    except psycopg.OperationalError:
        raise OpsError(f"Não foi possível conectar ao banco {database or settings.db}.") from None
    # Ler tudo pode passar dos limites que protegem a API.
    connection.execute("SELECT set_config('statement_timeout', '0', false)")
    connection.execute("SELECT set_config('idle_in_transaction_session_timeout', '0', false)")
    # Uma leitura filtrada por empresa vira erro, em vez de devolver só uma parte das linhas.
    connection.execute("SELECT set_config('row_security', 'off', false)")
    if not connection.autocommit:
        connection.commit()
    return connection


class Server:
    """O contêiner deste projeto, já conferido. Toda operação exige um, então nenhuma pula a conferência.

    As ferramentas são as do próprio contêiner, sempre da mesma versão do servidor.
    """

    def __init__(self, settings: DatabaseSettings, project: str) -> None:
        if not settings.is_local:
            raise OpsError("Esta ferramenta só opera o banco local de desenvolvimento, nunca o de produção.")
        docker = shutil.which("docker")
        if docker is None:
            raise OpsError("O Docker não foi encontrado.")
        self._docker, self.settings = docker, settings
        labels = {"com.docker.compose.project": project, "com.docker.compose.service": "postgres"}
        filters = [part for name, value in labels.items() for part in ("--filter", f"label={name}={value}")]
        found = self._run([docker, "ps", "-q", *filters], "Não foi possível consultar o Docker.").stdout.split()
        if len(found) != 1:
            raise OpsError(f"O contêiner do projeto {project} não está em execução.")
        self._container = found[0].decode()
        self.identifier = self._check_same_server()

    @staticmethod
    def _run(command: list[str], failure: str, **options: Any) -> subprocess.CompletedProcess[bytes]:
        try:
            # Sem shell: os argumentos chegam como estão, e nenhum valor vira comando.
            return subprocess.run(command, check=True, stderr=subprocess.PIPE, **{"stdout": subprocess.PIPE, **options})  # noqa: S603
        except subprocess.CalledProcessError as exc:
            # A saída de erro das ferramentas pode citar dados; fica só o código.
            raise OpsError(f"{failure} (código {exc.returncode})") from None

    def tool(self, name: str, *arguments: str, **options: Any) -> subprocess.CompletedProcess[bytes]:
        command = [self._docker, "exec", "-i", self._container, name, "-U", self.settings.username, *arguments]
        return self._run(command, f"O {name} falhou.", **options)

    def _check_same_server(self) -> str:
        """O contêiner e o endereço configurado são o mesmo servidor? Evita operar o banco de outro projeto."""
        inside = self.tool("psql", "-d", self.settings.db, "-Atc", _IDENTITY).stdout.decode().strip()
        with connect(self.settings) as connection:
            self.confirm(connection, inside)
        return inside

    def confirm(self, connection: psycopg.Connection, identifier: str | None = None) -> None:
        """Repete a pergunta na conexão que vai alterar algo: entre as duas, a porta pode ter mudado de dono."""
        if str(connection.execute(_IDENTITY).fetchone()[0]) != (identifier or self.identifier):
            raise OpsError("POSTGRES_PORT aponta para outro servidor, não para o contêiner deste projeto.")
