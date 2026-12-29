"""A base técnica pela linha de comando: python -m app.knowledge --help

`check` só lê a pasta, sem o banco: é o ensaio antes de ligar. `refresh` faz agora o que o worker faz a cada volta, e
`status` diz o que está em vigor. Nenhum deles mostra um registro.
"""

import argparse
import logging
from datetime import UTC, datetime

from app.config import (
    AccessConfigurationError,
    DatabaseConfigurationError,
    KnowledgeConfigurationError,
    KnowledgeSettings,
    WorkerDatabase,
    load_access_settings,
    load_knowledge_settings,
    require_database_settings,
)
from app.database.engine import Database
from app.database.errors import DatabaseError
from app.knowledge.contract import Channel, Refused, receive
from app.knowledge.intake import folder_of, refresh_all
from app.knowledge.published import current
from app.runtime import run

_NAMES = {Channel.VERIFIED: "Verificados", Channel.EXPLORATORY: "Candidatos"}


def parse(arguments: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m app.knowledge", description="Situação da base técnica.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", help="confere a publicação da pasta, sem mudar nada")
    commands.add_parser("refresh", help="recebe agora a publicação da pasta, como o worker faria")
    commands.add_parser("status", help="diz o que está em vigor no banco")
    return parser.parse_args(arguments)


def _counted(counts: dict[str, int]) -> str:
    return ", ".join(f"{name}={many}" for name, many in counts.items()) or "nenhum registro"


def check(settings: KnowledgeSettings) -> bool:
    """Se tudo o que há nas pastas poderia entrar em vigor agora."""
    good = True
    for channel in Channel:
        if (folder := folder_of(settings, channel)) is None:
            print(f"{_NAMES[channel]}: sem pasta configurada.")
            continue
        try:
            found = receive(folder, channel, settings.trusted(), datetime.now(UTC), synthetic=settings.synthetic)
        except Refused as refused:
            good = False
            print(f"{_NAMES[channel]}: recusada ({refused.code}).")
            continue
        if found is None:
            print(f"{_NAMES[channel]}: a pasta não tem publicação.")
            continue
        content = found.content
        print(
            f"{_NAMES[channel]}: publicação {content.snapshot_id}, chave {found.key_id}, "
            f"vale até {content.valid_until_utc:%d/%m/%Y %H:%M} UTC; {_counted(content.counts())}."
        )
    return good


async def status(database: Database) -> None:
    for channel in Channel:
        async with database.transaction() as session:
            found = await current(session, channel)
            if found is None:
                print(f"{_NAMES[channel]}: nada em vigor.")
                continue
            print(
                f"{_NAMES[channel]}: publicação {found.snapshot_id}, recebida em {found.received_at:%d/%m/%Y %H:%M}, "
                f"vale até {found.expires_at:%d/%m/%Y %H:%M}; {_counted(found.counts)}."
            )


async def work(database: Database, command: str, settings: KnowledgeSettings) -> bool:
    if command == "status":
        await status(database)
        return True
    results = await refresh_all(database, settings)
    for channel, (result, reason) in results.items():
        print(f"{_NAMES[channel]}: {result}{f' ({reason})' if reason else ''}.")
    return not any(reason for _, reason in results.values())


async def _with_database(command: str, settings: KnowledgeSettings) -> bool:
    database = Database(require_database_settings(WorkerDatabase))
    try:
        return await work(database, command, settings)
    finally:
        await database.close()


def main(arguments: list[str] | None = None) -> None:
    options = parse(arguments)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    try:
        settings = load_knowledge_settings()
        settings.check(load_access_settings())
        if not settings.enabled:
            print("A base técnica está desligada (KNOWLEDGE_ENABLED).")
        good = check(settings) if options.command == "check" else run(_with_database(options.command, settings))
    except (AccessConfigurationError, KnowledgeConfigurationError) as exc:
        raise SystemExit(f"Configuração: {exc}") from None
    except DatabaseConfigurationError as exc:
        raise SystemExit(f"Banco de dados: {exc}") from None
    except DatabaseError as exc:
        raise SystemExit(f"{exc} [{exc.diagnosis}]") from None
    if not good:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
