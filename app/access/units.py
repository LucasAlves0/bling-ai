"""As unidades de uma empresa. Só o proprietário cria, renomeia e desativa."""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import Row, func, select, update

from app.access.actions import Action
from app.access.context import Identity, Operation, company_transaction
from app.access.invitations import NEEDS_UNIT
from app.access.permissions import AccessDenied, Permission, Role
from app.access.team import TeamChanged, TeamRefused, UnitRef, administering
from app.database.engine import Database
from app.database.errors import DatabaseFailure
from app.database.models import CompanyMembership, Unit, UnitMembership, User


class UnitRefused(TeamRefused):
    """Diz o que corrigir."""


@dataclass(frozen=True)
class UnitView:
    id: uuid.UUID
    name: str
    active: bool
    people: int  # quantas atuam nela hoje
    only_here: tuple[str, ...]  # gerentes e vendedores que ficariam sem nenhuma
    version: datetime


def _check_name(name: str) -> str:
    name = name.strip()
    if not 0 < len(name) <= 120 or not name.isprintable():
        raise UnitRefused("O nome da unidade precisa ter de 1 a 120 caracteres.")
    return name


@contextmanager
def _unique_name() -> Iterator[None]:
    try:
        yield
    except DatabaseFailure as exc:
        if exc.constraint == "uq_units_company_id_lower_name":
            # Vale também para as desativadas: dois registros com o mesmo nome confundiriam a trilha.
            raise UnitRefused("Já existe uma unidade com esse nome nesta empresa, ativa ou desativada.") from None
        raise


async def list_units(database: Database, identity: Identity) -> list[UnitView]:
    """Todas, com as desativadas no fim. Serve também para escolher onde alguém vai atuar."""
    async with company_transaction(database, identity) as operation:
        operation.access.require(Permission.MANAGE_PEOPLE)
        return await _units(operation)


async def open_units(database: Database, identity: Identity) -> list[UnitRef]:
    """As unidades ativas da empresa, para quem escreve uma regra que pode valer em qualquer uma."""
    async with company_transaction(database, identity) as operation:
        operation.access.require(Permission.CURATE)
        found = select(Unit.id, Unit.name).where(Unit.company_id == identity.company_id, Unit.deactivated_at.is_(None))
        return [UnitRef(*row) for row in await operation.session.execute(found.order_by(func.lower(Unit.name)))]


async def own_units(database: Database, identity: Identity) -> list[str]:
    """Os nomes das unidades em que a própria pessoa atua hoje. Vazio para quem alcança a empresa toda."""
    async with company_transaction(database, identity) as operation:
        mine = select(Unit.name).where(Unit.company_id == identity.company_id, Unit.id.in_(operation.access.units))
        return list(await operation.session.scalars(mine.order_by(func.lower(Unit.name))))


async def _units(operation: Operation, *conditions) -> list[UnitView]:
    session, company = operation.session, operation.access.company_id
    link, member = UnitMembership, CompanyMembership
    rows = await session.execute(
        select(Unit.id, Unit.name, Unit.deactivated_at, Unit.updated_at)
        .where(Unit.company_id == company, *conditions)
        .order_by(Unit.deactivated_at.is_not(None), func.lower(Unit.name))
    )
    units = rows.all()
    links = await session.execute(
        select(link.unit_id, link.user_id, User.name, member.role)
        .join(member, (member.company_id == link.company_id) & (member.user_id == link.user_id))
        .join(User, User.id == link.user_id)
        .join(Unit, Unit.id == link.unit_id)
        .where(
            link.company_id == company,
            link.deactivated_at.is_(None),
            member.deactivated_at.is_(None),
            Unit.deactivated_at.is_(None),
        )
        .order_by(func.lower(User.name), User.id)
    )
    people: dict[uuid.UUID, list[Row]] = {}
    places: dict[uuid.UUID, int] = {}
    for row in links:
        people.setdefault(row.unit_id, []).append(row)
        places[row.user_id] = places.get(row.user_id, 0) + 1
    return [
        UnitView(
            id=unit.id,
            name=unit.name,
            active=unit.deactivated_at is None,
            people=len(people.get(unit.id, ())),
            only_here=tuple(
                row.name for row in people.get(unit.id, ()) if places[row.user_id] == 1 and Role(row.role) in NEEDS_UNIT
            ),
            version=unit.updated_at,
        )
        for unit in units
    ]


async def _target(operation: Operation, unit_id: uuid.UUID, version: datetime) -> UnitView:
    found = await _units(operation, Unit.id == unit_id)
    if not found:
        raise AccessDenied()  # não existe, ou é de outra empresa: a mesma resposta
    if found[0].version != version or not found[0].active:
        raise TeamChanged()
    return found[0]


async def create_unit(database: Database, identity: Identity, name: str) -> uuid.UUID:
    unit_id, name = uuid.uuid4(), _check_name(name)
    with _unique_name():
        async with administering(
            database, identity, Action.UNIT_CREATED, unit_id, Permission.MANAGE_UNITS
        ) as operation:
            operation.session.add(Unit(id=unit_id, company_id=identity.company_id, name=name))
    return unit_id


async def rename_unit(database: Database, identity: Identity, unit_id: uuid.UUID, version: datetime, name: str) -> None:
    name = _check_name(name)
    with _unique_name():
        async with administering(
            database, identity, Action.UNIT_RENAMED, unit_id, Permission.MANAGE_UNITS
        ) as operation:
            await _target(operation, unit_id, version)
            await _change(operation, unit_id, name=name)


async def deactivate_unit(database: Database, identity: Identity, unit_id: uuid.UUID, version: datetime) -> None:
    """Recusa se alguém ficasse sem unidade: antes, essa pessoa é levada para outra ou desligada."""
    async with administering(
        database, identity, Action.UNIT_DEACTIVATED, unit_id, Permission.MANAGE_UNITS, unit=unit_id
    ) as operation:
        unit = await _target(operation, unit_id, version)
        if unit.only_here:
            raise UnitRefused(
                f"Esta é a única unidade de {', '.join(unit.only_here)}. "
                "Escolha outra unidade para cada pessoa, ou remova o acesso dela, e tente de novo."
            )
        await _change(operation, unit_id, deactivated_at=func.now())


async def _change(operation: Operation, unit_id: uuid.UUID, **values) -> None:
    await operation.session.execute(
        update(Unit)
        .where(Unit.id == unit_id, Unit.company_id == operation.access.company_id)
        .values(updated_at=func.clock_timestamp(), **values)
    )
