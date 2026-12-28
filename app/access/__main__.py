"""Unidades e convites pelo terminal: python -m app.access --help

Provisório até as telas da entrega 4.4. Usa o papel da API, com o perfil de quem se identificou:
este comando não tem nenhum poder a mais do que a pessoa.
"""

import argparse
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta

from app.access import invitations
from app.access.accounts import InvalidEmail, SignInRefused, TooManyAttempts
from app.access.context import Identity, available_companies
from app.access.factor_keys import FactorUnavailable
from app.access.factors import FactorRefused, present
from app.access.invitations import Delivery, InvitationRefused, Issued, State
from app.access.passwords import PasswordsBusy
from app.access.permissions import AccessDenied, Role
from app.access.prompt import PromptRefused, ask_password
from app.access.sessions import (
    CurrentSession,
    SessionIncomplete,
    Step,
    choose_company,
    close_session,
    open_session,
    read_session,
)
from app.access.units import UnitRefused, create_unit
from app.config import (
    AccessConfigurationError,
    AccessSettings,
    ApiDatabase,
    BlingConfigurationError,
    DatabaseConfigurationError,
    load_access_settings,
    load_bling_settings,
    require_database_settings,
)
from app.database.engine import Database
from app.database.errors import DatabaseError
from app.integrations.codes import Connector, SecretsUnavailable
from app.log_safety import install_sdk_log_redaction
from app.pos.intake import SourceChanged, register_source, remove_source
from app.runtime import run

ROLE_NAMES = {
    "proprietario": Role.OWNER,
    "administrador": Role.ADMIN,
    "gerente": Role.MANAGER,
    "vendedor": Role.SELLER,
}
_NAME_OF = {role.value: name for name, role in ROLE_NAMES.items()}
_DELIVERIES = {
    Delivery.WAITING: "envio aguardando o worker",
    Delivery.SENT: "e-mail aceito pelo servidor",
    Delivery.FAILED: "o e-mail não foi enviado: reemita",
    Delivery.UNKNOWN: "sem notícia do envio: confira o worker ou reemita",
}


# O que mostra um segredo ou um link fica só na página.
_ON_THE_PAGE = {
    Step.EMAIL: "Confirme o e-mail desta conta pela página antes de usar este comando.",
    Step.ENROLLMENT: "Cadastre a verificação em duas etapas pela página antes de usar este comando.",
}


class CommandRefused(Exception):
    """Falta escolher a empresa."""


def describe_date(moment: datetime) -> str:
    return moment.astimezone().strftime("%d/%m/%Y às %H:%M")


def show_issued(issued: Issued) -> None:
    print(f"O link será enviado só ao e-mail convidado e vale até {describe_date(issued.expires_at)}.")
    print("Quem envia é o worker (python -m app.jobs worker). Nem quem convida vê o link.")


@asynccontextmanager
async def _signed_in(
    database: Database, settings: AccessSettings, options: argparse.Namespace
) -> AsyncIterator[Identity]:
    """Uma sessão de verdade, com as mesmas etapas da página, encerrada no fim do comando."""
    token = (await open_session(database, settings, options.login, ask_password(f"Senha de {options.login}"))).token
    try:
        current = await read_session(database, settings, token)
        if current.step in _ON_THE_PAGE:
            raise CommandRefused(_ON_THE_PAGE[current.step])
        if current.step is Step.SECOND_FACTOR:
            token = (await present(database, settings, token, ask_password("Código do aplicativo"))).token
            current = await read_session(database, settings, token)
        if current.step is Step.ENROLLMENT:  # entrou com um código de emergência, e o aplicativo está suspenso
            raise CommandRefused(_ON_THE_PAGE[current.step])
        company = await _choose(database, current, options.company)
        if company != current.company_id:
            opened = await choose_company(database, settings, token, company)
            if opened is None:
                raise AccessDenied()
            token = opened.token
            current = await read_session(database, settings, token)
        yield current.identity()
    finally:
        await close_session(database, settings, token)


async def _choose(database: Database, current: CurrentSession, wanted: str | None) -> uuid.UUID:
    companies = await available_companies(database, current.user_id)
    if wanted:
        companies = [row for row in companies if row.name.casefold() == wanted.strip().casefold()]
    if not companies:
        raise AccessDenied()
    if len(companies) > 1:
        # Só as empresas da própria pessoa, já identificada.
        names = "\n".join(f"  {row.name}" for row in companies)
        raise CommandRefused(f"Escolha a empresa com --company:\n{names}")
    return companies[0].id


