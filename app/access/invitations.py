"""Convites: emitir, cancelar, reemitir, consultar e aceitar.

Emitir e cancelar acontece dentro da empresa, com o perfil de quem convida. Aceitar acontece fora
dela, porque a pessoa ainda não participa: só o link a identifica, e o banco confere o resto nas
funções das migrações 0008 e 0009.
"""

import hashlib
import logging
import re
import secrets
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum

from sqlalchemy import Row, column, func, insert, literal, select, text, update
from sqlalchemy.dialects.postgresql import aggregate_order_by

from app.access import passwords
from app.access.accounts import TooManyAttempts, normalize_email
from app.access.actions import Action
from app.access.audit import audited
from app.access.context import Identity, Operation, company_transaction
from app.access.permissions import AccessDenied, Permission, Role
from app.database.engine import Database
from app.database.errors import DatabaseFailure
from app.database.models import CompanyMembership, Invitation, InvitationUnit, Unit, User

logger = logging.getLogger("app.access")

NEEDS_UNIT = frozenset({Role.MANAGER, Role.SELLER})
PENDING = "pending"
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")


class InvitationRefused(Exception):
    """Diz a quem convida o que corrigir."""


@dataclass(frozen=True)
class Issued:
    id: uuid.UUID
    expires_at: datetime
    # Fora do repr: um objeto acaba em logs e mensagens de erro sem ninguém pedir.
    token: str = field(repr=False)

    def link(self, public_url: str) -> str:
        """Depois do "#", o navegador não envia o código ao servidor, então nenhum log o recebe."""
        return f"{public_url}/convite#{self.token}"


def new_token() -> tuple[str, bytes]:
    """O código do link e o hash que fica no banco. Com 256 bits aleatórios, SHA-256 basta."""
    token = secrets.token_urlsafe(32)
    return token, hash_token(token)


def hash_token(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


# --- quem convida ---------------------------------------------------------------------


async def _find_pending(operation: Operation, email: str) -> Row | None:
    # O banco só mostra os convites dos perfis que esta pessoa gerencia.
    invitation = Invitation
    found = select(invitation.id, invitation.role).where(
        invitation.company_id == operation.access.company_id, invitation.email == email, invitation.status == PENDING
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


async def _resolve_units(operation: Operation, role: Role, names: Sequence[str]) -> list[uuid.UUID]:
    wanted = {name.strip().lower(): name.strip() for name in names}
    query = select(func.lower(Unit.name), Unit.id).where(
        Unit.company_id == operation.access.company_id, Unit.deactivated_at.is_(None)
    )
    active = dict((await operation.session.execute(query)).all())
    if missing := [shown for key, shown in wanted.items() if key not in active]:
        raise InvitationRefused(f"Unidade ativa não encontrada nesta empresa: {', '.join(missing)}.")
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
    token, token_hash = new_token()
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
            token_hash=token_hash,
            expires_at=expires_at,
        )
    )
    for unit_id in units:
        values = {"invitation_id": invitation_id, "unit_id": unit_id, "company_id": access.company_id}
        await session.execute(insert(InvitationUnit).inline().values(values))
    return Issued(invitation_id, expires_at, token)


async def issue(
    database: Database, identity: Identity, email: str, role: Role, units: Sequence[str], lifetime: timedelta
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


async def _pending_id(database: Database, identity: Identity, email: str) -> uuid.UUID | None:
    async with company_transaction(database, identity) as operation:
        found = await _find_pending(operation, email)
    return found.id if found else None


async def cancel(database: Database, identity: Identity, email: str) -> None:
    pending = await _pending_id(database, identity, normalize_email(email))
    async with audited(database, identity, Action.INVITATION_CANCELLED, pending) as operation:
        operation.access.require(Permission.MANAGE_PEOPLE)
        if pending is None:
            raise InvitationRefused("Não há convite pendente para esse e-mail.")
        await _close(operation, pending, "cancelled")


async def reissue(database: Database, identity: Identity, email: str, lifetime: timedelta) -> Issued:
    """Um link novo, com o mesmo perfil e as mesmas unidades. O anterior deixa de valer."""
    email, invitation_id = normalize_email(email), uuid.uuid4()
    async with audited(database, identity, Action.INVITATION_REISSUED, invitation_id) as operation:
        access, session = operation.access, operation.session
        access.require(Permission.MANAGE_PEOPLE)
        pending = await _find_pending(operation, email)
        if pending is None:
            raise InvitationRefused("Não há convite pendente para esse e-mail.")
        role = Role(pending.role)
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
        states = func.pending_states().table_valued(column("invitation_id"), column("state")).alias("states")
        query = (
            select(
                Invitation.email,
                Invitation.role,
                units.label("units"),
                Invitation.expires_at,
                states.c.state,
            )
            .join(states, states.c.invitation_id == Invitation.id)
            .where(Invitation.company_id == identity.company_id, Invitation.status == PENDING)
            .order_by(Invitation.expires_at, Invitation.id)
        )
        return (await operation.session.execute(query)).all()


# --- quem foi convidado ----------------------------------------------------------------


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
    if not _TOKEN.fullmatch(token):
        return Preview(State.INVALID)
    async with database.transaction() as session:
        row = (await session.execute(text("SELECT * FROM view_invitation(:token)"), {"token": hash_token(token)})).one()
    if row.state != PENDING:
        return Preview(State(row.state))
    return Preview(State.PENDING, row.company, Role(row.role), tuple(row.units), row.email, row.expires_at)


async def accept(database: Database, token: str, password: str, name: str | None = None) -> State:
    """Com `name`, é o primeiro acesso e a senha é nova. Sem ele, a senha é a que a pessoa já usa.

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
        new_hash = verified = None
        if name is not None:
            new_hash = await passwords.hash_password(password)
        elif await passwords.verify_password(attempt.password_hash, password):
            verified = attempt.password_hash
    try:
        async with database.transaction() as session:
            result = await session.scalar(
                text("SELECT finish_acceptance(:token, :name, :new_hash, :verified, :correlation)"),
                {**values, "name": name, "new_hash": new_hash, "verified": verified},
            )
    except DatabaseFailure as exc:
        # A mesma pessoa aceitou dois convites no mesmo instante: nada foi gravado neste.
        if exc.sqlstate in ("23505", "40P01"):
            return State.CONFLICT
        # Tudo já foi validado: o que sobra é um defeito, e não algo que a pessoa possa corrigir.
        exc.internal = True
        raise
    if result != State.ACCEPTED:
        logger.warning("Convite não aceito: %s correlacao=%s", State(result), correlation)
    return State(result)
