"""Convites: emitir, cancelar, reemitir, consultar e aceitar.

Emitir e cancelar acontece dentro da empresa, com o perfil de quem convida, que nunca recebe o link: ele
vai só para o e-mail convidado. Aceitar acontece fora da empresa, porque a pessoa ainda não participa: só o
link a identifica, e o banco confere o resto nas funções das migrações 0008, 0009 e 0014.
"""

import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from sqlalchemy import Row, column, func, insert, literal, select, text, update
from sqlalchemy.dialects.postgresql import aggregate_order_by

from app.access import passwords
from app.access.accounts import TooManyAttempts, normalize_email
from app.access.actions import Action
from app.access.audit import audited
from app.access.context import Identity, Operation, company_transaction
from app.access.factor_codes import read_code
from app.access.factor_keys import FactorKeys
from app.access.factors import find_counter
from app.access.permissions import AccessDenied, Permission, Role
from app.access.tokens import hash_token, is_token
from app.database.engine import Database
from app.database.errors import DatabaseFailure
from app.database.models import CompanyMembership, Invitation, InvitationUnit, Unit, User
from app.jobs.mail import queue_mail

logger = logging.getLogger("app.access")

NEEDS_UNIT = frozenset({Role.MANAGER, Role.SELLER})
PENDING = "pending"
NOT_PENDING = "Este convite não está mais pendente, ou não existe."


class InvitationRefused(Exception):
    """Diz a quem convida o que corrigir."""


@dataclass(frozen=True)
class Issued:
    """O convite, sem o link. Quem emite acompanha a situação do envio, e só."""

    id: uuid.UUID
    expires_at: datetime


# --- quem convida ---------------------------------------------------------------------


async def _find_pending(operation: Operation, target: str | uuid.UUID) -> Row | None:
    """`target`: o e-mail, nos comandos, ou o identificador, na página."""
    # O banco só mostra os convites dos perfis que esta pessoa gerencia.
    invitation = Invitation
    chosen = invitation.id == target if isinstance(target, uuid.UUID) else invitation.email == target
    found = select(invitation.id, invitation.role, invitation.email).where(
        invitation.company_id == operation.access.company_id, chosen, invitation.status == PENDING
    )
    return (await operation.session.execute(found)).one_or_none()


async def _close(operation: Operation, invitation_id: uuid.UUID, status: str) -> None:
    """A condição "ainda pendente" decide quem chegou primeiro: este fechamento ou um aceite."""
    closed = await operation.session.execute(
        update(Invitation)
        .where(Invitation.id == invitation_id, Invitation.status == PENDING)
        .values(status=status, closed_at=func.clock_timestamp())
    )
    if closed.rowcount != 1:
        raise InvitationRefused("O convite acabou de ser usado ou encerrado. Consulte a lista de novo.")


async def _resolve_units(operation: Operation, role: Role, units: Sequence[str | uuid.UUID]) -> list[uuid.UUID]:
    """Pelo nome, nos comandos, ou pelo identificador, na página."""
    wanted = {unit if isinstance(unit, uuid.UUID) else unit.strip().lower(): unit for unit in units}
    query = select(func.lower(Unit.name), Unit.id).where(
        Unit.company_id == operation.access.company_id, Unit.deactivated_at.is_(None)
    )
    active = dict((await operation.session.execute(query)).all())
    active |= {unit_id: unit_id for unit_id in active.values()}
    if missing := [shown for key, shown in wanted.items() if key not in active]:
        names = ", ".join(shown.strip() for shown in missing if isinstance(shown, str))
        raise InvitationRefused("Unidade ativa não encontrada nesta empresa" + (f": {names}." if names else "."))
    if role in NEEDS_UNIT and not wanted:
        raise InvitationRefused("Gerentes e vendedores precisam de pelo menos uma unidade.")
    return [active[key] for key in wanted]


async def _require_invitable(operation: Operation, email: str) -> None:
    """Um convite não muda quem já participa, nem alcança quem está acima de quem convida."""
    access, session = operation.access, operation.session
    link = CompanyMembership
    current = await session.scalar(
        select(link.role)
        .join(User, User.id == link.user_id)
        .where(link.company_id == access.company_id, User.email == email)
    )
    if current is not None and not access.manages(Role(current)):
        raise AccessDenied()
    if await session.scalar(select(func.already_participates(email))):
        raise InvitationRefused("Essa pessoa já participa desta empresa.")


