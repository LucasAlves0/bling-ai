"""Revisão e liberação de um banco restaurado: python -m ops.quarantine --help

Um backup é uma fotografia do passado: devolve o acesso de quem saiu ontem e a senha que vazou e já foi trocada.
Por isso o banco restaurado nasce fechado para a API e para o worker (ops/backup.py). `review` mostra quem voltaria
a ter acesso, comparando com o banco de origem quando ele ainda abre. `release` libera em uma transação só, e o que
não foi confirmado fica desativado.

Não existe rota, perfil nem tarefa que libere um banco. Só quem administra o servidor local.
"""

import argparse
import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, NamedTuple

import psycopg

from app.access.actions import AccountAction, Action
from app.access.factor_keys import FactorKeys, FactorUnavailable
from app.config import (
    AccessConfigurationError,
    AdminDatabase,
    DatabaseConfigurationError,
    load_access_settings,
    require_database_settings,
)
from app.database.errors import translate
from app.jobs.mail import EMAIL
from ops import erasures
from ops.backup import MIGRATION_LOCK, check_restored_name, read_mark, write_mark
from ops.provision import REVISIONS, provision_database
from ops.server import OpsError, Server, add_project_option, connect, is_quarantined

_ROLES = {"owner": "Proprietário", "admin": "Administrador", "manager": "Gerente", "seller": "Vendedor"}
_NO_WAY_BACK = "não conseguiria entrar"
_PROCEDURE = "Veja o procedimento em docs/BACKUP.md."
_FORGET = "Informe uma cópia do diário com --erasures ARQUIVO ou apague todas com --forget-private."

_ACCESSES = """
SELECT c.id, c.name, u.id, u.name, u.email, m.role, m.can_view_costs, m.can_curate,
       ARRAY(SELECT n.id FROM unit_memberships l JOIN units n ON n.id = l.unit_id
             WHERE l.company_id = m.company_id AND l.user_id = m.user_id AND n.deactivated_at IS NULL ORDER BY n.id),
       ARRAY(SELECT n.name::text FROM unit_memberships l JOIN units n ON n.id = l.unit_id
             WHERE l.company_id = m.company_id AND l.user_id = m.user_id AND n.deactivated_at IS NULL ORDER BY n.name)
FROM company_memberships m JOIN companies c ON c.id = m.company_id JOIN users u ON u.id = m.user_id
WHERE m.deactivated_at IS NULL AND c.deactivated_at IS NULL AND u.deactivated_at IS NULL
ORDER BY c.name, c.id, array_position(ARRAY['owner', 'admin', 'manager', 'seller'], m.role::text), u.name, u.id
"""
_FACTORS = """
SELECT user_id, id, secret, key_version, created_at, activated_at, last_counter, consecutive_refusals, suspended_at
FROM totp_factors WHERE activated_at IS NOT NULL
"""


@dataclass(frozen=True)
class Access:
    company: uuid.UUID
    company_name: str
    person: uuid.UUID
    name: str
    email: str
    role: str
    costs: bool
    curates: bool
    units: list[uuid.UUID]
    unit_names: list[str]

    def describe(self) -> str:
        extras = [text for text, given in (("vê custos", self.costs), ("faz curadoria", self.curates)) if given]
        units = [f"unidades: {', '.join(self.unit_names)}"] if self.unit_names else []
        return " · ".join([_ROLES[self.role], *units, *extras])


@dataclass(frozen=True)
class State:
    """O que interessa de um dos bancos. `closed`: quando cada empresa, pessoa e unidade foi desativada."""

    accesses: list[Access]
    closed: dict[str, dict[uuid.UUID, datetime | None]]
    emails: dict[uuid.UUID, tuple[str, datetime | None]]
    factors: dict[uuid.UUID, tuple[Any, ...]]
    journal: erasures.Journal | None


class Released(NamedTuple):
    kept: int
    dropped: int
    without_password: list[str]
    erased: tuple[int, int]  # conversas e lembranças apagadas de novo


