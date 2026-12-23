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
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
from psycopg import sql

from app.config import (
    AdminDatabase,
    BackupDatabase,
    DatabaseConfigurationError,
    DatabaseSettings,
    require_database_settings,
)
from app.database.errors import translate
from ops.provision import provision_database

DEFAULT_FOLDER = Path("backups")
DUMP, MANIFEST = "banco.dump", "manifesto.json"
_FORMAT = 2
# O nome avisa quem lê que o banco é uma cópia. Ele não prova nada: a prova é a marca de procedência.
_RESTORED = re.compile(r"[a-z][a-z0-9_]{0,30}_restore_[a-z0-9_]{1,20}")
_SCHEMAS = ["public", "fila"]
_MIGRATION_LOCK = 7_303_001  # o mesmo de app/database/migrations/env.py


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
    """O contêiner deste projeto, já conferido. Toda operação exige um, então nenhuma pula a conferência.

    As ferramentas são as do próprio contêiner, sempre da mesma versão do servidor.
    """

    def __init__(self, settings: DatabaseSettings, project: str) -> None:
        if not settings.is_local:
            raise BackupError("Esta ferramenta só opera o banco local de desenvolvimento, nunca o de produção.")
        docker = shutil.which("docker")
        if docker is None:
            raise BackupError("O Docker não foi encontrado.")
        self._docker, self.settings = docker, settings
        labels = {"com.docker.compose.project": project, "com.docker.compose.service": "postgres"}
        filters = [part for name, value in labels.items() for part in ("--filter", f"label={name}={value}")]
        found = self._run([docker, "ps", "-q", *filters], "Não foi possível consultar o Docker.").stdout.split()
        if len(found) != 1:
            raise BackupError(f"O contêiner do projeto {project} não está em execução.")
        self._container = found[0].decode()
        self.identifier = self._check_same_server()

    @staticmethod
    def _run(command: list[str], failure: str, **options: Any) -> subprocess.CompletedProcess[bytes]:
        try:
            # Sem shell: os argumentos chegam como estão, e nenhum valor vira comando.
            return subprocess.run(command, check=True, stderr=subprocess.PIPE, **{"stdout": subprocess.PIPE, **options})  # noqa: S603
        except subprocess.CalledProcessError as exc:
            # A saída de erro das ferramentas pode citar dados; fica só o código.
            raise BackupError(f"{failure} (código {exc.returncode})") from None

    def tool(self, name: str, *arguments: str, **options: Any) -> subprocess.CompletedProcess[bytes]:
        command = [self._docker, "exec", "-i", self._container, name, "-U", self.settings.username, *arguments]
        return self._run(command, f"O {name} falhou.", **options)

    def _check_same_server(self) -> str:
        """O contêiner e o endereço configurado são o mesmo servidor? Evita operar o banco de outro projeto."""
        query = "SELECT system_identifier FROM pg_control_system()"
        inside = self.tool("psql", "-d", self.settings.db, "-Atc", query).stdout.decode().strip()
        with connect(self.settings) as connection:
            outside = str(connection.execute(query).fetchone()[0])
        if inside != outside:
            raise BackupError("POSTGRES_PORT aponta para outro servidor, não para o contêiner deste projeto.")
        return outside


# --- conteúdo -------------------------------------------------------------------------

