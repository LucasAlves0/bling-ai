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
import time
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
from ops.server import OpsError, Server, add_project_option, connect

DEFAULT_FOLDER = Path("backups")
DUMP, MANIFEST = "banco.dump", "manifesto.json"
_FORMAT = 4  # muda quando a conferência passa a cobrir mais coisas
# O nome avisa quem lê que o banco é uma cópia. Ele não prova nada: a prova é a marca de procedência.
_RESTORED = re.compile(r"[a-z][a-z0-9_]{0,30}_restore_[a-z0-9_]{1,20}")
_SCHEMAS = ["public", "fila"]
# Tabelas copiadas sem os dados: uma sessão ou um link antigo não pode voltar a valer em um banco restaurado. A
# lista é fechada. Outro nome no manifesto é recusado, porque esconderia a falta de dados de verdade.
TRANSIENT = frozenset(
    {
        "public.sessions",
        "public.outgoing_emails",
        "public.origin_attempts",
        "public.bling_credentials",  # um acesso ao Bling já desligado voltaria com a cópia
        "public.bling_attempts",
        "public.bling_turns",
        "public.bling_event_sources",  # o segredo dos avisos; quem conectar de novo cadastra outra vez
        "public.bling_events",
        "public.push_subscriptions",  # cada pessoa liga os avisos de novo no próprio navegador
        "public.chat_temporary_runs",  # respostas que estavam sendo escritas
        "public.attachments",  # um arquivo apagado depois da cópia voltaria com ela
        "public.attachment_contents",
        "public.attachment_fields",
        "public.computers",  # a restauração não sabe quais computadores foram retirados depois da cópia
    }
)
_EMPTY = {"linhas": 0, "resumo": "0"}
ENTERING_SECONDS = 10  # quanto esperar por uma conexão que ainda está se identificando
MIGRATION_LOCK = 7_303_001  # o mesmo de app/database/migrations/env.py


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
        SELECT format('%%s.%%s.%%s', n.nspname, r.relname, t.tgname), pg_get_triggerdef(t.oid) || t.tgenabled::text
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
    # Um banco igual em tudo, mas sem o filtro por empresa, mostraria os dados de todas a qualquer uma.
    "isolamento": """
        SELECT format('%%s.%%s', n.nspname, r.relname), concat_ws('|', r.relrowsecurity, r.relforcerowsecurity)
        FROM pg_class r JOIN pg_namespace n ON n.oid = r.relnamespace
        WHERE r.relkind IN ('r', 'p') AND n.nspname = ANY(%s)""",
    "politicas": """
        SELECT format('%%s.%%s.%%s', schemaname, tablename, policyname),
               concat_ws('|', permissive, roles::text, cmd, qual, '|', with_check)
        FROM pg_policies WHERE schemaname = ANY(%s)""",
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


def _not_empty(found: dict[str, Any]) -> list[str]:
    """Olha só o banco restaurado: não depende do que o manifesto diz nem da comparação."""
    tables = found["tabelas"]
    filled = [name for name in sorted(TRANSIENT & tables.keys()) if tables[name]["linhas"]]
    return [f"dados temporários: {name} deveria voltar vazia" for name in filled]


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
def private_folder(folder: Path) -> Iterator[Path]:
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
    with private_folder(folder) as staging, connect(settings, autocommit=True) as live, connect(settings) as frozen:
        # Compartilhada: vários backups convivem, mas nenhum com uma migração, que pede a trava só para si.
        if not live.execute("SELECT pg_try_advisory_lock_shared(%s)", [MIGRATION_LOCK]).fetchone()[0]:
            raise OpsError("Há uma migração em andamento. Espere terminar e repita.")
        frozen.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        frozen.read_only = True
        # O pg_dump e o retrato leem a mesma fotografia, mesmo que alguém grave enquanto isso.
        snapshot = frozen.execute("SELECT pg_export_snapshot()").fetchone()[0]
        taken_at = frozen.execute("SELECT clock_timestamp()").fetchone()[0]
        before = _sequence_positions(live)
        # Só as que existem: o pg_dump ignora em silêncio um nome errado e copiaria tudo.
        exists = "SELECT to_regclass(%s) IS NOT NULL"
        empty = [name for name in sorted(TRANSIENT) if frozen.execute(exists, (name,)).fetchone()[0]]
        dump = staging / DUMP
        without = [f"--exclude-table-data={name}" for name in empty]
        with dump.open("xb") as file:
            server.tool("pg_dump", "-d", settings.db, "-Fc", f"--snapshot={snapshot}", *without, stdout=file)
            os.fsync(file.fileno())
        after = _sequence_positions(live)
        if any(after.get(name, position) < position for name, position in before.items()):
            raise OpsError("Uma sequência foi reiniciada durante o backup. Repita a operação.")
        content = describe(frozen)
        content["tabelas"] |= {name: dict(_EMPTY) for name in empty}
        manifest = {
            "formato": _FORMAT,
            # Pelo relógio do banco, o mesmo das exclusões (ops/erasures.py): o deste computador pode ser outro.
            "criado_em": taken_at.isoformat(),
            "banco": settings.db,
            "versao_do_servidor": frozen.info.server_version,
            "sha256": _sha256(dump),
            "sem_dados": empty,
            "conteudo": content,
            "sequencias": {name: [position, after.get(name, position)] for name, position in before.items()},
        }
        _write_durably(staging / MANIFEST, json.dumps(manifest, indent=2))
        # Uma só operação do sistema de arquivos: ou os dois arquivos aparecem, ou nenhum. Um backup
        # que já exista faz a operação falhar; ele nunca é sobrescrito.
        staging.rename(final)
    return final