@dataclass(frozen=True)
class Review:
    lines: list[tuple[Access, str, bool]]  # acesso, observação e se pode ser confirmado
    people: set[uuid.UUID]
    protected: set[uuid.UUID]  # quem tem segundo fator no backup
    reference: State | None
    source: str
    keys: str
    code: str
    private: tuple[int, int]  # conversas e lembranças que o backup tem
    journal: erasures.Journal | None

    @property
    def origin_knows_what_was_erased(self) -> bool:
        """O mesmo diário, que continuou. Um banco recriado, ou um backup de antes do diário, tem outro."""
        origin = self.reference.journal if self.reference else None
        return self.journal is not None and origin is not None and origin.id == self.journal.id


def _read(connection: psycopg.Connection) -> State:
    closed = {
        table: dict(connection.execute(f"SELECT id, deactivated_at FROM {table}").fetchall())  # noqa: S608 (lista fixa)
        for table in ("companies", "users", "units")
    }
    people = connection.execute("SELECT id, email, email_verified_at FROM users").fetchall()
    return State(
        [Access(*row) for row in connection.execute(_ACCESSES).fetchall()],
        closed,
        {person: (email, verified) for person, email, verified in people},
        {row[0]: row[1:] for row in connection.execute(_FACTORS).fetchall()},
        erasures.read(connection),
    )


def _read_reference(server: Server, source: str, restored: State) -> State | None:
    """O banco de origem, se ele ainda servir de comparação. Na dúvida, não serve."""
    try:
        with connect(server.settings, source) as connection:
            connection.read_only = True
            if is_quarantined(connection):
                return None
            found = _read(connection)
    except (OpsError, psycopg.Error):  # não existe, não abre ou está com a estrutura estragada
        return None
    # Um banco de mesmo nome, recriado vazio, diria que ninguém mais tem acesso.
    return found if restored.closed["companies"].keys() <= found.closed["companies"].keys() else None


def _compare(access: Access, now: dict[tuple[uuid.UUID, uuid.UUID], Access]) -> tuple[str, bool]:
    today = now.get((access.company, access.person))
    if today is None:
        return "hoje não tem acesso", False
    if (today.role, today.costs, today.curates, today.units) != (
        access.role,
        access.costs,
        access.curates,
        access.units,
    ):
        return f"hoje é diferente ({today.describe()})", False
    if today.email != access.email:
        return f"igual a hoje, com outro e-mail ({today.email}), que será usado", True
    return "igual a hoje", True


def _factor_problem(factor: tuple[Any, ...] | None, person: uuid.UUID, keys: FactorKeys) -> str | None:
    """Os códigos de emergência serão anulados. Então o aplicativo precisa funcionar, ou a pessoa ficaria de fora."""
    if factor is None:
        return None
    _, secret, version, *_, suspended = factor
    if suspended is not None:
        return "o segundo fator está suspenso"
    try:
        keys.open(person, version, secret)
    except FactorUnavailable:
        return "a chave configurada não abre o segundo fator"
    return None


def _describe_proofs(verified: datetime | None, factor: tuple[Any, ...] | None) -> str:
    """De quando são as provas do backup, para quem confirma saber se elas ainda são as de hoje."""
    email = f"e-mail comprovado em {verified:%d/%m/%Y}" if verified else "e-mail sem comprovação"
    return f"{email}; segundo fator de {factor[4]:%d/%m/%Y}" if factor else f"{email}; sem segundo fator no backup"


