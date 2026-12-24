"""Chave que cifra os segredos do segundo fator: python -m ops.factors --help

A chave fica em ACCESS_FACTOR_KEYS, fora do banco e fora do backup dele. Sem ela, ninguém com o segundo fator
consegue entrar. `check` prova que uma cópia guardada ainda serve, sem mostrar nenhum segredo.
"""

import argparse

import psycopg

from app.access.factor_keys import FactorKeys, FactorUnavailable
from app.config import (
    AccessConfigurationError,
    DatabaseConfigurationError,
    MigrationDatabase,
    load_access_settings,
    require_database_settings,
)
from app.database.errors import translate
from app.keyring import new_key
from ops.server import OpsError, Server, add_project_option, connect


def check(connection: psycopg.Connection, keys: FactorKeys) -> dict[int, tuple[int, int]]:
    """Por versão da chave: quantos segredos existem e quantos ela abriu."""
    found: dict[int, tuple[int, int]] = {}
    for person, version, sealed in connection.execute(
        "SELECT user_id, key_version, secret FROM totp_factors ORDER BY key_version"
    ):
        total, opened = found.get(version, (0, 0))
        try:
            keys.open(person, version, sealed)
            opened += 1
        except FactorUnavailable:
            pass  # contado como não aberto
        found[version] = (total + 1, opened)
    return found


def main(arguments: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m ops.factors", description="Chave do segundo fator.")
    add_project_option(parser)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("new-key", help="gera uma chave; não grava nada")
    commands.add_parser("check", help="confere se as chaves configuradas abrem os segredos do banco")
    options = parser.parse_args(arguments)
    try:
        keys = load_access_settings().keys()
        if options.command == "new-key":
            print(new_key(keys.newest))
            return
        settings = require_database_settings(MigrationDatabase)
        Server(settings, options.project)
        with connect(settings) as connection:
            found = check(connection, keys)
    except (AccessConfigurationError, DatabaseConfigurationError, OpsError) as exc:
        raise SystemExit(str(exc)) from None
    except psycopg.Error as exc:
        error = translate(exc)
        raise SystemExit(f"{error} [{error.diagnosis}]") from None
    for version, (total, opened) in found.items():
        print(f"Versão {version}: {opened} de {total} segredos abertos.")
    if any(total != opened for total, opened in found.values()):
        raise SystemExit("Falta uma chave, ou a que está configurada não é a que cifrou. Não apague nenhuma cópia.")
    print("Todos os segredos abrem com as chaves configuradas." if found else "Ninguém cadastrou o segundo fator.")


if __name__ == "__main__":
    main()