def read_manifest(path: Path) -> dict[str, Any]:
    try:
        manifest = json.loads((path / MANIFEST).read_text(encoding="utf-8"))
        if manifest["formato"] != _FORMAT or manifest["sha256"] != _sha256(path / DUMP):
            raise OpsError("O backup foi alterado, está incompleto ou é de outra versão desta ferramenta.")
        tables = manifest["conteudo"]["tabelas"]
        transient = sorted(TRANSIENT & tables.keys())
        honest = manifest["sem_dados"] == transient and all(tables[name] == _EMPTY for name in transient)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise OpsError(f"Informe a pasta de um backup, com {DUMP} e {MANIFEST}.") from None
    if not honest:
        raise OpsError("O manifesto não declara corretamente quais tabelas foram copiadas sem dados.")
    return manifest


# --- restauração e procedência ----------------------------------------------------------


def check_restored_name(settings: DatabaseSettings, name: str) -> None:
    if not _RESTORED.fullmatch(name) or name == settings.db:
        raise OpsError("Só bancos com nome no formato nome_restore_sufixo, e que não estejam em uso, são aceitos.")


def _oid(connection: psycopg.Connection, name: str) -> int | None:
    row = connection.execute("SELECT oid::bigint FROM pg_database WHERE datname = %s", [name]).fetchone()
    return row[0] if row else None


def _fingerprint(connection: psycopg.Connection) -> str:
    content = [describe(connection), _sequence_positions(connection)]
    return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()


def write_mark(connection: psycopg.Connection, server: Server, name: str, **details: str) -> None:
    """Registra a origem do banco em um comentário dele.

    O comentário fica no servidor, nasce e morre com o banco e não é copiado por CREATE DATABASE nem
    pelo pg_dump. Um banco de mesmo nome feito por outro meio não o tem.
    """
    mark = {"ferramenta": "ops.backup", "servidor": server.identifier, "oid": _oid(connection, name), **details}
    connection.execute(
        sql.SQL("COMMENT ON DATABASE {} IS {}").format(sql.Identifier(name), sql.Literal(json.dumps(mark)))
    )


def read_mark(connection: psycopg.Connection, server: Server, name: str) -> dict[str, Any]:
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
        raise OpsError(f"Não há prova de que {name} foi criado e concluído por esta ferramenta. Nada foi alterado.")
    return mark


def restore(server: Server, path: Path, target: str | None = None) -> tuple[str, list[str]]:
    """Restaura em um banco novo e devolve o nome dele e as diferenças em relação ao original."""
    settings = server.settings
    target = target or f"bling_ai_restore_{datetime.now(UTC):%y%m%d%H%M%S}_{uuid.uuid4().hex[:6]}"
    check_restored_name(settings, target)
    manifest = read_manifest(path)
    with connect(settings, autocommit=True) as connection:
        try:
            # Por padrão, qualquer papel entra em um banco novo. O limite zero só deixa passar o administrador, e a
            # quarentena já está de pé quando ele é retirado.
            create = sql.SQL("CREATE DATABASE {} TEMPLATE template0 CONNECTION LIMIT 0")
            connection.execute(create.format(sql.Identifier(target)))
        except psycopg.errors.DuplicateDatabase:
            raise OpsError(f"O banco {target} já existe. Nada foi alterado.") from None
        created = _oid(connection, target)
        try:
            changed = _fill(server, path, target, manifest)
            with connect(settings, target) as restored:
                fingerprint = _fingerprint(restored)
            write_mark(
                connection,
                server,
                target,
                origem=manifest["banco"],
                sha256=manifest["sha256"],
                criado_em=manifest["criado_em"],
                conteudo=fingerprint,
            )
        except BaseException:
            # O banco nasceu nesta execução e não ficou pronto. O oid confirma que ainda é o mesmo.
            if _oid(connection, target) == created:
                connection.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(target)))
            raise
    return target, changed