def _look(server: Server, connection: psycopg.Connection, source: str, keys: FactorKeys, trust: bool) -> Review:
    versions = [version for (version,) in connection.execute("SELECT version_num FROM public.alembic_version")]
    newest = max(path.stem.split("_")[0] for path in REVISIONS.glob("[0-9]*.py"))
    if versions != [newest]:
        raise OpsError(
            f"O backup é de uma versão anterior do banco. Com POSTGRES_DB={connection.info.dbname}, "
            "rode: python -m alembic upgrade head"
        )
    restored = _read(connection)
    reference = _read_reference(server, source, restored) if trust else None
    lines = []
    now = {(item.company, item.person): item for item in reference.accesses} if reference else {}
    for access in restored.accesses:
        if reference is not None and reference.closed["companies"][access.company] is not None:
            continue  # a empresa foi desativada depois do backup, e volta desativada
        if reference:
            note, allowed = _compare(access, now)
        else:
            _, verified = restored.emails[access.person]
            note, allowed = _describe_proofs(verified, restored.factors.get(access.person)), True
        factors = reference.factors if reference and access.person in reference.emails else restored.factors
        problem = _factor_problem(factors.get(access.person), access.person, keys)
        if allowed and problem:
            note, allowed = f"{note}; {_NO_WAY_BACK}: {problem}", False
        lines.append((access, note, allowed))
    opened = sum(_factor_problem(item, person, keys) is None for person, item in restored.factors.items())
    summary = f"{opened} de {len(restored.factors)}"
    # O código amarra a liberação ao que foi mostrado: se algo mudar no meio, os números já não valem.
    shown = [[str(item.company), str(item.person), item.email, item.describe(), *rest] for item, *rest in lines]
    content = json.dumps([connection.info.dbname, reference is not None, summary, shown])
    code = hashlib.sha256(content.encode()).hexdigest()[:12]
    return Review(
        lines,
        set(restored.emails),
        set(restored.factors),
        reference,
        source,
        summary,
        code,
        erasures.kept(connection),
        restored.journal,
    )


def _enter(server: Server, name: str) -> tuple[psycopg.Connection, dict[str, Any]]:
    check_restored_name(server.settings, name)
    connection = connect(server.settings, name)
    try:
        server.confirm(connection)
        if not is_quarantined(connection):
            raise OpsError(f"O banco {name} não está em quarentena.")
        return connection, read_mark(connection, server, name)
    except BaseException:
        connection.close()
        raise


def review(server: Server, name: str, keys: FactorKeys, *, trust: bool = True) -> Review:
    """Só leitura."""
    connection, mark = _enter(server, name)
    with connection:
        return _look(server, connection, mark["origem"], keys, trust)


def _record(
    connection: psycopg.Connection, company: uuid.UUID, action: Action, resource: uuid.UUID, group: str
) -> None:
    connection.execute(
        "INSERT INTO audit_events (company_id, action, resource_type, resource_id, outcome, correlation_id) "
        "VALUES (%s, %s, %s, %s, 'succeeded', %s)",
        [company, action.value, action.resource.value, resource, group],
    )


def _adopt_today(connection: psycopg.Connection, restored: set[uuid.UUID], today: State) -> None:
    """O que mudou depois do backup e só pode deixar o acesso mais novo ou mais restrito, nunca mais amplo."""
    known = restored & today.emails.keys()
    # Dois endereços podem ter trocado de dono depois do backup. Um de cada vez, o segundo encontraria o seu ocupado.
    connection.execute("UPDATE users SET email = id || '@restaurando.invalid' WHERE id = ANY(%s)", [list(known)])
    for person in known:
        email, verified = today.emails[person]
        connection.execute(
            "UPDATE users SET email = %s, email_verified_at = %s WHERE id = %s "
            "AND (email, email_verified_at) IS DISTINCT FROM (%s, %s)",
            [email, verified, person, email, verified],
        )
        # O aparelho de hoje, e não o que a pessoa pode ter perdido.
        connection.execute("DELETE FROM totp_factors WHERE user_id = %s AND activated_at IS NOT NULL", [person])
        if factor := today.factors.get(person):
            connection.execute(
                "INSERT INTO totp_factors (user_id, id, secret, key_version, created_at, activated_at, last_counter, "
                "consecutive_refusals, suspended_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                [person, *factor],
            )
    # Uma empresa já desativada pode ter ficado só com proprietários de hoje, que o backup não tem. Para ela, a regra
    # de ter um proprietário impediria a restauração; para as ativas, `_check_owners` confere no fim.
    connection.execute("ALTER TABLE users DISABLE TRIGGER keep_an_owner")
    for table in ("units", "users", "companies"):
        for item, moment in today.closed[table].items():
            if moment is not None:
                connection.execute(
                    f"UPDATE {table} SET deactivated_at = %s WHERE id = %s AND deactivated_at IS NULL",  # noqa: S608 (lista fixa)
                    [moment, item],
                )
    connection.execute("ALTER TABLE users ENABLE TRIGGER keep_an_owner")