async def _create(
    operation: Operation,
    invitation_id: uuid.UUID,
    email: str,
    role: Role,
    units: Sequence[uuid.UUID],
    lifetime: timedelta,
    replaces_id: uuid.UUID | None = None,
) -> Issued:
    access, session = operation.access, operation.session
    expires_at = await session.scalar(select(func.now() + lifetime))
    await session.execute(
        insert(Invitation)
        .inline()
        .values(
            id=invitation_id,
            company_id=access.company_id,
            email=email,
            role=role.value,
            invited_by=access.user_id,
            replaces_id=replaces_id,
            expires_at=expires_at,
        )
    )
    for unit_id in units:
        values = {"invitation_id": invitation_id, "unit_id": unit_id, "company_id": access.company_id}
        await session.execute(insert(InvitationUnit).inline().values(values))
    # Na mesma transação: não existe convite sem envio pedido, nem envio de um convite desfeito.
    message = await session.scalar(select(func.request_invitation_email(invitation_id)))
    if message is None:
        raise InvitationRefused("Já foram pedidos muitos envios hoje. Espere até amanhã e tente de novo.")
    await queue_mail(session, message)
    return Issued(invitation_id, expires_at)


async def issue(
    database: Database,
    identity: Identity,
    email: str,
    role: Role,
    units: Sequence[str | uuid.UUID],
    lifetime: timedelta,
) -> Issued:
    email, invitation_id = normalize_email(email), uuid.uuid4()
    try:
        async with audited(database, identity, Action.INVITATION_ISSUED, invitation_id) as operation:
            access, session = operation.access, operation.session
            access.require(Permission.MANAGE_PEOPLE)
            if not access.manages(role):
                raise AccessDenied()
            chosen = await _resolve_units(operation, role, units)
            await _require_invitable(operation, email)
            # Um convite vencido ocupa o lugar até alguém emitir outro.
            await session.execute(
                update(Invitation)
                .where(
                    Invitation.company_id == access.company_id,
                    Invitation.email == email,
                    Invitation.status == PENDING,
                    Invitation.expires_at <= func.now(),
                )
                .values(status="expired", closed_at=func.clock_timestamp())
            )
            return await _create(operation, invitation_id, email, role, chosen, lifetime)
    except DatabaseFailure as exc:
        if exc.constraint == "uq_invitations_one_pending":
            raise InvitationRefused("Já existe um convite pendente para esse e-mail. Cancele ou reemita.") from None
        raise


def _target(target: str | uuid.UUID) -> str | uuid.UUID:
    return target if isinstance(target, uuid.UUID) else normalize_email(target)


async def _pending_id(database: Database, identity: Identity, target: str | uuid.UUID) -> uuid.UUID | None:
    async with company_transaction(database, identity) as operation:
        found = await _find_pending(operation, target)
    return found.id if found else None


async def cancel(database: Database, identity: Identity, target: str | uuid.UUID) -> None:
    pending = await _pending_id(database, identity, _target(target))
    async with audited(database, identity, Action.INVITATION_CANCELLED, pending) as operation:
        operation.access.require(Permission.MANAGE_PEOPLE)
        if pending is None:
            raise InvitationRefused(NOT_PENDING)
        await _close(operation, pending, "cancelled")


async def reissue(database: Database, identity: Identity, target: str | uuid.UUID, lifetime: timedelta) -> Issued:
    """Um envio novo, com o mesmo perfil e as mesmas unidades. O link anterior deixa de valer."""
    target, invitation_id = _target(target), uuid.uuid4()
    async with audited(database, identity, Action.INVITATION_REISSUED, invitation_id) as operation:
        access, session = operation.access, operation.session
        access.require(Permission.MANAGE_PEOPLE)
        pending = await _find_pending(operation, target)
        if pending is None:
            raise InvitationRefused(NOT_PENDING)
        role, email = Role(pending.role), pending.email
        if not access.manages(role):
            raise AccessDenied()
        await _require_invitable(operation, email)
        names = await session.scalars(
            select(Unit.name)
            .join(InvitationUnit, InvitationUnit.unit_id == Unit.id)
            .where(InvitationUnit.invitation_id == pending.id)
        )
        units = await _resolve_units(operation, role, names.all())
        await _close(operation, pending.id, "replaced")
        return await _create(operation, invitation_id, email, role, units, lifetime, replaces_id=pending.id)


async def list_pending(database: Database, identity: Identity) -> Sequence[Row]:
    """Com a situação que o link mostraria agora, e não só o que está gravado."""
    async with company_transaction(database, identity) as operation:
        operation.access.require(Permission.MANAGE_PEOPLE)
        units = (
            select(func.string_agg(Unit.name, aggregate_order_by(literal(", "), Unit.name)))
            .join(InvitationUnit, InvitationUnit.unit_id == Unit.id)
            .where(InvitationUnit.invitation_id == Invitation.id)
            .scalar_subquery()
        )
        states = func.pending_states()
        states = states.table_valued(column("invitation_id"), column("state"), column("delivery")).alias("states")
        query = (
            select(
                Invitation.id,
                Invitation.email,
                Invitation.role,
                units.label("units"),
                Invitation.expires_at,
                states.c.state,
                states.c.delivery,
            )
            .join(states, states.c.invitation_id == Invitation.id)
            .where(Invitation.company_id == identity.company_id, Invitation.status == PENDING)
            .order_by(Invitation.expires_at, Invitation.id)
        )
        return (await operation.session.execute(query)).all()


