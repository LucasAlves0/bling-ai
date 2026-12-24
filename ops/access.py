"""Primeiro proprietário e primeira senha: python -m ops.access --help

Só para quem opera o computador do banco: usa o papel de migração e confere o servidor antes. Não
recupera senha nem substitui um proprietário ativo; quem já tem senha não é alcançado por aqui.
"""

import argparse
import uuid
from datetime import datetime, timedelta

import psycopg
from psycopg.errors import UniqueViolation

from app.access.__main__ import show_issued
from app.access.accounts import InvalidEmail, normalize_email
from app.access.actions import Action
from app.access.invitations import Issued
from app.access.passwords import PasswordRejected, check_policy, compute_hash
from app.access.prompt import PromptRefused, ask_new_password
from app.config import (
    AccessConfigurationError,
    DatabaseConfigurationError,
    MigrationDatabase,
    load_access_settings,
    require_database_settings,
)
from app.database.errors import translate
from app.jobs.mail import queue_mail_from_ops
from ops.server import OpsError, Server, add_project_option, connect, refuse_quarantined

_COMPANIES = """
SELECT c.id, c.name, i.expires_at, i.expires_at <= now() AS expired, EXISTS (
    SELECT FROM company_memberships m JOIN users u ON u.id = m.user_id
    WHERE m.company_id = c.id AND m.role = 'owner' AND m.deactivated_at IS NULL AND u.deactivated_at IS NULL) AS owned
FROM companies c LEFT JOIN invitations i
    ON i.company_id = c.id AND i.status = 'pending' AND i.invited_by IS NULL
WHERE c.deactivated_at IS NULL
ORDER BY c.name, c.id
"""


_CONNECTED_COMPANY = (
    "Para ligar uma delas ao Bling neste servidor, ponha o identificador em ACCESS_BLING_COMPANY e reinicie a API."
)


def _record(connection: psycopg.Connection, company: uuid.UUID, action: Action, resource: uuid.UUID) -> None:
    """Sem pessoa: `recorded_by` mostra que foi um comando local."""
    connection.execute(
        "INSERT INTO audit_events (company_id, action, resource_type, resource_id, outcome, correlation_id) "
        "VALUES (%s, %s, %s, %s, 'succeeded', gen_random_uuid())",
        [company, action.value, action.resource.value, resource],
    )


def active_companies(connection: psycopg.Connection) -> list[tuple[uuid.UUID, str, datetime | None, bool, bool]]:
    return connection.execute(_COMPANIES).fetchall()


def _select_company(connection: psycopg.Connection, wanted: str) -> uuid.UUID:
    """Bloqueia a empresa e confere de novo: dois comandos ao mesmo tempo passam um de cada vez."""
    try:
        found = connection.execute("SELECT id FROM companies WHERE id = %s", [uuid.UUID(wanted)]).fetchall()
    except ValueError:
        found = connection.execute("SELECT id FROM companies WHERE lower(name) = lower(%s)", [wanted]).fetchall()
    if len(found) > 1:
        raise OpsError("Há mais de uma empresa com esse nome. Use o identificador mostrado por: companies")
    if not found:
        raise OpsError("Empresa não encontrada. Veja as que podem ser ativadas com: companies")
    company = found[0][0]
    connection.execute("SELECT FROM companies WHERE id = %s FOR NO KEY UPDATE", [company])
    if company not in {found for found, *_, owned in active_companies(connection) if not owned}:
        raise OpsError("Essa empresa está desativada ou já tem proprietário ativo. Nada foi alterado.")
    return company


def _pending(connection: psycopg.Connection, company: uuid.UUID) -> tuple[uuid.UUID, str, bool] | None:
    return connection.execute(
        "SELECT id, email, expires_at <= now() FROM invitations "
        "WHERE company_id = %s AND status = 'pending' AND invited_by IS NULL FOR UPDATE",
        [company],
    ).fetchone()


def _close(connection: psycopg.Connection, invitation: uuid.UUID, status: str) -> None:
    connection.execute(
        "UPDATE invitations SET status = %s, closed_at = clock_timestamp() WHERE id = %s", [status, invitation]
    )


