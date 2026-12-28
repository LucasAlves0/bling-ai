"""Os computadores em que cada pessoa atua, cada um autorizado por quem administra, em uma unidade.

A pessoa pede no próprio computador, já dentro, e vê um número. Quem administra compara o número, escolhe a unidade e
autoriza. O computador é reconhecido por um código que fica só no cookie dele. O código não substitui a sessão: sem a
pessoa certa dentro, ele não vale nada. Não confunda com o apelido da sessão, que a própria pessoa escreve.
"""

import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from sqlalchemy import func, select, text

from app.access.actions import Action
from app.access.audit import audited
from app.access.context import Identity, company_transaction
from app.access.permissions import AccessDenied, Permission, Role
from app.access.sessions import SessionIncomplete, Step, limits
from app.access.team import TeamChanged, TeamRefused, UnitRef, administering
from app.access.tokens import hash_token, is_token, new_token
from app.config import AccessSettings
from app.database.engine import Database
from app.database.models import CompanyMembership, Computer, Unit, UnitMembership, User

REQUEST_MINUTES = 60
AUTHORIZED_DAYS = 180


class Situation(StrEnum):
    UNKNOWN = "unknown"  # nunca pedido, retirado, vencido, ou de outra pessoa: a mesma resposta
    PENDING = "pending"
    AUTHORIZED = "authorized"


@dataclass(frozen=True)
class ThisComputer:
    situation: Situation
    id: uuid.UUID | None = None
    label: str | None = None
    check_code: str | None = None
    unit: str | None = None
    expires_at: datetime | None = None


@dataclass(frozen=True)
class ComputerView:
    id: uuid.UUID
    person_id: uuid.UUID
    person: str
    label: str
    situation: Situation
    check_code: str | None
    unit: UnitRef | None
    units: tuple[UnitRef, ...]  # onde a pessoa atua: as que podem ser escolhidas
    expires_at: datetime
    seen_at: datetime
    manageable: bool


def _ready(step: str) -> None:
    if (found := Step(step)) is not Step.READY:
        raise SessionIncomplete(found)


async def request_computer(database: Database, settings: AccessSettings, session_token: str, label: str) -> str:
    """O código para o cookie deste computador. O pedido vale uma hora e substitui o anterior da pessoa."""
    label = label.strip()
    if not 1 <= len(label) <= 40 or not label.isprintable():
        raise TeamRefused("O nome do computador precisa ter de 1 a 40 caracteres.")
    token, digest = new_token()
    values = {
        "session": hash_token(session_token),
        "token": digest,
        "label": label,
        "check": f"{secrets.randbelow(1_000_000):06}",
        "minutes": REQUEST_MINUTES,
    }
    call = text("SELECT step FROM request_computer(:session, :token, :label, :check, :minutes, :idle, :seller_idle)")
    async with database.transaction() as session:
        step = await session.scalar(call, values | limits(settings))
    _ready(step)
    return token


async def present_computer(
    database: Database, settings: AccessSettings, session_token: str, token: str | None
) -> ThisComputer:
    """O que este computador é para a pessoa que está nele. Prende o computador à sessão atual dela."""
    if token is None or not is_token(token):
        return ThisComputer(Situation.UNKNOWN)
    call = text("SELECT * FROM present_computer(:session, :token, :idle, :seller_idle)")
    values = {"session": hash_token(session_token), "token": hash_token(token)}
    async with database.transaction() as session:
        found = (await session.execute(call, values | limits(settings))).one()
    _ready(found.step)
    return ThisComputer(
        Situation(found.situation), found.computer, found.label, found.check_code, found.unit, found.expires_at
    )


async def list_computers(database: Database, identity: Identity) -> list[ComputerView]:
    """Os pedidos em aberto primeiro, e os autorizados que ainda valem."""
    computer, member, works = Computer, CompanyMembership, UnitMembership
    async with company_transaction(database, identity) as operation:
        access, session = operation.access, operation.session
        access.require(Permission.MANAGE_PEOPLE)
        rows = await session.execute(
            select(
                computer.id,
                computer.user_id,
                User.name.label("person"),
                computer.label,
                computer.check_code,
                computer.approved_at,
                computer.unit_id,
                computer.expires_at,
                computer.seen_at,
                member.role,
            )
            .join(User, User.id == computer.user_id)
            .join(member, (member.company_id == computer.company_id) & (member.user_id == computer.user_id))
            .where(
                computer.company_id == identity.company_id,
                computer.ended_at.is_(None),
                computer.expires_at > func.clock_timestamp(),
            )
            .order_by(computer.approved_at.is_not(None), func.lower(User.name), computer.requested_at)
        )
        found = rows.all()
        places = await session.execute(
            select(works.user_id, Unit.id, Unit.name)
            .join(Unit, Unit.id == works.unit_id)
            .where(
                works.company_id == identity.company_id,
                works.user_id.in_({row.user_id for row in found}),
                works.deactivated_at.is_(None),
                Unit.deactivated_at.is_(None),
            )
            .order_by(func.lower(Unit.name))
        )
        every = await session.execute(
            select(Unit.id, Unit.name)
            .where(Unit.company_id == identity.company_id, Unit.deactivated_at.is_(None))
            .order_by(func.lower(Unit.name))
        )
    units: dict[uuid.UUID, list[UnitRef]] = {}
    for person, unit_id, name in places:
        units.setdefault(person, []).append(UnitRef(unit_id, name))
    whole = tuple(UnitRef(unit_id, name) for unit_id, name in every)
    views = []
    for row in found:
        mine = whole if row.role in (Role.OWNER, Role.ADMIN) else tuple(units.get(row.user_id, ()))
        authorized = row.approved_at is not None
        views.append(
            ComputerView(
                id=row.id,
                person_id=row.user_id,
                person=row.person,
                label=row.label,
                situation=Situation.AUTHORIZED if authorized else Situation.PENDING,
                check_code=None if authorized else row.check_code,
                unit=next((unit for unit in mine if unit.id == row.unit_id), None),
                units=mine,
                expires_at=row.expires_at,
                seen_at=row.seen_at,
                manageable=access.manages(Role(row.role)),
            )
        )
    return views


async def authorize_computer(database: Database, identity: Identity, computer: uuid.UUID, unit: uuid.UUID) -> None:
    async with administering(
        database, identity, Action.COMPUTER_AUTHORIZED, computer, Permission.MANAGE_PEOPLE
    ) as operation:
        owner = await operation.session.scalar(select(Computer.user_id).where(Computer.id == computer))
        if owner is None or not await operation.session.scalar(select(func.actor_manages(owner))):
            raise AccessDenied()
        outcome = await operation.session.scalar(select(func.authorize_computer(computer, unit, AUTHORIZED_DAYS)))
        if outcome == "no_unit":
            raise TeamRefused("Escolha uma unidade em que a pessoa atua.")
        if outcome != "authorized":
            raise TeamChanged("Este pedido venceu ou já foi atendido. Atualize a página.")


async def remove_computer(database: Database, identity: Identity, computer: uuid.UUID) -> None:
    async with administering(
        database, identity, Action.COMPUTER_REMOVED, computer, Permission.MANAGE_PEOPLE
    ) as operation:
        if not await operation.session.scalar(select(func.remove_computer(computer))):
            raise AccessDenied()


async def leave_computer(database: Database, identity: Identity, computer: uuid.UUID) -> bool:
    """A própria pessoa retira o computador em que está. O banco confere que ele é dela."""
    async with audited(database, identity, Action.COMPUTER_REMOVED, computer) as operation:
        return bool(await operation.session.scalar(select(func.remove_computer(computer))))