def _fill(server: Server, path: Path, target: str, manifest: dict[str, Any]) -> list[str]:
    with connect(server.settings, target) as connection:
        provision_database(connection, quarantined=True)
        # Na mesma transação: uma queda aqui deixa o limite zero, e não um banco aberto.
        connection.execute(sql.SQL("ALTER DATABASE {} CONNECTION LIMIT -1").format(sql.Identifier(target)))
    with (path / DUMP).open("rb") as file:
        # Tudo ou nada: um erro no meio não deixa um banco que parece pronto. Donos e permissões vêm juntos.
        server.tool("pg_restore", "-d", target, "--single-transaction", "--exit-on-error", stdin=file)
    with connect(server.settings, target) as connection:
        connection.execute("ANALYZE")
        found = describe(connection)
        changed = differences(manifest["conteudo"], found) + _not_empty(found)
        return changed + _sequence_problems(manifest["sequencias"], connection)


def discard(server: Server, name: str) -> None:
    """Apaga um banco restaurado que ninguém usou. Sem prova de cada condição, recusa."""
    settings = server.settings
    check_restored_name(settings, name)
    with connect(settings, autocommit=True) as connection:
        if _oid(connection, name) is None:
            raise OpsError(f"O banco {name} não existe.")
        mark = read_mark(connection, server, name)
        # Uma por vez, até esta conexão fechar: outra exclusão do mesmo banco abriria a porta que esta fechou.
        reserve = "SELECT pg_try_advisory_lock(hashtextextended(%s, 0))"
        if not connection.execute(reserve, [f"discard:{name}"]).fetchone()[0]:
            raise OpsError(f"O banco {name} está em uso por outra exclusão.")
        # Uma exclusão interrompida deixa a porta fechada. A marca já provou que o banco é desta ferramenta.
        _allow_connections(connection, name, True)
        try:
            with connect(settings, name) as restored:
                _allow_connections(connection, name, False)  # vale até para o administrador
                _refuse_company(connection, name, restored.info.backend_pid)
                if _fingerprint(restored) != mark["conteudo"]:
                    raise OpsError(f"O banco {name} mudou depois da restauração. Nada foi apagado.")
            connection.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))
        except BaseException as exc:
            _allow_connections(connection, name, True)
            if isinstance(exc, psycopg.errors.ObjectInUse):
                raise OpsError(f"O banco {name} está em uso.") from None
            raise


def _allow_connections(connection: psycopg.Connection, name: str, allowed: bool) -> None:
    statement = sql.SQL("ALTER DATABASE {} ALLOW_CONNECTIONS {}")
    connection.execute(statement.format(sql.Identifier(name), sql.Literal(allowed)))


def _refuse_company(connection: psycopg.Connection, name: str, mine: int) -> None:
    """Com a porta fechada, quem já estava dentro ou entrando ainda poderia gravar. Só segue sem ninguém."""
    inside = (
        "SELECT count(*) FILTER (WHERE datname = %s), count(*) FILTER (WHERE state = 'starting') "
        "FROM pg_stat_activity WHERE backend_type = 'client backend' AND pid <> %s"
    )
    deadline = time.monotonic() + ENTERING_SECONDS
    while True:
        # Quem começou a entrar antes de a porta fechar ainda não diz em que banco: espera-se que termine.
        here, entering = connection.execute(inside, [name, mine]).fetchone()
        if here or (entering and time.monotonic() > deadline):
            raise OpsError(f"O banco {name} está em uso.")
        if not entering:
            return
        time.sleep(0.05)


# --- linha de comando -----------------------------------------------------------------


def main(arguments: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m ops.backup", description="Backup do PostgreSQL local.")
    add_project_option(parser)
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
    except (OpsError, DatabaseConfigurationError) as exc:
        raise SystemExit(str(exc)) from None
    except psycopg.Error as exc:
        error = translate(exc)
        raise SystemExit(f"{error} [{error.diagnosis}]") from None
    except OSError as exc:
        raise SystemExit(f"Falha ao gravar ou ler os arquivos do backup ({type(exc).__name__}).") from None
    if changed:
        raise SystemExit(f"O banco {target} foi restaurado, mas difere do original em:\n  " + "\n  ".join(changed))
    print(f"Restaurado em {target}. Registros, relacionamentos e estrutura são iguais aos do backup.")
    print("Ele está em quarentena: a API e o worker não conseguem entrar. Para liberar, reveja os acessos:")
    print(f"  python -m ops.quarantine review {target}")


if __name__ == "__main__":
    main()