def _check_owners(connection: psycopg.Connection) -> None:
    """Uma empresa criada e ainda não ativada não tem vínculo nenhum: ela só espera outro convite de ativação."""
    alone = connection.execute(
        "SELECT c.name FROM companies c WHERE c.deactivated_at IS NULL "
        "AND EXISTS (SELECT FROM company_memberships m WHERE m.company_id = c.id) "
        "AND NOT EXISTS (SELECT FROM company_memberships m "
        "JOIN users u ON u.id = m.user_id WHERE m.company_id = c.id AND m.role = 'owner' "
        "AND m.deactivated_at IS NULL AND u.deactivated_at IS NULL)"
    ).fetchone()
    if alone:
        raise OpsError(f"{alone[0]} ficaria sem proprietário. {_PROCEDURE}")


def _list(items: set[int]) -> str:
    return ", ".join(map(str, sorted(items)))


def _check_confirmations(found: Review, keep: set[int], emails: set[int], factors: set[int]) -> None:
    """Sem a origem, saber que alguém trabalha na empresa não diz se o e-mail e o celular do backup ainda são os dela.

    Quem tiver ficado com um endereço ou um aparelho antigo se recuperaria no lugar da pessoa.
    """
    if extra := (emails | factors) - keep:
        raise OpsError(f"Só se confirma o e-mail ou o segundo fator de um acesso que fica: {_list(extra)}.")
    if missing := keep - emails:
        raise OpsError(
            f"Falta confirmar o e-mail destes acessos: {_list(missing)}. Se o endereço não é mais o da pessoa, "
            "deixe o acesso de fora e envie um convite depois."
        )
    protected = {number for number in keep if found.lines[number - 1][0].person in found.protected}
    if missing := protected - factors:
        raise OpsError(
            f"Falta confirmar o segundo fator destes acessos: {_list(missing)}. Se o aparelho não é mais o da pessoa, "
            f"deixe o acesso de fora. {_PROCEDURE}"
        )
    if extra := factors - protected:
        raise OpsError(f"Estes acessos não têm segundo fator no backup: {_list(extra)}.")


def _erase_again(
    connection: psycopg.Connection, found: Review, taken_at: str | None, file: erasures.Journal | None, forget: bool
) -> tuple[int, int]:
    """O que alguém apagou depois do backup não volta. Sem como saber o que foi, nada de privado volta.

    Vale o diário da origem, que está inteiro, ou uma cópia dele. A cópia não sabe do que foi apagado depois dela.
    """
    origin = found.reference.journal if found.reference else None
    whole = found.origin_knows_what_was_erased
    if whole:
        if file or forget:
            raise OpsError("O banco de origem já diz o que foi apagado. Repita sem --erasures e sem --forget-private.")
        gone = erasures.erase_again(connection, origin)
    elif forget:
        gone = erasures.forget_everything(connection)
    elif file is not None:
        if found.journal is None or file.id != found.journal.id:
            raise OpsError(f"O arquivo de exclusões é de outro diário, e não serve a este backup. {_FORGET}")
        if taken_at is None or file.until < datetime.fromisoformat(taken_at):
            raise OpsError(f"O arquivo de exclusões é mais antigo do que o backup. {_FORGET}")
        gone = erasures.erase_again(connection, file)
    elif any(found.private):
        raise OpsError(f"Não há como saber quais conversas e lembranças foram apagadas depois do backup. {_FORGET}")
    else:
        gone = (0, 0)
    if not whole:
        erasures.begin_again(connection)
    # Quem desligou a memória depois do backup não pode tê-la de volta ligada. Cada pessoa liga de novo a sua.
    connection.execute("UPDATE chat_memory SET enabled = false, changed_at = clock_timestamp() WHERE enabled")
    return gone


