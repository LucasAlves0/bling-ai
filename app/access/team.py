"""A equipe de uma empresa: quem participa, com qual perfil, em quais unidades, e o fim do acesso.

Tudo aqui muda o VÍNCULO com uma empresa. A pessoa, a senha e as outras empresas dela não são assunto de quem
administra esta, e nenhuma resposta diz que elas existem.
"""

import uuid
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum

from sqlalchemy import ColumnElement, and_, case, exists, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert as upsert
from sqlalchemy.ext.asyncio import AsyncSession

from app.access.actions import Action
from app.access.audit import Subject, audited, record
from app.access.context import Identity, Operation, company_transaction, load_access
from app.access.invitations import NEEDS_UNIT
from app.access.permissions import OPTIONAL, Access, AccessDenied, Permission, Role
from app.access.sessions import limits
from app.config import AccessSettings
from app.database.engine import Database
from app.database.errors import DatabaseFailure
from app.database.models import CompanyMembership, Unit, UnitMembership, User

PAGE = 20


class TeamRefused(Exception):
    """Diz o que corrigir."""


class TeamChanged(TeamRefused):
    """O que está na tela já não é o que está gravado. Nada foi feito."""

    def __init__(
        self,
        message: str = "Este acesso mudou depois que a página o carregou. Confira a situação atual e tente de novo.",
    ) -> None:
        super().__init__(message)


class Situation(StrEnum):
    ACTIVE = "active"
    INACTIVE = "inactive"


@dataclass(frozen=True)
class UnitRef:
    id: uuid.UUID
    name: str


@dataclass(frozen=True)
class Member:
    id: uuid.UUID
    name: str
    email: str | None  # None: trocou de endereço depois de sair, e o novo não é desta empresa
    role: Role
    active: bool
    units: tuple[UnitRef, ...]  # só as ativas
    costs: bool
    curation: bool
    since: datetime
    version: datetime  # muda a cada alteração do vínculo ou das unidades dele
    manageable: bool  # por quem está perguntando


@dataclass(frozen=True)
class Desired:
    """O acesso inteiro, como deve ficar. Mandar só a diferença esconderia uma mudança feita por outra pessoa."""

    role: Role
    units: frozenset[uuid.UUID]
    costs: bool = False
    curation: bool = False


# --- consultas ------------------------------------------------------------------------


def _contains(value: str) -> str:
    """O texto digitado, sem que % e _ valham como curingas."""
    for special in ("\\", "%", "_"):
        value = value.replace(special, f"\\{special}")
    return f"%{value}%"


def _known_email() -> ColumnElement[bool]:
    """Quem administra vê o endereço de quem está na empresa e, de quem saiu, só o do tempo em que estava.

    A pessoa continua dona da conta. Trocar o endereço comprova o novo, e a data da comprovação diz qual é o caso.
    """
    left, proven = CompanyMembership.deactivated_at, User.email_verified_at
    return or_(left.is_(None), proven.is_(None), proven <= left)


def _works_in(unit: ColumnElement[bool]) -> ColumnElement[bool]:
    link = UnitMembership
    return exists().where(
        link.company_id == CompanyMembership.company_id,
        link.user_id == CompanyMembership.user_id,
        link.deactivated_at.is_(None),
        unit,
    )


async def _units_of(session: AsyncSession, people: Sequence[uuid.UUID]) -> dict[uuid.UUID, list[UnitRef]]:
    found: dict[uuid.UUID, list[UnitRef]] = {person: [] for person in people}
    rows = await session.execute(
        select(UnitMembership.user_id, Unit.id, Unit.name)
        .join(Unit, Unit.id == UnitMembership.unit_id)
        .where(
            UnitMembership.company_id == func.actor_company(),
            UnitMembership.user_id.in_(people),
            UnitMembership.deactivated_at.is_(None),
            Unit.deactivated_at.is_(None),
        )
        .order_by(func.lower(Unit.name))
    )
    for person, unit_id, name in rows:
        found[person].append(UnitRef(unit_id, name))
    return found


