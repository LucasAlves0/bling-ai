"""Unidades e convites pelo terminal: python -m app.access --help

Provisório até as telas da entrega 4.4. Usa o papel da API, com o perfil de quem se identificou:
este comando não tem nenhum poder a mais do que a pessoa.
"""

import argparse
from datetime import datetime, timedelta

from app.access import invitations
from app.access.accounts import InvalidEmail, SignInRefused, TooManyAttempts, sign_in
from app.access.context import Identity, available_companies
from app.access.invitations import InvitationRefused, Issued, State
from app.access.passwords import PasswordsBusy
from app.access.permissions import AccessDenied, Role
from app.access.prompt import PromptRefused, ask_password
from app.access.units import UnitRefused, create_unit
from app.config import (
    AccessConfigurationError,
    AccessSettings,
    ApiDatabase,
    DatabaseConfigurationError,
    load_access_settings,
    require_database_settings,
)
from app.database.engine import Database
from app.database.errors import DatabaseError
from app.log_safety import install_sdk_log_redaction
from app.runtime import run

ROLE_NAMES = {
    "proprietario": Role.OWNER,
    "administrador": Role.ADMIN,
    "gerente": Role.MANAGER,
    "vendedor": Role.SELLER,
}
_NAME_OF = {role.value: name for name, role in ROLE_NAMES.items()}


class CommandRefused(Exception):
    """Falta escolher a empresa."""


def describe_date(moment: datetime) -> str:
    return moment.astimezone().strftime("%d/%m/%Y às %H:%M")


def show_link(issued: Issued, settings: AccessSettings) -> None:
    print(f"Válido até {describe_date(issued.expires_at)}. Entregue este link só à pessoa convidada:\n")
    print(f"  {issued.link(settings.public_url)}\n")
    print("Ele não será mostrado de novo. Se perder, reemita.")


async def _identify(database: Database, options: argparse.Namespace) -> Identity:
    person = await sign_in(database, options.login, ask_password(f"Senha de {options.login}"))
    companies = await available_companies(database, person)
    if options.company:
        companies = [row for row in companies if row.name.casefold() == options.company.strip().casefold()]
    if not companies:
        raise AccessDenied()
    if len(companies) > 1:
        # Só as empresas da própria pessoa, já identificada.
        names = "\n".join(f"  {row.name}" for row in companies)
        raise CommandRefused(f"Escolha a empresa com --company:\n{names}")
    return Identity(person, companies[0].id)


async def execute(database: Database, settings: AccessSettings, options: argparse.Namespace) -> None:
    identity = await _identify(database, options)
    lifetime = timedelta(hours=settings.invitation_hours)
    if options.command == "create-unit":
        await create_unit(database, identity, options.name)
        print("Unidade criada.")
    elif options.command == "invite":
        role = ROLE_NAMES[options.role]
        issued = await invitations.issue(database, identity, options.email, role, options.unit, lifetime)
        show_link(issued, settings)
    elif options.command == "reissue":
        show_link(await invitations.reissue(database, identity, options.email, lifetime), settings)
        print("O link anterior deixou de valer.")
    elif options.command == "cancel":
        await invitations.cancel(database, identity, options.email)
        print("Convite cancelado.")
    else:
        rows = await invitations.list_pending(database, identity)
        for row in rows:
            state = f"{'vencido em' if row.state == State.EXPIRED else 'vale até'} {describe_date(row.expires_at)}"
            if row.state == State.WITHDRAWN:
                state = "não vale mais: algo mudou desde a emissão. Reemita ou cancele"
            where = f" · {row.units}" if row.units else ""
            print(f"{row.email} · {_NAME_OF[row.role]}{where} · {state}")
        if not rows:
            print("Nenhum convite pendente.")


def parse(arguments: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m app.access", description="Unidades e convites.")
    parser.add_argument("--login", required=True, metavar="E-MAIL", help="quem está executando; a senha é pedida")
    parser.add_argument("--company", metavar="NOME", help="só para quem participa de mais de uma")
    commands = parser.add_subparsers(dest="command", required=True)
    creating = commands.add_parser("create-unit", help="cria uma unidade (só o proprietário)")
    creating.add_argument("name")
    inviting = commands.add_parser("invite", help="convida uma pessoa e mostra o link uma vez")
    inviting.add_argument("email")
    inviting.add_argument("--role", required=True, choices=ROLE_NAMES)
    inviting.add_argument("--unit", action="append", default=[], metavar="NOME", help="repita para mais de uma")
    commands.add_parser("pending", help="lista os convites pendentes, sem os links")
    commands.add_parser("cancel", help="cancela um convite pendente").add_argument("email")
    commands.add_parser("reissue", help="troca o link de um convite pendente").add_argument("email")
    return parser.parse_args(arguments)


async def _main(options: argparse.Namespace) -> None:
    settings = load_access_settings()
    database = Database(require_database_settings(ApiDatabase))
    try:
        await execute(database, settings, options)
    finally:
        await database.close()


def main(arguments: list[str] | None = None) -> None:
    options = parse(arguments)
    install_sdk_log_redaction()
    try:
        run(_main(options))
    except (AccessConfigurationError, DatabaseConfigurationError) as exc:
        raise SystemExit(f"Configuração: {exc}") from None
    except (
        AccessDenied,
        CommandRefused,
        DatabaseError,
        InvalidEmail,
        InvitationRefused,
        PasswordsBusy,
        PromptRefused,
        SignInRefused,
        TooManyAttempts,
        UnitRefused,
    ) as exc:
        raise SystemExit(str(exc)) from None


if __name__ == "__main__":
    main()
