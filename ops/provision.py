"""Cria os papéis do PostgreSQL e o acesso de cada um: python -m ops.provision

É o único programa, com a restauração, que usa o administrador. Pode ser repetido: serve também
para trocar senhas e para adaptar um banco criado antes dos papéis. As permissões por tabela
ficam nas migrações.

Papéis e senhas valem para o servidor inteiro, então nada é alterado antes de provar que o servidor
e o banco são os deste projeto.
"""

import argparse
import secrets
from pathlib import Path

import psycopg
from psycopg import sql

from app.config import (
    AdminDatabase,
    ApiDatabase,
    BackupDatabase,
    DatabaseConfigurationError,
    DatabaseSettings,
    MigrationDatabase,
    WorkerDatabase,
    require_database_settings,
)
from app.database.errors import translate
from ops.server import OpsError, Server, add_project_option, refuse_quarantined

ROLES: tuple[type[DatabaseSettings], ...] = (MigrationDatabase, ApiDatabase, WorkerDatabase, BackupDatabase)

# Objetos das nossas tabelas que não são do papel de migração. Sequências e tipos ligados a uma
# tabela mudam junto com ela, então ficam de fora.
_FOREIGN_OBJECTS = """
WITH ours AS (SELECT oid, nspname, nspowner FROM pg_namespace WHERE nspname IN ('public', 'fila')),
     owner AS (SELECT oid FROM pg_roles WHERE rolname = %(owner)s)
SELECT format('ALTER SCHEMA %%I OWNER TO %%I', nspname, %(owner)s)
FROM ours WHERE nspname = 'fila' AND nspowner <> (SELECT oid FROM owner)
UNION ALL
SELECT format('ALTER %%s %%I.%%I OWNER TO %%I',
              CASE c.relkind WHEN 'S' THEN 'SEQUENCE' WHEN 'v' THEN 'VIEW' ELSE 'TABLE' END,
              n.nspname, c.relname, %(owner)s)
FROM pg_class c JOIN ours n ON n.oid = c.relnamespace
WHERE c.relkind IN ('r', 'p', 'v', 'S') AND c.relowner <> (SELECT oid FROM owner)
  AND NOT EXISTS (SELECT FROM pg_depend d WHERE d.classid = 'pg_class'::regclass
                  AND d.objid = c.oid AND c.relkind = 'S' AND d.deptype IN ('a', 'i'))
UNION ALL
SELECT format('ALTER TYPE %%I.%%I OWNER TO %%I', n.nspname, t.typname, %(owner)s)
FROM pg_type t JOIN ours n ON n.oid = t.typnamespace
WHERE (t.typtype IN ('e', 'd') OR (t.typtype = 'c' AND EXISTS (
          SELECT FROM pg_class c WHERE c.oid = t.typrelid AND c.relkind = 'c')))
  AND t.typowner <> (SELECT oid FROM owner)
UNION ALL
SELECT format('ALTER ROUTINE %%I.%%I(%%s) OWNER TO %%I', n.nspname, p.proname,
              pg_get_function_identity_arguments(p.oid), %(owner)s)
FROM pg_proc p JOIN ours n ON n.oid = p.pronamespace WHERE p.proowner <> (SELECT oid FROM owner)
"""


REVISIONS = Path(__file__).parents[1] / "app/database/migrations/versions"
_TABLES = """
SELECT format('%s.%s', n.nspname, c.relname) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f') AND n.nspname NOT LIKE 'pg\\_%' AND n.nspname <> 'information_schema'
"""


def check_database(connection: psycopg.Connection) -> None:
    """O servidor pode ser o certo, e o banco, não: só aceita um banco vazio ou criado por nossas migrações."""
    name = connection.info.dbname
    if name in ("postgres", "template0", "template1"):
        raise OpsError(f"POSTGRES_DB não pode ser {name}, que pertence ao próprio PostgreSQL. Nada foi alterado.")
    tables = {table for (table,) in connection.execute(_TABLES)}
    control = "public.alembic_version"
    if tables <= {control}:
        return
    versions = connection.execute("SELECT version_num FROM public.alembic_version") if control in tables else ()
    known = {path.stem.split("_")[0] for path in REVISIONS.glob("[0-9]*.py")}
    # Outro projeto também pode usar o Alembic e numerar a partir de 0001: a tabela precisa ser nossa.
    if "public.company_memberships" not in tables or not {version for (version,) in versions} & known:
        raise OpsError(f"O banco {name} tem tabelas que não são deste projeto ou desta versão. Nada foi alterado.")