async def _members(operation: Operation, *conditions, limit: int, offset: int = 0) -> list[Member]:
    link, access, session = CompanyMembership, operation.access, operation.session
    query = (
        select(
            User.id,
            User.name,
            case((_known_email(), User.email)).label("email"),
            link.role,
            link.deactivated_at,
            link.can_view_costs,
            link.can_curate,
            link.access_since,
            link.updated_at,
        )
        .join(User, User.id == link.user_id)
        .where(link.company_id == access.company_id, *conditions)
        .order_by(func.lower(User.name), User.id)
        .limit(limit)
        .offset(offset)
    )
    rows = (await session.execute(query)).all()
    units = await _units_of(session, [row.id for row in rows])
    return [
        Member(
            id=row.id,
            name=row.name,
            email=row.email,
            role=Role(row.role),
            active=row.deactivated_at is None,
            units=tuple(units[row.id]) if row.deactivated_at is None else (),
            costs=row.can_view_costs,
            curation=row.can_curate,
            since=row.access_since,
            version=row.updated_at,
            manageable=row.id != access.user_id and access.manages(Role(row.role)),
        )
        for row in rows
    ]


async def list_people(
    database: Database,
    identity: Identity,
    *,
    search: str = "",
    situation: Situation | None = None,
    role: Role | None = None,
    unit: uuid.UUID | None = None,
    page: int = 1,
) -> tuple[list[Member], int, Access]:
    link = CompanyMembership
    conditions = []
    if search := search.strip():
        pattern = _contains(search)
        address = and_(_known_email(), User.email.ilike(pattern, escape="\\"))
        conditions.append(or_(User.name.ilike(pattern, escape="\\"), address))
    if situation is not None:
        active = link.deactivated_at.is_(None)
        conditions.append(active if situation is Situation.ACTIVE else ~active)
    if role is not None:
        conditions.append(link.role == role.value)
    if unit is not None:
        conditions.append(_works_in(UnitMembership.unit_id == unit))
    async with company_transaction(database, identity) as operation:
        operation.access.require(Permission.MANAGE_PEOPLE)
        count = (
            select(func.count())
            .select_from(link)
            .join(User, User.id == link.user_id)
            .where(link.company_id == identity.company_id, *conditions)
        )
        total = await operation.session.scalar(count)
        people = await _members(operation, *conditions, limit=PAGE, offset=(page - 1) * PAGE)
        return people, total, operation.access


async def get_person(database: Database, identity: Identity, person: uuid.UUID) -> Member:
    async with company_transaction(database, identity) as operation:
        operation.access.require(Permission.MANAGE_PEOPLE)
        return await _member(operation, person)


async def _member(operation: Operation, person: uuid.UUID) -> Member:
    found = await _members(operation, CompanyMembership.user_id == person, limit=1)
    if not found:
        raise AccessDenied()  # não existe, ou é de outra empresa: a mesma resposta
    return found[0]


# --- mudanças -------------------------------------------------------------------------


@asynccontextmanager
async def administering(
    database: Database,
    identity: Identity,
    action: Action,
    resource: uuid.UUID | Subject | None,
    permission: Permission,
    *,
    person: uuid.UUID | None = None,
    unit: uuid.UUID | None = None,
) -> AsyncIterator[Operation]:
    """Uma mudança por vez em cada empresa, com a permissão conferida depois de esperar a vez.

    Dois proprietários que se rebaixam ao mesmo tempo, ou uma unidade desativada enquanto alguém é levado para ela,
    são decididos um de cada vez. A ação e o registro dela são confirmados juntos.
    """
    try:
        async with audited(database, identity, action, resource, unit_id=unit) as operation:
            await operation.session.execute(select(func.lock_for_change(person, unit)))
            operation = replace(operation, access=await load_access(operation.session, identity))
            operation.access.require(permission)
            yield operation
    except DatabaseFailure as exc:
        if exc.constraint == "company_keeps_an_owner":
            raise TeamRefused("A empresa precisa de pelo menos um proprietário ativo.") from None
        if exc.constraint == "member_keeps_a_unit":
            raise TeamRefused("Gerentes e vendedores precisam de pelo menos uma unidade ativa.") from None
        raise


async def _target(operation: Operation, person: uuid.UUID, version: datetime) -> Member:
    """Quem vai mudar, se quem pede puder. Ninguém altera o próprio acesso, nem o de quem está acima."""
    member = await _member(operation, person)
    if not member.manageable:
        raise AccessDenied()
    if member.version != version or not member.active:
        raise TeamChanged()
    return member


def _touch(operation: Operation, person: uuid.UUID, **values):
    # clock_timestamp, e não now(): duas mudanças na mesma transação ainda teriam versões diferentes.
    return (
        update(CompanyMembership)
        .where(CompanyMembership.company_id == operation.access.company_id, CompanyMembership.user_id == person)
        .values(updated_at=func.clock_timestamp(), **values)
    )