def release(
    server: Server,
    name: str,
    keys: FactorKeys,
    code: str,
    keep: set[int],
    *,
    trust: bool = True,
    emails: set[int] = frozenset(),
    factors: set[int] = frozenset(),
    erased: erasures.Journal | None = None,
    forget: bool = False,
) -> Released:
    """Abre o banco restaurado, com o que foi retirado ou apagado depois do backup fora dele.

    `emails` e `factors` são de quem a pessoa que opera confirmou, por fora, o endereço e o aparelho. Só sem a origem:
    com ela, valem os de hoje.
    """
    connection, mark = _enter(server, name)
    with connection:  # uma transação: ou o banco abre com tudo revisado, ou continua como estava
        connection.execute("SELECT pg_advisory_xact_lock(%s)", [MIGRATION_LOCK])
        found = _look(server, connection, mark["origem"], keys, trust)
        if found.code != code:
            raise OpsError("A revisão mudou desde que o código foi mostrado. Rode o review de novo.")
        if found.reference is None and trust:
            raise OpsError(
                "Não há um banco de origem confiável para comparar. Confirme os acessos por outro meio e repita, "
                "no review e no release, com --without-reference."
            )
        if trust and (emails or factors):
            raise OpsError("Com o banco de origem, valem o e-mail e o segundo fator de hoje: não há o que confirmar.")
        refused = sorted(number for number in keep if not 1 <= number <= len(found.lines))
        refused += sorted(number for number in keep - set(refused) if not found.lines[number - 1][2])
        if refused:
            raise OpsError(f"Estes números não podem ser confirmados: {', '.join(map(str, refused))}.")
        if not trust:
            _check_confirmations(found, keep, emails, factors)
        kept = [access for number, (access, *_) in enumerate(found.lines, 1) if number in keep]
        dropped = [access for number, (access, *_) in enumerate(found.lines, 1) if number not in keep]
        companies = {access.company: access.company_name for access, *_ in found.lines}
        for company, title in companies.items():
            if not any(access.company == company and access.role == "owner" for access in kept):
                raise OpsError(f"{title} ficaria sem proprietário. {_PROCEDURE}")
        group = str(uuid.uuid4())
        for access in dropped:
            who = [access.company, access.person]
            connection.execute("DELETE FROM unit_memberships WHERE company_id = %s AND user_id = %s", who)
            connection.execute(
                "UPDATE company_memberships SET deactivated_at = now(), can_view_costs = false, can_curate = false "
                "WHERE company_id = %s AND user_id = %s",
                who,
            )
            _record(connection, access.company, Action.MEMBERSHIP_DEACTIVATED, access.person, group)
        if found.reference is not None:
            _adopt_today(connection, found.people, found.reference)
            confirmed = found.people & found.reference.emails.keys()
        else:
            confirmed = {access.person for access in kept}
        _check_owners(connection)
        # O endereço de quem não foi confirmado pode ser hoje de outra pessoa: ele não recupera mais a conta.
        connection.execute(
            "UPDATE users SET email_verified_at = NULL WHERE NOT id = ANY(%s) AND email_verified_at IS NOT NULL",
            [list(confirmed)],
        )
        gone = _erase_again(connection, found, mark.get("criado_em"), erased, forget)
        without_password = _close_old_proofs(connection, group)
        _close_connections(connection)
        # O sinal de um worker do servidor antigo faria o novo parecer no ar antes de iniciar.
        connection.execute("DELETE FROM fila.procrastinate_workers")
        active = connection.execute("SELECT id FROM companies WHERE deactivated_at IS NULL").fetchall()
        for (company,) in active:
            _record(connection, company, Action.COMPANY_RESTORED, company, group)
        provision_database(connection)
        # Sem o resumo do conteúdo, `discard` nunca mais o toma por uma cópia intacta.
        write_mark(connection, server, name, origem=mark["origem"], sha256=mark["sha256"], situacao="liberado")
        return Released(len(kept), len(dropped), without_password, gone)


def _close_connections(connection: psycopg.Connection) -> None:
    """Os segredos não vêm no backup. Cada empresa conecta de novo, e nada de antes serve à autorização nova."""
    for table in ("bling_credentials", "bling_attempts"):
        connection.execute(f"DELETE FROM {table}")  # noqa: S608 (lista fixa)
    connection.execute(
        "UPDATE bling_connections SET generation = generation + 1, version = 0, renewal_id = NULL, "
        "renewal_until = NULL, status = CASE status WHEN 'active' THEN 'reconnect' ELSE status END, "
        "ended_at = coalesce(ended_at, clock_timestamp())"
    )