# Cada consulta devolve (nome, definição). Juntas, descrevem tudo o que a restauração precisa refazer.
# Direto do catálogo: as visões de information_schema escondem o que não pertence a quem consulta.
# O %% vira %; o %s é a lista de esquemas.
_STRUCTURE = {
    "colunas": """
        SELECT format('%%s.%%s.%%s', n.nspname, r.relname, a.attname),
               concat_ws('|', format_type(a.atttypid, a.atttypmod), a.attnotnull, a.attidentity,
                         pg_get_expr(d.adbin, d.adrelid))
        FROM pg_attribute a JOIN pg_class r ON r.oid = a.attrelid JOIN pg_namespace n ON n.oid = r.relnamespace
        LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
        WHERE r.relkind IN ('r', 'p') AND a.attnum > 0 AND NOT a.attisdropped AND n.nspname = ANY(%s)""",
    "restricoes": """
        SELECT format('%%s.%%s.%%s', n.nspname, r.relname, c.conname), pg_get_constraintdef(c.oid) || c.convalidated
        FROM pg_constraint c JOIN pg_class r ON r.oid = c.conrelid JOIN pg_namespace n ON n.oid = r.relnamespace
        WHERE n.nspname = ANY(%s)""",
    "indices": "SELECT format('%%s.%%s', schemaname, indexname), indexdef FROM pg_indexes WHERE schemaname = ANY(%s)",
    "funcoes": """
        SELECT format('%%s.%%s', n.nspname, p.oid::regprocedure),
               concat_ws('|', pg_get_functiondef(p.oid), p.proowner::regrole, p.proacl::text)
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
    # A definição é transacional e precisa ser igual. A posição não é: ver _sequence_positions.
    "sequencias": """
        SELECT format('%%s.%%s', n.nspname, r.relname),
               concat_ws('|', s.seqtypid::regtype, s.seqstart, s.seqincrement, s.seqmin, s.seqmax, s.seqcache,
                         s.seqcycle, (SELECT format('%%s.%%s', d.refobjid::regclass, d.refobjsubid) FROM pg_depend d
                                      WHERE d.classid = 'pg_class'::regclass AND d.objid = r.oid
                                        AND d.deptype IN ('a', 'i') AND d.refobjsubid > 0))
        FROM pg_sequence s JOIN pg_class r ON r.oid = s.seqrelid JOIN pg_namespace n ON n.oid = r.relnamespace
        WHERE n.nspname = ANY(%s)""",
    "donos_e_permissoes": """
        SELECT format('%%s.%%s', n.nspname, r.relname),
               concat_ws('|', r.relowner::regrole, (SELECT string_agg(item::text, ',' ORDER BY item::text)
                                                    FROM unnest(r.relacl) AS item),
                         (SELECT string_agg(format('%%s:%%s', a.attname, item), ',' ORDER BY a.attname, item::text)
                          FROM pg_attribute a, unnest(a.attacl) AS item WHERE a.attrelid = r.oid))
        FROM pg_class r JOIN pg_namespace n ON n.oid = r.relnamespace
        WHERE r.relkind IN ('r', 'p', 'S') AND n.nspname = ANY(%s)""",
    "esquemas": """
        SELECT nspname, concat_ws('|', nspowner::regrole, (SELECT string_agg(item::text, ',' ORDER BY item::text)
                                                           FROM unnest(nspacl) AS item))
        FROM pg_namespace WHERE nspname = ANY(%s)""",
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


# --- sequências -----------------------------------------------------------------------


def _sequence_positions(connection: psycopg.Connection) -> dict[str, int]:
    """Último número entregue por sequência. Não obedece à fotografia: `nextval` vale na hora para todos."""
    sequences = connection.execute(
        "SELECT schemaname, sequencename, increment_by FROM pg_sequences WHERE schemaname = ANY(%s) ORDER BY 1, 2",
        [_SCHEMAS],
    ).fetchall()
    positions = {}
    for schema, name, step in sequences:
        query = sql.SQL("SELECT last_value, is_called FROM {}").format(sql.Identifier(schema, name))
        value, called = connection.execute(query).fetchone()
        positions[f"{schema}.{name}"] = value if called else value - step
    return positions


def _sequence_problems(limits: dict[str, list[int]], connection: psycopg.Connection) -> list[str]:
    """Duas perguntas que não dependem de o banco estar parado durante o backup.

    1. A posição restaurada está entre a de antes e a de depois do pg_dump?
    2. O próximo número está além de todos os que já existem na tabela?
    """
    problems = []
    for name, position in _sequence_positions(connection).items():
        low, high = limits.get(name, [position, position])
        if not low <= position <= high:
            problems.append(f"sequencias: {name} fora do intervalo observado no backup")
    owned = connection.execute(
        "SELECT format('%%s.%%s', n.nspname, s.relname), tn.nspname, t.relname, a.attname "
        "FROM pg_depend d JOIN pg_class s ON s.oid = d.objid AND s.relkind = 'S' "
        "JOIN pg_namespace n ON n.oid = s.relnamespace "
        "JOIN pg_class t ON t.oid = d.refobjid JOIN pg_namespace tn ON tn.oid = t.relnamespace "
        "JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = d.refobjsubid "
        "WHERE d.classid = 'pg_class'::regclass AND d.deptype IN ('a', 'i') AND n.nspname = ANY(%s) ORDER BY 1",
        [_SCHEMAS],
    ).fetchall()
    positions = _sequence_positions(connection)
    for name, schema, table, column in owned:
        query = sql.SQL("SELECT max({}) FROM {}").format(sql.Identifier(column), sql.Identifier(schema, table))
        highest = connection.execute(query).fetchone()[0]
        if highest is not None and positions[name] < highest:
            problems.append(f"sequencias: {name} repetiria números já usados em {schema}.{table}")
    return problems


# --- backup ---------------------------------------------------------------------------


def _sha256(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def _write_durably(path: Path, content: str) -> None:
    with path.open("x", encoding="utf-8") as file:
        file.write(content)
        file.flush()
        os.fsync(file.fileno())


@contextmanager
def _staging(folder: Path) -> Iterator[Path]:
    """Pasta só desta execução. O nome sorteado garante que a limpeza não alcança a de outra."""
    path = folder / f".parcial-{uuid.uuid4().hex}"
    path.mkdir(parents=True)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)  # já não existe se foi publicada


def create(server: Server, folder: Path) -> Path:
    """Grava os dados e o retrato do mesmo instante, em uma pasta que só aparece quando está completa."""
    settings = server.settings
    now = datetime.now(UTC)
    # A parte sorteada separa backups do mesmo segundo.
    final = folder / f"{settings.db}_{now:%Y%m%dT%H%M%S}_{uuid.uuid4().hex[:12]}"
    with _staging(folder) as staging, connect(settings, autocommit=True) as live, connect(settings) as frozen:
        # Compartilhada: vários backups convivem, mas nenhum com uma migração, que pede a trava só para si.
        if not live.execute("SELECT pg_try_advisory_lock_shared(%s)", [_MIGRATION_LOCK]).fetchone()[0]:
            raise BackupError("Há uma migração em andamento. Espere terminar e repita.")
        frozen.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        frozen.read_only = True
        # O pg_dump e o retrato leem a mesma fotografia, mesmo que alguém grave enquanto isso.
        snapshot = frozen.execute("SELECT pg_export_snapshot()").fetchone()[0]
        before = _sequence_positions(live)
        dump = staging / DUMP
        with dump.open("xb") as file:
            server.tool("pg_dump", "-d", settings.db, "-Fc", f"--snapshot={snapshot}", stdout=file)
            os.fsync(file.fileno())
        after = _sequence_positions(live)
        if any(after.get(name, position) < position for name, position in before.items()):
            raise BackupError("Uma sequência foi reiniciada durante o backup. Repita a operação.")
        manifest = {
            "formato": _FORMAT,
            "criado_em": now.isoformat(timespec="seconds"),
            "banco": settings.db,
            "versao_do_servidor": frozen.info.server_version,
            "sha256": _sha256(dump),
            "conteudo": describe(frozen),
            "sequencias": {name: [position, after.get(name, position)] for name, position in before.items()},
        }
        _write_durably(staging / MANIFEST, json.dumps(manifest, indent=2))
        # Uma só operação do sistema de arquivos: ou os dois arquivos aparecem, ou nenhum. Um backup
        # que já exista faz a operação falhar; ele nunca é sobrescrito.
        staging.rename(final)
    return final


def _read_manifest(path: Path) -> dict[str, Any]:
    try:
        manifest = json.loads((path / MANIFEST).read_text(encoding="utf-8"))
        intact = manifest["formato"] == _FORMAT and manifest["sha256"] == _sha256(path / DUMP)
    except (OSError, ValueError, KeyError, TypeError):
        raise BackupError(f"Informe a pasta de um backup, com {DUMP} e {MANIFEST}.") from None
    if not intact:
        raise BackupError("O backup foi alterado, está incompleto ou é de outra versão desta ferramenta.")
    return manifest


# --- restauração e procedência ----------------------------------------------------------


def _check_name(settings: DatabaseSettings, name: str) -> None:
    if not _RESTORED.fullmatch(name) or name == settings.db:
        raise BackupError("Só bancos com nome no formato nome_restore_sufixo, e que não estejam em uso, são aceitos.")


def _oid(connection: psycopg.Connection, name: str) -> int | None:
    row = connection.execute("SELECT oid::bigint FROM pg_database WHERE datname = %s", [name]).fetchone()
    return row[0] if row else None


def _fingerprint(connection: psycopg.Connection) -> str:
    content = [describe(connection), _sequence_positions(connection)]
    return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()


def _mark(connection: psycopg.Connection, server: Server, name: str, **details: str) -> None:
    """Registra a origem do banco em um comentário dele.

    O comentário fica no servidor, nasce e morre com o banco e não é copiado por CREATE DATABASE nem
    pelo pg_dump. Um banco de mesmo nome feito por outro meio não o tem.
    """
    mark = {"ferramenta": "ops.backup", "servidor": server.identifier, "oid": _oid(connection, name), **details}
    connection.execute(
        sql.SQL("COMMENT ON DATABASE {} IS {}").format(sql.Identifier(name), sql.Literal(json.dumps(mark)))
    )


def _read_mark(connection: psycopg.Connection, server: Server, name: str) -> dict[str, Any]:
    text = connection.execute(
        "SELECT shobj_description(oid, 'pg_database') FROM pg_database WHERE datname = %s", [name]
    ).fetchone()[0]
    try:
        mark = json.loads(text or "")
        proven = (
            mark["ferramenta"] == "ops.backup"
            and mark["servidor"] == server.identifier
            and mark["oid"] == _oid(connection, name)
            and isinstance(mark["conteudo"], str)
        )
    except (ValueError, KeyError, TypeError):
        proven = False
    if not proven:
        raise BackupError(f"Não há prova de que {name} foi criado e concluído por esta ferramenta. Nada foi apagado.")
    return mark


def restore(server: Server, path: Path, target: str | None = None) -> tuple[str, list[str]]:
    """Restaura em um banco novo e devolve o nome dele e as diferenças em relação ao original."""
    settings = server.settings
    target = target or f"bling_ai_restore_{datetime.now(UTC):%y%m%d%H%M%S}_{uuid.uuid4().hex[:6]}"
    _check_name(settings, target)
    manifest = _read_manifest(path)
    with connect(settings, autocommit=True) as connection:
        try:
            connection.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(target)))
        except psycopg.errors.DuplicateDatabase:
            raise BackupError(f"O banco {target} já existe. Nada foi alterado.") from None
        created = _oid(connection, target)
        try:
            changed = _fill(server, path, target, manifest)
            with connect(settings, target) as restored:
                fingerprint = _fingerprint(restored)
            _mark(connection, server, target, origem=manifest["banco"], sha256=manifest["sha256"], conteudo=fingerprint)
        except BaseException:
            # O banco nasceu nesta execução e não ficou pronto. O oid confirma que ainda é o mesmo.
            if _oid(connection, target) == created:
                connection.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(target)))
            raise
    return target, changed


def _fill(server: Server, path: Path, target: str, manifest: dict[str, Any]) -> list[str]:
    with connect(server.settings, target) as connection:
        provision_database(connection)
    with (path / DUMP).open("rb") as file:
        # Tudo ou nada: um erro no meio não deixa um banco que parece pronto. Donos e permissões vêm juntos.
        server.tool("pg_restore", "-d", target, "--single-transaction", "--exit-on-error", stdin=file)
    with connect(server.settings, target) as connection:
        connection.execute("ANALYZE")
        changed = differences(manifest["conteudo"], describe(connection))
        return changed + _sequence_problems(manifest["sequencias"], connection)


def discard(server: Server, name: str) -> None:
    """Apaga um banco restaurado que ninguém usou. Sem prova de cada condição, recusa."""
    settings = server.settings
    _check_name(settings, name)
    with connect(settings, autocommit=True) as connection:
        if _oid(connection, name) is None:
            raise BackupError(f"O banco {name} não existe.")
        mark = _read_mark(connection, server, name)
        with connect(settings, name) as restored:
            if _fingerprint(restored) != mark["conteudo"]:
                raise BackupError(f"O banco {name} mudou depois da restauração. Nada foi apagado.")
        try:
            connection.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))
        except psycopg.errors.ObjectInUse:
            raise BackupError(f"O banco {name} está em uso.") from None


# --- linha de comando -----------------------------------------------------------------


def main(arguments: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m ops.backup", description="Backup do PostgreSQL local.")
    project = os.environ.get("COMPOSE_PROJECT_NAME", "bling-ai")
    parser.add_argument("--project", default=project, help="projeto do Compose")
    commands = parser.add_subparsers(dest="command", required=True)
    creating = commands.add_parser("create", help="gera um backup")
    creating.add_argument("--folder", type=Path, default=DEFAULT_FOLDER)
    restoring = commands.add_parser("restore", help="restaura em um banco novo e confere")
    restoring.add_argument("backup", type=Path, help="pasta criada por create")
    restoring.add_argument("--into", help="nome do banco novo, no formato nome_restore_sufixo")
    discarding = commands.add_parser("discard", help="apaga um banco restaurado que não foi usado")
    discarding.add_argument("database")
    options = parser.parse_args(arguments)
    try:
        # Copiar só exige leitura. Criar e apagar bancos exige o administrador.
        kind = BackupDatabase if options.command == "create" else AdminDatabase
        server = Server(require_database_settings(kind), options.project)
        if options.command == "discard":
            discard(server, options.database)
            print(f"Banco {options.database} apagado.")
            return
        if options.command == "create":
            path = create(server, options.folder)
            print(f"Backup gravado em {path}. Ele contém os dados do banco: proteja-o.")
            return
        target, changed = restore(server, options.backup, options.into)
    except (BackupError, DatabaseConfigurationError) as exc:
        raise SystemExit(str(exc)) from None
    except psycopg.Error as exc:
        error = translate(exc)
        raise SystemExit(f"{error} [{error.diagnosis}]") from None
    except OSError as exc:
        raise SystemExit(f"Falha ao gravar ou ler os arquivos do backup ({type(exc).__name__}).") from None
    if changed:
        raise SystemExit(f"O banco {target} foi restaurado, mas difere do original em:\n  " + "\n  ".join(changed))
    print(f"Restaurado em {target}. Registros, relacionamentos e estrutura são iguais aos do backup.")


if __name__ == "__main__":
    main()