# --- quem foi convidado ----------------------------------------------------------------


class Delivery(StrEnum):
    """O que se sabe do envio. SENT é "o servidor de e-mail aceitou", e não "a pessoa recebeu"."""

    WAITING = "waiting"
    SENT = "sent"
    FAILED = "failed"
    UNKNOWN = "unknown"  # pedido há mais de meia hora, sem resultado: o worker pode estar parado


class State(StrEnum):
    """O que aconteceu com o convite. Os valores são os das funções do banco."""

    PENDING = "pending"
    INVALID = "invalid"
    EXPIRED = "expired"
    CANCELLED = "cancelled"
    USED = "used"
    WITHDRAWN = "withdrawn"
    REFUSED = "refused"
    ACCEPTED = "accepted"
    CONFLICT = "conflict"
    # A senha está certa, e a conta tem o segundo fator. O convite continua valendo.
    FACTOR_REQUIRED = "factor_required"
    FACTOR_REUSED = "factor_reused"
    FACTOR_REFUSED = "factor_refused"
    FACTOR_SUSPENDED = "factor_suspended"


@dataclass(frozen=True)
class Preview:
    state: State
    company: str | None = None
    role: Role | None = None
    units: tuple[str, ...] = ()
    email: str | None = None
    expires_at: datetime | None = None


async def preview(database: Database, token: str) -> Preview:
    """Só leitura: abrir o link não gasta o convite."""
    if not is_token(token):
        return Preview(State.INVALID)
    async with database.transaction() as session:
        row = (await session.execute(text("SELECT * FROM view_invitation(:token)"), {"token": hash_token(token)})).one()
    if row.state != PENDING:
        return Preview(State(row.state))
    return Preview(State.PENDING, row.company, Role(row.role), tuple(row.units), row.email, row.expires_at)


async def accept(
    database: Database,
    token: str,
    password: str,
    name: str | None = None,
    *,
    keys: FactorKeys | None = None,
    code: str = "",
) -> State:
    """Com `name`, é o primeiro acesso e a senha é nova. Sem ele, a senha é a que a pessoa já usa, e `code`, o
    código do aplicativo, se ela tiver o segundo fator.

    PasswordRejected, TooManyAttempts e PasswordsBusy dizem o que fazer.
    """
    invitation = await preview(database, token)
    # O que perdeu a validade antes da hora segue adiante, para o banco registrar a tentativa.
    if invitation.state not in (State.PENDING, State.WITHDRAWN):
        return invitation.state
    if name is not None:
        password = passwords.check_policy(password, invitation.email or "", name, invitation.company or "")
    correlation = uuid.uuid4()
    values = {"token": hash_token(token), "correlation": correlation}
    with passwords.slot():
        async with database.transaction() as session:
            attempt = (
                await session.execute(text("SELECT * FROM begin_acceptance(:token, :correlation)"), values)
            ).one()
        if attempt.state == "wait":
            raise TooManyAttempts(attempt.wait_seconds)
        if attempt.state != "ready":
            return State(attempt.state)
        new_hash = verified = counter = None
        if name is not None:
            new_hash = await passwords.hash_password(password)
        elif await passwords.verify_password(attempt.password_hash, password):
            verified = attempt.password_hash
            presented = read_code(code)
            if attempt.factor and presented and presented.digits:
                counter = find_counter(keys or FactorKeys({}), attempt, presented)
    try:
        async with database.transaction() as session:
            statement = text(
                "SELECT * FROM accept_invitation(:token, :name, :new_hash, :verified, :correlation, :factor, :counter)"
            )
            given = {
                **values,
                "name": name,
                "new_hash": new_hash,
                "verified": verified,
                # Sem um código digitado, o banco responde que ele falta, e só se a senha estiver certa.
                "factor": attempt.factor if code else None,
                "counter": counter,
            }
            found = (await session.execute(statement, given)).one()
            for message in found.messages:  # a senha ou o aplicativo chegou ao teto de recusas: o titular é avisado
                await queue_mail(session, message)
    except DatabaseFailure as exc:
        # A mesma pessoa aceitou dois convites no mesmo instante: nada foi gravado neste.
        if exc.sqlstate in ("23505", "40P01"):
            return State.CONFLICT
        # Tudo já foi validado: o que sobra é um defeito, e não algo que a pessoa possa corrigir.
        exc.internal = True
        raise
    result = State(found.outcome)
    if result is not State.ACCEPTED:
        logger.warning("Convite não aceito: %s correlacao=%s", result, correlation)
    return result