def _issue(
    connection: psycopg.Connection,
    company: uuid.UUID,
    email: str,
    lifetime: timedelta,
    action: Action = Action.ACTIVATION_ISSUED,
    replaces: uuid.UUID | None = None,
) -> Issued:
    created = connection.execute(
        "INSERT INTO invitations (company_id, email, role, expires_at, replaces_id) "
        "VALUES (%s, %s, 'owner', now() + %s, %s) RETURNING id, expires_at",
        [company, email, lifetime, replaces],
    ).fetchone()
    _record(connection, company, action, created[0])
    # Quem opera o computador também não vê o link: só quem lê a caixa pode ativar a empresa.
    message = connection.execute(
        "SELECT queue_email('invitation', NULL, id, email, expires_at) FROM invitations WHERE id = %s", [created[0]]
    ).fetchone()[0]
    if message is None:
        raise OpsError("Já foram pedidos muitos envios para esse e-mail hoje. Nada foi alterado.")
    queue_mail_from_ops(connection, message)
    return Issued(*created)


def create_company(connection: psycopg.Connection, name: str, email: str, lifetime: timedelta) -> Issued:
    name = name.strip()
    if not 0 < len(name) <= 120 or not name.isprintable():
        raise OpsError("O nome da empresa precisa ter de 1 a 120 caracteres.")
    if connection.execute("SELECT 1 FROM companies WHERE lower(name) = lower(%s)", [name]).fetchone():
        raise OpsError("Já existe uma empresa com esse nome. Se ela não tem proprietário, use: activate")
    company = connection.execute("INSERT INTO companies (name) VALUES (%s) RETURNING id", [name]).fetchone()[0]
    _record(connection, company, Action.COMPANY_CREATED, company)
    return _issue(connection, company, email, lifetime)


def activate(connection: psycopg.Connection, wanted: str, email: str, lifetime: timedelta) -> Issued:
    company = _select_company(connection, wanted)
    if pending := _pending(connection, company):
        invitation, _, expired = pending
        if not expired:
            raise OpsError("Já existe uma ativação pendente. Use reissue para enviar outro link, ou cancel.")
        _close(connection, invitation, "expired")
    try:
        return _issue(connection, company, email, lifetime)
    except UniqueViolation:
        raise OpsError("Já existe um convite pendente para esse e-mail nesta empresa.") from None


def reissue(connection: psycopg.Connection, wanted: str, lifetime: timedelta) -> Issued:
    company = _select_company(connection, wanted)
    pending = _pending(connection, company)
    if pending is None:
        raise OpsError("Não há ativação pendente nesta empresa. Use: activate")
    _close(connection, pending[0], "replaced")
    return _issue(connection, company, pending[1], lifetime, Action.ACTIVATION_REISSUED, pending[0])


def cancel(connection: psycopg.Connection, wanted: str) -> None:
    company = _select_company(connection, wanted)
    pending = _pending(connection, company)
    if pending is None:
        raise OpsError("Não há ativação pendente nesta empresa.")
    _close(connection, pending[0], "cancelled")
    _record(connection, company, Action.ACTIVATION_CANCELLED, pending[0])


def person_without_password(connection: psycopg.Connection, email: str) -> tuple[uuid.UUID, str, list[str]]:
    found = connection.execute(
        "SELECT u.id, u.name, u.deactivated_at IS NULL, "
        "EXISTS (SELECT FROM user_credentials c WHERE c.user_id = u.id), "
        "ARRAY(SELECT c.name::text FROM company_memberships m JOIN companies c ON c.id = m.company_id "
        "      WHERE m.user_id = u.id ORDER BY c.name) "
        "FROM users u WHERE u.email = %s",
        [email],
    ).fetchone()
    if found is None or not found[4]:
        raise OpsError("Não há cadastro com esse e-mail em nenhuma empresa. Pessoas novas entram por convite.")
    if not found[2]:
        raise OpsError("Essa pessoa está bloqueada. Este comando não desfaz um bloqueio.")
    if found[3]:
        raise OpsError("Essa pessoa já tem senha. Este comando não troca nem recupera senhas.")
    return found[0], found[1], found[4]


