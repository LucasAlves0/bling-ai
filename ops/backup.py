"""Backup e restauração do PostgreSQL local: python -m ops.backup --help

A restauração vai sempre para um banco novo e termina com uma conferência. Este programa não
tem como escrever no banco em uso: trocar para o restaurado é uma decisão de quem opera.

Python, e não PowerShell, porque o redirecionamento do PowerShell 5.1 corrompe arquivos binários.
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
from psycopg import sql

from app.config import DatabaseConfigurationError, DatabaseSettings, load_database_settings

DEFAULT_FOLDER = Path("backups")
# O nome mostra que o banco é descartável, e só um banco com esse nome pode ser criado ou apagado aqui.
_RESTORED = re.compile(r"[a-z][a-z0-9_]{0,30}_restore_[a-z0-9_]{1,20}")
_SCHEMAS = ["public", "fila"]


class BackupError(Exception):
    """Falha com uma explicação que pode ser mostrada."""


# --- acesso ao servidor ----------------------------------------------------------------


def connect(settings: DatabaseSettings, database: str | None = None, **options: Any) -> psycopg.Connection:
    try:
        connection = psycopg.connect(**settings.connection("bling-ai-backup", database), **options)
    except psycopg.OperationalError:
        raise BackupError(f"Não foi possível conectar ao banco {database or settings.db}.") from None
    # Ler tudo pode passar dos limites que protegem a API.
    connection.execute("SELECT set_config('statement_timeout', '0', false)")
    connection.execute("SELECT set_config('idle_in_transaction_session_timeout', '0', false)")
    if not connection.autocommit:
        connection.commit()
    return connection


class Server:
    """As ferramentas de backup do próprio contêiner, sempre da mesma versão do servidor."""

    def __init__(self, settings: DatabaseSettings, project: str) -> None:
        docker = shutil.which("docker")
        if docker is None:
            raise BackupError("O Docker não foi encontrado.")
        self._docker, self._settings = docker, settings
        labels = {"com.docker.compose.project": project, "com.docker.compose.service": "postgres"}
        filters = [part for name, value in labels.items() for part in ("--filter", f"label={name}={value}")]
        found = self._run([docker, "ps", "-q", *filters], "Não foi possível consultar o Docker.").stdout.split()
        if len(found) != 1:
            raise BackupError(f"O contêiner do projeto {project} não está em execução.")
        self._container = found[0].decode()
        self._check_same_server()

    @staticmethod
    def _run(command: list[str], failure: str, **options: Any) -> subprocess.CompletedProcess[bytes]:
        try:
            # Sem shell: os argumentos chegam como estão, e nenhum valor vira comando.
            return subprocess.run(command, check=True, stderr=subprocess.PIPE, **{"stdout": subprocess.PIPE, **options})  # noqa: S603
        except subprocess.CalledProcessError as exc:
            # A saída de erro das ferramentas pode citar dados; fica só o código.
            raise BackupError(f"{failure} (código {exc.returncode})") from None

    def tool(self, name: str, *arguments: str, **options: Any) -> subprocess.CompletedProcess[bytes]:
        command = [self._docker, "exec", "-i", self._container, name, "-U", self._settings.user, *arguments]
        return self._run(command, f"O {name} falhou.", **options)

    def _check_same_server(self) -> None:
        """O contêiner e o endereço configurado são o mesmo servidor? Evita copiar o banco de outro projeto."""
        query = "SELECT system_identifier FROM pg_control_system()"
        inside = self.tool("psql", "-d", self._settings.db, "-Atc", query).stdout.decode().strip()
        with connect(self._settings) as connection:
            outside = str(connection.execute(query).fetchone()[0])
        if inside != outside:
            raise BackupError("POSTGRES_PORT aponta para outro servidor, não para o contêiner deste projeto.")


# --- conteúdo -------------------------------------------------------------------------

# Cada consulta devolve (nome, definição). Juntas, descrevem tudo o que a restauração precisa refazer.
# O %% vira %; o %s é a lista de esquemas.
_STRUCTURE = {
    "colunas": """
        SELECT format('%%s.%%s.%%s', table_schema, table_name, column_name),
               concat_ws('|', udt_name, character_maximum_length, is_nullable, column_default, identity_generation)
        FROM information_schema.columns WHERE table_schema = ANY(%s)""",
    "restricoes": """
        SELECT format('%%s.%%s.%%s', n.nspname, r.relname, c.conname), pg_get_constraintdef(c.oid) || c.convalidated
        FROM pg_constraint c JOIN pg_class r ON r.oid = c.conrelid JOIN pg_namespace n ON n.oid = r.relnamespace
        WHERE n.nspname = ANY(%s)""",
    "indices": "SELECT format('%%s.%%s', schemaname, indexname), indexdef FROM pg_indexes WHERE schemaname = ANY(%s)",
    "funcoes": """
        SELECT format('%%s.%%s', n.nspname, p.oid::regprocedure), pg_get_functiondef(p.oid)
        FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE p.prokind = 'f' AND n.nspname = ANY(%s)""",
    "gatilhos": """
        SELECT format('%%s.%%s.%%s', n.nspname, r.relname, t.tgname), pg_get_triggerdef(t.oid)
        FROM pg_trigger t JOIN pg_class r ON r.oid = t.tgrelid JOIN pg_namespace n ON n.oid = r.relnamespace
        WHERE NOT t.tgisinternal AND n.nspname = ANY(%s)""",
    "tipos": """
        SELECT format('%%s.%%s', n.nspname, t.typname), string_agg(e.enumlabel, ',' ORDER BY e.enumsortorder)
        FROM pg_enum e JOIN pg_type t ON t.oid = e.enumtypid JOIN pg_namespace n ON n.oid = t.typnamespace
        WHERE n.nspname = ANY(%s) GROUP BY 1""",
    "sequencias": """
        SELECT format('%%s.%%s', schemaname, sequencename), coalesce(last_value::text, 'nunca usada')
        FROM pg_sequences WHERE schemaname = ANY(%s)""",
}


def describe(connection: psycopg.Connection) -> dict[str, Any]:
    """Retrato do banco em contagens e resumos, sem nenhum dado, para comparar dois bancos."""
    structure = {
        kind: {name: hashlib.sha256(str(value).encode()).hexdigest()[:16] for name, value in rows}
        for kind, query in _STRUCTURE.items()
        for rows in [sorted(connection.execute(query, [_SCHEMAS]).fetchall())]
    }
    tables = connection.execute(
        "SELECT schemaname, tablename FROM pg_tables WHERE schemaname = ANY(%s) ORDER BY 1, 2", [_SCHEMAS]
    ).fetchall()
    content = {}
    for schema, table in tables:
        # Soma dos resumos das linhas: não depende da ordem e não precisa carregar a tabela na memória.
        query = sql.SQL(
            "SELECT count(*), coalesce(sum(('x' || left(md5(t::text), 16))::bit(64)::bigint), 0)::text FROM {} AS t"
        ).format(sql.Identifier(schema, table))
        rows, digest = connection.execute(query).fetchone()
        content[f"{schema}.{table}"] = {"linhas": rows, "resumo": digest}
    return {"tabelas": content, "estrutura": structure}


def differences(expected: dict[str, Any], found: dict[str, Any]) -> list[str]:
    """Nomes do que mudou entre dois retratos; vazio se são iguais."""
    pairs = {"tabelas": (expected["tabelas"], found["tabelas"])}
    pairs |= {kind: (value, found["estrutura"].get(kind, {})) for kind, value in expected["estrutura"].items()}
    return [
        f"{kind}: {name}"
        for kind, (before, after) in pairs.items()
        for name in sorted(before.keys() | after.keys())
        if before.get(name) != after.get(name)
    ]


# --- operações ------------------------------------------------------------------------


def _sha256(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def create(settings: DatabaseSettings, server: Server, folder: Path) -> Path:
    """Grava o backup e, ao lado, o retrato do mesmo instante."""
    folder.mkdir(parents=True, exist_ok=True)
    now = datetime.now(UTC)
    path = folder / f"{settings.db}_{now:%Y%m%dT%H%M%S}.dump"
    partial = path.with_suffix(".parcial")
    try:
        with connect(settings) as connection:
            connection.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            connection.read_only = True
            # O pg_dump e o retrato leem a mesma fotografia, mesmo que alguém grave enquanto isso.
            snapshot = connection.execute("SELECT pg_export_snapshot()").fetchone()[0]
            with partial.open("xb") as file:
                server.tool("pg_dump", "-d", settings.db, "-Fc", f"--snapshot={snapshot}", stdout=file)
            content = describe(connection)
            version = connection.info.server_version
        manifest = {
            "formato": 1,
            "criado_em": now.isoformat(timespec="seconds"),
            "banco": settings.db,
            "versao_do_servidor": version,
            "sha256": _sha256(partial),
            "conteudo": content,
        }
        path.with_suffix(".json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        partial.replace(path)  # só um backup completo ganha o nome final
    finally:
        partial.unlink(missing_ok=True)
    return path


def _read_manifest(path: Path) -> dict[str, Any]:
    try:
        manifest = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
        intact = manifest["formato"] == 1 and manifest["sha256"] == _sha256(path)
    except (OSError, ValueError, KeyError, TypeError):
        raise BackupError("O backup ou o arquivo .json que o acompanha está ausente ou ilegível.") from None
    if not intact:
        raise BackupError("O arquivo de backup foi alterado ou está incompleto.")
    return manifest


def _check_disposable(settings: DatabaseSettings, name: str) -> None:
    if not _RESTORED.fullmatch(name) or name == settings.db:
        raise BackupError("Só bancos com nome no formato nome_restore_sufixo, e que não estejam em uso, são aceitos.")


def restore(settings: DatabaseSettings, server: Server, path: Path, target: str | None = None) -> tuple[str, list[str]]:
    """Restaura em um banco novo e devolve o nome dele e as diferenças em relação ao original."""
    target = target or f"bling_ai_restore_{datetime.now(UTC):%Y%m%d%H%M%S}"
    _check_disposable(settings, target)
    manifest = _read_manifest(path)
    with connect(settings, autocommit=True) as connection:
        try:
            connection.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(target)))
        except psycopg.errors.DuplicateDatabase:
            raise BackupError(f"O banco {target} já existe. Nada foi alterado.") from None
    with path.open("rb") as file:
        # Tudo ou nada: um erro no meio não deixa um banco que parece pronto.
        server.tool("pg_restore", "-d", target, "--single-transaction", "--exit-on-error", "--no-owner", stdin=file)
    with connect(settings, target) as connection:
        connection.execute("ANALYZE")
        return target, differences(manifest["conteudo"], describe(connection))


def discard(settings: DatabaseSettings, name: str) -> None:
    _check_disposable(settings, name)
    with connect(settings, autocommit=True) as connection:
        try:
            connection.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))
        except psycopg.errors.InvalidCatalogName:
            raise BackupError(f"O banco {name} não existe.") from None
        except psycopg.errors.ObjectInUse:
            raise BackupError(f"O banco {name} está em uso.") from None


# --- linha de comando -----------------------------------------------------------------


def main(arguments: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m ops.backup", description="Backup do PostgreSQL local.")
    parser.add_argument(
        "--project", default=os.environ.get("COMPOSE_PROJECT_NAME", "bling-ai"), help="projeto do Compose"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    creating = commands.add_parser("create", help="gera um backup")
    creating.add_argument("--folder", type=Path, default=DEFAULT_FOLDER)
    restoring = commands.add_parser("restore", help="restaura em um banco novo e confere")
    restoring.add_argument("file", type=Path)
    restoring.add_argument("--into", help="nome do banco novo, no formato nome_restore_sufixo")
    discarding = commands.add_parser("discard", help="apaga um banco restaurado")
    discarding.add_argument("database")
    options = parser.parse_args(arguments)
    try:
        settings = load_database_settings()
        if settings is None:
            raise BackupError("Preencha POSTGRES_PASSWORD no .env.")
        if options.command == "discard":
            discard(settings, options.database)
            print(f"Banco {options.database} apagado.")
            return
        server = Server(settings, options.project)
        if options.command == "create":
            path = create(settings, server, options.folder)
            print(f"Backup gravado em {path} ({path.stat().st_size} bytes). Ele contém os dados do banco: proteja-o.")
            return
        target, changed = restore(settings, server, options.file, options.into)
    except (BackupError, DatabaseConfigurationError) as exc:
        raise SystemExit(str(exc)) from None
    if changed:
        raise SystemExit(f"O banco {target} foi restaurado, mas difere do original em:\n  " + "\n  ".join(changed))
    print(f"Restaurado em {target}. Registros, relacionamentos e estrutura são iguais aos do backup.")


if __name__ == "__main__":
    main()