async def execute(database: Database, settings: AccessSettings, options: argparse.Namespace) -> None:
    async with _signed_in(database, settings, options) as identity:
        await _perform(database, settings, options, identity)


async def _perform(
    database: Database, settings: AccessSettings, options: argparse.Namespace, identity: Identity
) -> None:
    lifetime = timedelta(hours=settings.invitation_hours)
    if options.command == "create-unit":
        await create_unit(database, identity, options.name)
        print("Unidade criada.")
    elif options.command == "invite":
        role = ROLE_NAMES[options.role]
        issued = await invitations.issue(database, identity, options.email, role, options.unit, lifetime)
        show_issued(issued)
    elif options.command == "reissue":
        show_issued(await invitations.reissue(database, identity, options.email, lifetime))
        print("O link anterior deixou de valer.")
    elif options.command == "cancel":
        await invitations.cancel(database, identity, options.email)
        print("Convite cancelado.")
    elif options.command == "register-events":
        secret = ask_password("Segredo do aplicativo do Bling (client secret)")
        keys = load_bling_settings().keys()
        source = await register_source(database, keys, identity, Connector.BLING_MCP, options.account, secret)
        print(f"Avisos cadastrados. O caminho para o Bling é /eventos/bling/{source}")
        print("Ele só responde com PDV_EVENTS=true. Se a empresa conectar de novo ao Bling, cadastre outra vez.")
    elif options.command == "remove-events":
        await remove_source(database, identity, Connector.BLING_MCP)
        print("Avisos retirados. O caminho anterior deixou de responder.")
    else:
        rows = await invitations.list_pending(database, identity)
        for row in rows:
            state = f"{'vencido em' if row.state == State.EXPIRED else 'vale até'} {describe_date(row.expires_at)}"
            if row.state == State.WITHDRAWN:
                state = "não vale mais: algo mudou desde a emissão. Reemita ou cancele"
            where = f" · {row.units}" if row.units else ""
            print(f"{row.email} · {_NAME_OF[row.role]}{where} · {state} · {_DELIVERIES[row.delivery]}")
        if not rows:
            print("Nenhum convite pendente.")


def parse(arguments: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m app.access", description="Unidades e convites.")
    parser.add_argument("--login", required=True, metavar="E-MAIL", help="quem está executando; a senha é pedida")
    parser.add_argument("--company", metavar="NOME", help="só para quem participa de mais de uma")
    commands = parser.add_subparsers(dest="command", required=True)
    creating = commands.add_parser("create-unit", help="cria uma unidade (só o proprietário)")
    creating.add_argument("name")
    inviting = commands.add_parser("invite", help="convida uma pessoa por e-mail")
    inviting.add_argument("email")
    inviting.add_argument("--role", required=True, choices=ROLE_NAMES)
    inviting.add_argument("--unit", action="append", default=[], metavar="NOME", help="repita para mais de uma")
    commands.add_parser("pending", help="lista os convites pendentes e a situação do envio")
    commands.add_parser("cancel", help="cancela um convite pendente").add_argument("email")
    commands.add_parser("reissue", help="envia outro link e inutiliza o anterior").add_argument("email")
    events = commands.add_parser("register-events", help="liga os avisos de venda do Bling (só o proprietário)")
    events.add_argument("account", metavar="CONTA", help="o companyId que o Bling envia nos avisos")
    commands.add_parser("remove-events", help="desliga os avisos de venda do Bling")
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
    except (AccessConfigurationError, BlingConfigurationError, DatabaseConfigurationError) as exc:
        raise SystemExit(f"Configuração: {exc}") from None
    except (
        AccessDenied,
        CommandRefused,
        DatabaseError,
        FactorRefused,
        FactorUnavailable,
        InvalidEmail,
        InvitationRefused,
        PasswordsBusy,
        PromptRefused,
        SecretsUnavailable,
        SessionIncomplete,
        SignInRefused,
        SourceChanged,
        TooManyAttempts,
        UnitRefused,
    ) as exc:
        raise SystemExit(str(exc)) from None


if __name__ == "__main__":
    main()
