"""Chave que cifra o acesso das empresas ao Bling: python -m ops.bling --help

A chave fica em BLING_TOKEN_KEYS, fora do banco e fora do backup dele. Sem ela, cada empresa precisa conectar de
novo. `check` prova que uma cópia guardada ainda serve, e `rekey` passa tudo para a chave mais nova. Nenhum dos dois
mostra um segredo nem fala com o Bling.
"""

import argparse

import psycopg

from app.config import (
    BlingConfigurationError,
    DatabaseConfigurationError,
    MigrationDatabase,
    load_bling_settings,
    require_database_settings,
)
from app.database.errors import translate
from app.integrations.codes import Connector
from app.integrations.contracts import SecretsUnavailable
from app.integrations.secrets import ConnectionKeys, Kind, Owner
from app.keyring import new_key
from ops.server import OpsError, Server, add_project_option, connect

_KINDS = (Kind.ACCESS, Kind.REFRESH, Kind.CLIENT)
_SEALED = """
SELECT k.company_id, k.connector, c.account_id, k.key_version, k.access, k.refresh, k.client
FROM bling_credentials k JOIN bling_connections c USING (company_id, connector)
ORDER BY k.key_version, k.company_id, k.connector
"""


_SOURCES = "SELECT company_id, connector, id, key_version, secret FROM bling_event_sources WHERE ended_at IS NULL"


def _open(keys: ConnectionKeys, row: tuple) -> tuple[Owner, dict[Kind, str]]:
    company, connector, account, version, *sealed = row
    owner = Owner(company, Connector(connector), account or "")
    values = zip(_KINDS, sealed, strict=True)
    return owner, {kind: keys.open(owner, kind, version, value) for kind, value in values if value is not None}


def _open_source(keys: ConnectionKeys, row: tuple) -> tuple[Owner, str]:
    """O segredo que confere os avisos de venda. A chave é a mesma, então as duas trocas andam juntas."""
    company, connector, source, version, secret = row
    owner = Owner(company, Connector(connector), str(source))
    return owner, keys.open(owner, Kind.WEBHOOK, version, secret)


def check(connection: psycopg.Connection, keys: ConnectionKeys) -> dict[int, tuple[int, int]]:
    """Por versão da chave: quantos segredos existem e quantos ela abriu."""
    found: dict[int, tuple[int, int]] = {}
    sealed = [(_open, row) for row in connection.execute(_SEALED)]
    for read, row in [*sealed, *((_open_source, row) for row in connection.execute(_SOURCES))]:
        total, opened = found.get(row[3], (0, 0))
        try:
            read(keys, row)
            opened += 1
        except SecretsUnavailable:
            pass  # contada como não aberta
        found[row[3]] = (total + 1, opened)
    return found


def rekey(connection: psycopg.Connection, keys: ConnectionKeys) -> int:
    """Uma transação: ou todas passam para a chave mais nova, ou nenhuma muda. Uma renovação em andamento espera."""
    newest, changed = keys.require(), 0
    with connection.transaction():
        for row in connection.execute(f"{_SEALED} FOR UPDATE").fetchall():
            if row[3] == newest:
                continue
            owner, values = _open(keys, row)
            sealed = {kind: keys.seal(owner, kind, value) for kind, value in values.items()}
            connection.execute(
                "UPDATE bling_credentials SET key_version = %s, access = %s, refresh = %s, client = %s "
                "WHERE company_id = %s AND connector = %s",
                [newest, *(sealed.get(kind) for kind in _KINDS), owner.company_id, owner.connector.value],
            )
            changed += 1
        for row in connection.execute(f"{_SOURCES} FOR UPDATE").fetchall():
            if row[3] == newest:
                continue
            owner, secret = _open_source(keys, row)
            connection.execute(
                "UPDATE bling_event_sources SET key_version = %s, secret = %s WHERE id = %s",
                [newest, keys.seal(owner, Kind.WEBHOOK, secret), row[2]],
            )
            changed += 1
    return changed


def main(arguments: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m ops.bling", description="Chave do acesso ao Bling.")
    add_project_option(parser)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("new-key", help="gera uma chave; não grava nada")
    commands.add_parser("check", help="confere se as chaves configuradas abrem os acessos do banco")
    commands.add_parser("rekey", help="cifra tudo de novo com a chave mais nova")
    options = parser.parse_args(arguments)
    try:
        keys = load_bling_settings().keys()
        if options.command == "new-key":
            print(new_key(keys.newest))
            return
        settings = require_database_settings(MigrationDatabase)
        server = Server(settings, options.project)
        with connect(settings) as connection:
            if options.command == "rekey":
                server.confirm(connection)
                changed = rekey(connection, keys)
            found = check(connection, keys)
    except SecretsUnavailable:
        raise SystemExit("Falta uma chave, ou a que está configurada não é a que cifrou. Nada foi alterado.") from None
    except (BlingConfigurationError, DatabaseConfigurationError, OpsError) as exc:
        raise SystemExit(str(exc)) from None
    except psycopg.Error as exc:
        error = translate(exc)
        raise SystemExit(f"{error} [{error.diagnosis}]") from None
    if options.command == "rekey":
        print(f"{changed} segredos passaram para a chave da versão {keys.newest}.")
    for version, (total, opened) in found.items():
        print(f"Versão {version}: {opened} de {total} segredos abertos.")
    if any(total != opened for total, opened in found.values()):
        raise SystemExit(
            "Falta uma chave, ou a que está configurada não é a que cifrou. "
            "Se ela se perdeu, conecte de novo pela página."
        )
    print("Todos os segredos abrem com as chaves configuradas." if found else "Nenhuma empresa está conectada.")


if __name__ == "__main__":
    main()