def _close_old_proofs(connection: psycopg.Connection, group: str) -> list[str]:
    """Nada que provava uma identidade antes da restauração continua valendo sozinho."""
    # As duas primeiras já voltam vazias. A limpeza cobre um backup feito antes de a lista de ops/backup.py crescer.
    for table in ("sessions", "outgoing_emails", "recovery_codes"):
        connection.execute(f"DELETE FROM {table}")  # noqa: S608 (lista fixa)
    connection.execute("DELETE FROM totp_factors WHERE activated_at IS NULL")
    # Todas as senhas serão suspensas: o link é o único caminho, e as recusas já contadas continuam contando.
    connection.execute("UPDATE totp_factors SET codes_saved_at = NULL, reset_suspended_at = NULL")
    cancelled = connection.execute(
        "UPDATE invitations SET status = 'cancelled', closed_at = clock_timestamp() WHERE status = 'pending' "
        "RETURNING company_id, id, invited_by IS NULL"
    ).fetchall()
    for company, invitation, is_activation in cancelled:
        action = Action.ACTIVATION_CANCELLED if is_activation else Action.INVITATION_CANCELLED
        _record(connection, company, action, invitation, group)
    connection.execute(
        "UPDATE fila.procrastinate_jobs SET status = 'cancelled' WHERE task_name = %s AND status IN ('todo', 'doing')",
        [EMAIL],
    )
    suspended = connection.execute(
        "UPDATE user_credentials c SET suspended_at = clock_timestamp() FROM users u "
        "WHERE u.id = c.user_id AND u.email_verified_at IS NOT NULL AND c.suspended_at IS NULL RETURNING u.id"
    ).fetchall()
    for (person,) in suspended:
        connection.execute(
            "INSERT INTO account_events (user_id, action, outcome, correlation_id) VALUES (%s, %s, 'succeeded', %s)",
            [person, AccountAction.PASSWORD_SUSPENDED.value, group],
        )
    # Sem e-mail comprovado não há para onde mandar o link. A senha antiga é apagada, e a nova é definida no
    # terminal, com a pessoa presente (ops.access first-password).
    lost = connection.execute(
        "DELETE FROM user_credentials c USING users u WHERE u.id = c.user_id AND u.email_verified_at IS NULL "
        "RETURNING u.email, u.deactivated_at IS NULL AND EXISTS (SELECT FROM company_memberships m "
        "WHERE m.user_id = u.id AND m.deactivated_at IS NULL)"
    ).fetchall()
    return sorted(email for email, active in lost if active)


# --- linha de comando -----------------------------------------------------------------


def numbers(text: str) -> set[int]:
    """`1,3,5-8`"""
    found: set[int] = set()
    for part in filter(None, (piece.strip() for piece in text.split(","))):
        first, dash, last = part.partition("-")
        if not first.isdecimal() or (dash and not last.isdecimal()) or int(last or first) - int(first) > 10_000:
            raise argparse.ArgumentTypeError("use números, como 1,3,5-8")
        found |= set(range(int(first), int(last or first) + 1))
    return found