def set_first_password(connection: psycopg.Connection, email: str, password: str) -> None:
    connection.execute("SELECT FROM users WHERE email = %s FOR UPDATE", [email])
    person, name, companies = person_without_password(connection, email)
    hashed = compute_hash(check_policy(password, email, name, *companies))
    connection.execute("INSERT INTO user_credentials (user_id, password_hash) VALUES (%s, %s)", [person, hashed])
    linked = connection.execute("SELECT company_id FROM company_memberships WHERE user_id = %s", [person]).fetchall()
    for (company,) in linked:  # cada empresa vê o fato na própria trilha, sem citar as outras
        _record(connection, company, Action.ACCOUNT_ACTIVATED, person)


def parse(arguments: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m ops.access", description="Primeiro proprietário e primeira senha.")
    add_project_option(parser)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("companies", help="empresas ativas, com o identificador de cada uma")
    creating = commands.add_parser("create-company", help="cria uma empresa e envia a ativação ao proprietário")
    creating.add_argument("company", metavar="nome")
    activating = commands.add_parser("activate", help="envia a ativação de uma empresa sem proprietário ativo")
    activating.add_argument("company", metavar="empresa")
    for command in (creating, activating):
        command.add_argument("--owner", required=True, metavar="E-MAIL")
    for name, explanation in (("reissue", "envia outro link de ativação"), ("cancel", "cancela a ativação pendente")):
        commands.add_parser(name, help=explanation).add_argument("company", metavar="empresa")
    first = commands.add_parser("first-password", help="primeira senha de um cadastro antigo, digitada pela pessoa")
    first.add_argument("email")
    return parser.parse_args(arguments)


def execute(server: Server, options: argparse.Namespace) -> None:
    settings = load_access_settings()
    lifetime, issued = timedelta(hours=settings.activation_hours), None
    if options.command == "first-password":
        email = normalize_email(options.email)
        with connect(server.settings) as connection:
            server.confirm(connection)
            refuse_quarantined(connection)
            _, name, companies = person_without_password(connection, email)
        # Fora da transação: a pessoa pode demorar a digitar.
        print(f"Cadastro de {name}, em: {', '.join(companies)}. Confira a identidade antes de continuar.")
        password = ask_new_password()
        with connect(server.settings) as connection:
            server.confirm(connection)
            refuse_quarantined(connection)
            set_first_password(connection, email, password)
        print("Senha definida.")
        return
    with connect(server.settings) as connection:
        server.confirm(connection)
        refuse_quarantined(connection)
        if options.command == "companies":
            rows = active_companies(connection)
            for company, name, expires_at, expired, owned in rows:
                activation = (
                    "sem ativação" if expires_at is None else f"ativação {'vencida' if expired else 'pendente'}"
                )
                print(f"{company} · {name} · {'com proprietário' if owned else activation}")
            print(_CONNECTED_COMPANY if rows else "Nenhuma empresa ativa.")
        elif options.command == "create-company":
            issued = create_company(connection, options.company, normalize_email(options.owner), lifetime)
        elif options.command == "activate":
            issued = activate(connection, options.company, normalize_email(options.owner), lifetime)
        elif options.command == "reissue":
            issued = reissue(connection, options.company, lifetime)
        else:
            cancel(connection, options.company)
            print("Ativação cancelada.")
    if issued is not None:  # só depois de confirmado
        show_issued(issued)


def main(arguments: list[str] | None = None) -> None:
    options = parse(arguments)
    try:
        execute(Server(require_database_settings(MigrationDatabase), options.project), options)
    except (AccessConfigurationError, DatabaseConfigurationError) as exc:
        raise SystemExit(f"Configuração: {exc}") from None
    except (InvalidEmail, OpsError, PasswordRejected, PromptRefused) as exc:
        raise SystemExit(str(exc)) from None
    except psycopg.Error as exc:
        error = translate(exc)
        raise SystemExit(f"{error} [{error.diagnosis}]") from None


if __name__ == "__main__":
    main()