def provision_roles(connection: psycopg.Connection, settings: list[DatabaseSettings]) -> None:
    """Papéis valem para o servidor inteiro. Nenhum administra, cria bancos ou cria papéis."""
    admin = connection.info.user
    passwords = [item.password.get_secret_value() for item in settings] + [connection.info.password]
    if len(set(passwords)) != len(passwords):
        raise OpsError("Cada papel precisa de uma senha diferente. Gere com: python -m ops.provision --senhas")
    for item in settings:
        if item.role == admin:
            raise OpsError(f"POSTGRES_USER não pode ser {admin}: esse é um dos papéis da aplicação.")
        role = sql.Identifier(item.role)
        if not connection.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [item.role]).fetchone():
            connection.execute(sql.SQL("CREATE ROLE {}").format(role))
        # O filtro por empresa deixaria o backup incompleto. Só ele o ignora, e continua sem poder gravar.
        bypass = sql.SQL("BYPASSRLS" if item.role == BackupDatabase.role else "NOBYPASSRLS")
        # A senha já sai daqui embaralhada: o servidor nunca a recebe, nem a escreveria em um log.
        scrambled = connection.pgconn.encrypt_password(
            item.password.get_secret_value().encode(), item.role.encode(), b"scram-sha-256"
        ).decode()
        connection.execute(
            sql.SQL(
                "ALTER ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION {} INHERIT PASSWORD {}"
            ).format(role, bypass, sql.Literal(scrambled))
        )
        # Um papel recebido por engano daria permissões que a lista acima não mostra.
        granted = connection.execute(
            "SELECT m.roleid::regrole::text FROM pg_auth_members m WHERE m.member = %s::regrole", [item.role]
        ).fetchall()
        for (name,) in granted:
            connection.execute(sql.SQL("REVOKE {} FROM {}").format(sql.SQL(name), role))
    backup = sql.Identifier(BackupDatabase.role)
    connection.execute(sql.SQL("GRANT pg_read_all_data TO {}").format(backup))
    connection.execute(sql.SQL("ALTER ROLE {} SET default_transaction_read_only = on").format(backup))


def provision_database(connection: psycopg.Connection, *, quarantined: bool = False) -> None:
    """O acesso ao banco desta conexão. Ele não faz parte de um backup, então a restauração o repete.

    Em quarentena, só o papel de migração entra: um backup antigo ainda pode precisar ser atualizado.
    """
    names = {kind: sql.Identifier(kind.role) for kind in ROLES}
    database = sql.Identifier(connection.info.dbname)
    everyone = sql.SQL(", ").join(names.values())
    allowed = names[MigrationDatabase] if quarantined else everyone
    for statement in (
        # Por padrão, qualquer papel do servidor entra em qualquer banco e cria tabelas temporárias.
        sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(database),
        sql.SQL("REVOKE ALL ON DATABASE {} FROM {}").format(database, everyone),
        sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(database, allowed),
        sql.SQL("GRANT CREATE ON DATABASE {} TO {}").format(database, names[MigrationDatabase]),
        sql.SQL("REVOKE ALL ON SCHEMA public FROM PUBLIC"),
        sql.SQL("GRANT USAGE, CREATE ON SCHEMA public TO {}").format(names[MigrationDatabase]),
        sql.SQL("GRANT USAGE ON SCHEMA public TO {}, {}").format(names[ApiDatabase], names[WorkerDatabase]),
    ):
        connection.execute(statement)
    for (statement,) in connection.execute(_FOREIGN_OBJECTS, {"owner": MigrationDatabase.role}).fetchall():
        connection.execute(statement)


def provision(server: Server, settings: list[DatabaseSettings]) -> None:
    # Tudo em uma transação: uma falha não deixa um papel sem senha ou um banco sem dono.
    with psycopg.connect(**server.settings.connection("bling-ai-provisionamento")) as connection:
        server.confirm(connection)
        check_database(connection)
        refuse_quarantined(connection)  # repetir as permissões abriria o banco sem a revisão
        # Papéis são do servidor inteiro: dois provisionamentos, até de bancos diferentes, se revezam.
        connection.execute("LOCK TABLE pg_authid IN SHARE ROW EXCLUSIVE MODE")
        provision_roles(connection, settings)
        provision_database(connection)


def main(arguments: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m ops.provision", description="Papéis e acessos do PostgreSQL.")
    parser.add_argument("--senhas", action="store_true", help="só mostra linhas novas para o .env")
    add_project_option(parser)
    options = parser.parse_args(arguments)
    if options.senhas:
        print("Copie para o .env só as linhas que ainda não existem nele:\n")
        for kind in (AdminDatabase, *ROLES):
            print(f"{kind.credential_variable}={secrets.token_urlsafe(24)}")
        return
    try:
        admin = require_database_settings(AdminDatabase)
        settings = [require_database_settings(kind) for kind in ROLES]
        provision(Server(admin, options.project), settings)
    except (DatabaseConfigurationError, OpsError) as exc:
        raise SystemExit(f"Banco de dados: {exc}") from None
    except psycopg.Error as exc:
        error = translate(exc)
        raise SystemExit(f"{error} [{error.diagnosis}]") from None
    print("Papéis prontos: " + ", ".join(kind.role for kind in ROLES) + ".")


if __name__ == "__main__":
    main()