async def _leave_units(operation: Operation, person: uuid.UUID, keep: frozenset[uuid.UUID] = frozenset()) -> None:
    link = UnitMembership
    await operation.session.execute(
        update(link)
        .where(
            link.company_id == operation.access.company_id,
            link.user_id == person,
            link.deactivated_at.is_(None),
            link.unit_id.not_in(keep),
        )
        .values(deactivated_at=func.now(), updated_at=func.now())
    )


async def _join_units(operation: Operation, person: uuid.UUID, units: frozenset[uuid.UUID]) -> None:
    for unit_id in sorted(units):
        values = {"unit_id": unit_id, "user_id": person, "company_id": operation.access.company_id}
        await operation.session.execute(
            upsert(UnitMembership)
            .values(values)
            .on_conflict_do_update(
                index_elements=["unit_id", "user_id"], set_={"deactivated_at": None, "updated_at": func.now()}
            )
            .inline()
        )


async def change_access(
    database: Database, identity: Identity, person: uuid.UUID, version: datetime, desired: Desired
) -> Member:
    """Perfil, unidades e permissões adicionais, de uma vez. Trocar o perfil encerra as sessões da pessoa aqui."""
    async with administering(
        database, identity, Action.MEMBERSHIP_CHANGED, person, Permission.MANAGE_PEOPLE, person=person
    ) as operation:
        access, session = operation.access, operation.session
        member = await _target(operation, person, version)
        if not access.manages(desired.role):
            raise AccessDenied()
        _check_extras(access, member, desired)
        known = select(Unit.id).where(Unit.company_id == access.company_id, Unit.deactivated_at.is_(None))
        if desired.units - set(await session.scalars(known)):
            raise TeamRefused("Uma das unidades escolhidas não existe mais nesta empresa. Atualize a página.")
        if desired.role in NEEDS_UNIT and not desired.units:
            raise TeamRefused("Gerentes e vendedores precisam de pelo menos uma unidade ativa.")
        before = frozenset(unit.id for unit in member.units)
        await _join_units(operation, person, desired.units - before)
        await _leave_units(operation, person, keep=desired.units)
        await session.execute(
            _touch(
                operation,
                person,
                role=desired.role.value,
                can_view_costs=desired.costs,
                can_curate=desired.curation,
            )
        )
        if before != desired.units:
            await record(operation, Action.MEMBERSHIP_UNITS_CHANGED, person)
        if (member.costs, member.curation) != (desired.costs, desired.curation):
            await record(operation, Action.MEMBERSHIP_PERMISSIONS_CHANGED, person)
        return await _member(operation, person)


def _check_extras(access: Access, member: Member, desired: Desired) -> None:
    """Só o que passa a valer precisa de quem possa conceder. Um perfil novo começa sem nada do anterior."""
    same_role = member.role is desired.role
    for permission, wanted, had in (
        (Permission.VIEW_COSTS, desired.costs, member.costs),
        (Permission.CURATE, desired.curation, member.curation),
    ):
        if not wanted:
            continue
        if permission not in OPTIONAL[desired.role]:
            raise TeamRefused("Esse perfil não recebe uma das permissões adicionais escolhidas.")
        if not (had and same_role) and not access.may_grant(permission):
            raise AccessDenied()


async def dismiss(database: Database, identity: Identity, person: uuid.UUID, version: datetime) -> None:
    """Fim do acesso a esta empresa. As sessões daqui terminam na mesma transação, e a volta exige um convite."""
    async with administering(
        database, identity, Action.MEMBERSHIP_DEACTIVATED, person, Permission.MANAGE_PEOPLE, person=person
    ) as operation:
        await _target(operation, person, version)
        # O vínculo primeiro: a regra de ter uma unidade vale para quem continua ativo.
        await operation.session.execute(
            _touch(operation, person, deactivated_at=func.now(), can_view_costs=False, can_curate=False)
        )
        await _leave_units(operation, person)


async def close_sessions(database: Database, identity: Identity, settings: AccessSettings, person: uuid.UUID) -> int:
    """Encerra as sessões da pessoa nesta empresa, sem mudar o acesso dela. Quantas foram."""
    async with administering(
        database, identity, Action.MEMBERSHIP_SESSIONS_CLOSED, person, Permission.MANAGE_PEOPLE, person=person
    ) as operation:
        member = await _member(operation, person)
        if not member.manageable:
            raise AccessDenied()
        if not member.active:
            raise TeamChanged()  # não há sessões aqui, e as outras não são desta empresa
        statement = text("SELECT close_member_sessions(:person, :idle, :seller_idle, :correlation)")
        values = {"person": person, "correlation": identity.correlation_id, **limits(settings)}
        return await operation.session.scalar(statement, values)