def _show(name: str, found: Review, trust: bool) -> None:
    print(f"Banco {name}, em quarentena. Origem do backup: {found.source}.")
    if found.reference is None:
        print(
            "SEM COMPARAÇÃO com o banco de origem. Um acesso listado aqui pode já ter sido retirado: confirme cada um"
        )
        print("com quem responde pela empresa, por outro meio que não uma conta deste banco.")
        print("O e-mail e o segundo fator também são os do dia do backup. Confirme com a própria pessoa, à parte, se o")
        print("endereço ainda é dela e se o celular é o mesmo. Na dúvida, deixe o acesso de fora.")
    else:
        print("Comparado com o banco de origem, como está agora. Só o que é igual a hoje pode ser confirmado.")
    print(f"Segundo fator: a chave configurada abre {found.keys} cadastros.")
    if any(found.private):
        print("Conversas no backup: {}. Lembranças: {}.".format(*found.private), end=" ")
        if found.origin_knows_what_was_erased:
            print("O que foi apagado depois dele será apagado de novo.")
        else:
            print(f"Não se sabe o que foi apagado depois dele. {_FORGET}")
    company = None
    for number, (access, note, allowed) in enumerate(found.lines, 1):
        if access.company != company:
            company = access.company
            print(f"\n{access.company_name} · {company}")
        print(f"  {number if allowed else '-':>3}. {access.name} <{access.email}> · {access.describe()} · {note}")
    option = "" if trust else " --confirm-email NÚMEROS --confirm-factor NÚMEROS --without-reference"
    print("\nPara liberar, informe os números dos acessos que continuam. Os outros ficam desativados:")
    print(f"  python -m ops.quarantine release {name} --review {found.code} --keep NÚMEROS{option}")


def main(arguments: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m ops.quarantine", description="Libera um banco restaurado.")
    add_project_option(parser)
    commands = parser.add_subparsers(dest="command", required=True)
    looking = commands.add_parser("review", help="mostra quem voltaria a ter acesso; não altera nada")
    releasing = commands.add_parser("release", help="libera, mantendo só os acessos confirmados")
    releasing.add_argument("--review", required=True, metavar="CÓDIGO", help="o código mostrado por review")
    releasing.add_argument("--keep", required=True, type=numbers, metavar="NÚMEROS", help="por exemplo: 1,3,5-8")
    for name, what in (("email", "o endereço ainda é da pessoa"), ("factor", "o celular ainda é o da pessoa")):
        releasing.add_argument(
            f"--confirm-{name}", type=numbers, default=set(), metavar="NÚMEROS", help=f"sem a origem: {what}"
        )
    releasing.add_argument("--erasures", type=Path, metavar="ARQUIVO", help="a cópia feita por ops.erasures export")
    releasing.add_argument(
        "--forget-private", action="store_true", help="apaga todas as conversas e lembranças do banco restaurado"
    )
    for command in (looking, releasing):
        command.add_argument("database")
        command.add_argument(
            "--without-reference",
            action="store_true",
            help="não compara: o banco de origem se perdeu ou não é confiável",
        )
    options = parser.parse_args(arguments)
    trust = not options.without_reference
    try:
        keys = load_access_settings().keys()
        server = Server(require_database_settings(AdminDatabase), options.project)
        if options.command == "review":
            _show(options.database, review(server, options.database, keys, trust=trust), trust)
            return
        if options.erasures and options.forget_private:
            raise OpsError("Escolha uma só: --erasures ou --forget-private.")
        erased = erasures.open_file(options.erasures, erasures.load_keys()) if options.erasures else None
        kept, dropped, lost, gone = release(
            server,
            options.database,
            keys,
            options.review,
            options.keep,
            trust=trust,
            emails=options.confirm_email,
            factors=options.confirm_factor,
            erased=erased,
            forget=options.forget_private,
        )
    except (AccessConfigurationError, DatabaseConfigurationError, OpsError) as exc:
        raise SystemExit(str(exc)) from None
    except psycopg.Error as exc:
        error = translate(exc)
        raise SystemExit(f"{error} [{error.diagnosis}] Nada foi alterado.") from None
    print(f"Banco {options.database} liberado: {kept} acessos mantidos e {dropped} desativados.")
    print("Todas as senhas precisam ser redefinidas em Esqueci minha senha. Convites pendentes foram cancelados, e os")
    print("códigos de emergência não valem mais: cada pessoa gera outros depois de entrar.")
    print("Apagadas de novo: {} conversas e {} lembranças. A memória volta desligada para todos.".format(*gone))
    if erased:
        print(f"O diário usado vai até {erased.until:%d/%m/%Y %H:%M} UTC. O que foi apagado depois disso voltou.")
    if lost:
        print("Sem e-mail comprovado. Defina a primeira senha com a pessoa presente, em ops.access first-password:")
        print("  " + "\n  ".join(lost))


if __name__ == "__main__":
    main()
