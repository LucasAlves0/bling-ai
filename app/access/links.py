"""Qual loja e qual depósito do Bling são de qual unidade, e qual vendedor ou operador é qual pessoa.

Quem administra informa e confirma cada par. O Teseu não os deduz de nome ou e-mail, nem confere o código no Bling:
o MCP não oferece essa consulta. Um vínculo vale para a conexão em que foi confirmado. Regras em docs/LINKS.md.
"""

import re
import uuid
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from sqlalchemy import Row, func, select, text

from app.access.actions import Action
from app.access.audit import Subject
from app.access.context import Identity, Operation, company_transaction
from app.access.permissions import AccessDenied, Permission, Reach, Role
from app.access.team import TeamChanged, TeamRefused, UnitRef, administering
from app.database.engine import Database
from app.database.models import (
    BlingConnection,
    BlingDepositLink,
    BlingPersonLink,
    BlingStoreLink,
    CompanyMembership,
    Unit,
    UnitMembership,
    User,
)
from app.integrations import codes
from app.integrations.codes import Connector

# Opaco: letras, números e sinais, sem espaço. O Bling usa números, mas nada aqui depende disso.
_EXTERNAL = re.compile(r"[!-~]{1,64}")


class PlaceKind(StrEnum):
    """O que, no Bling, pertence a uma unidade. A loja vende; o depósito guarda."""

    STORE = "store"
    DEPOSIT = "deposit"


_PLACES = {
    PlaceKind.STORE: (BlingStoreLink, Action.STORE_LINK_CONFIRMED, Action.STORE_LINK_REMOVED),
    PlaceKind.DEPOSIT: (BlingDepositLink, Action.DEPOSIT_LINK_CONFIRMED, Action.DEPOSIT_LINK_REMOVED),
}


class PersonKind(StrEnum):
    SELLER = "seller"
    OPERATOR = "operator"


@dataclass(frozen=True)
class ConnectionInUse:
    active: bool
    generation: int
    account_proven: bool


@dataclass(frozen=True)
class PlaceLink:
    id: uuid.UUID
    external_id: str
    unit: UnitRef
    holds: bool  # falso: a empresa conectou de novo, e ninguém confirmou o vínculo depois
    confirmed_at: datetime


@dataclass(frozen=True)
class PersonLink:
    id: uuid.UUID
    kind: PersonKind
    external_id: str
    person_id: uuid.UUID
    person: str
    holds: bool
    confirmed_at: datetime
    manageable: bool


@dataclass(frozen=True)
class Links:
    connection: ConnectionInUse
    stores: list[PlaceLink]
    deposits: list[PlaceLink]
    people: list[PersonLink]
    may_link_stores: bool
    units: tuple[UnitRef, ...]  # as ativas, para escolher
    candidates: tuple[tuple[uuid.UUID, str], ...]  # quem esta pessoa pode ligar


def _holds(link: Row | BlingStoreLink | BlingDepositLink | BlingPersonLink, connection: BlingConnection | None) -> bool:
    """A mesma regra de `bling_link_holds`, no banco."""
    if connection is None or connection.status != "active":
        return False
    same_account = link.account_id is not None and link.account_id == connection.account_id
    return link.generation == connection.generation or same_account


async def _connection(operation: Operation, connector: Connector) -> BlingConnection | None:
    known = select(BlingConnection).where(
        BlingConnection.company_id == operation.access.company_id, BlingConnection.connector == connector.value
    )
    return await operation.session.scalar(known)


async def _places(
    operation: Operation, kind: PlaceKind, connector: Connector, connection: BlingConnection | None
) -> list[PlaceLink]:
    """Sem filtro pela pessoa: o banco só devolve a ela os vínculos das unidades que alcança."""
    link = _PLACES[kind][0]
    rows = await operation.session.execute(
        select(link, Unit.name)
        .join(Unit, Unit.id == link.unit_id)
        .where(
            link.company_id == operation.access.company_id,
            link.connector == connector.value,
            link.ended_at.is_(None),
            Unit.deactivated_at.is_(None),
        )
        .order_by(func.lower(Unit.name), link.external_id)
    )
    return [
        PlaceLink(
            found.id, found.external_id, UnitRef(found.unit_id, name), _holds(found, connection), found.confirmed_at
        )
        for found, name in rows
    ]


@dataclass(frozen=True)
class DepositScope:
    """Os depósitos que valem agora para esta pessoa, e a conexão em que valem."""

    generation: int
    whole_company: bool
    units: dict[str, UnitRef]  # pelo código do depósito
    reached: frozenset[uuid.UUID] = frozenset()  # as unidades em que a pessoa atuava nesta leitura
    # Quando cada unidade e cada vínculo começou a valer. Tirar e devolver dá outra marca: não é o mesmo alcance.
    since: frozenset[tuple[uuid.UUID, datetime]] = frozenset()


async def deposit_scope(
    database: Database,
    identity: Identity,
    permission: Permission,
    connector: Connector = Connector.BLING_MCP,
    unit: uuid.UUID | None = None,
) -> DepositScope:
    async with company_transaction(database, identity) as operation:
        return await read_deposit_scope(operation, permission, connector, unit)


async def read_deposit_scope(
    operation: Operation,
    permission: Permission,
    connector: Connector = Connector.BLING_MCP,
    unit: uuid.UUID | None = None,
) -> DepositScope:
    access, session = operation.access, operation.session
    reach = access.reach(permission)
    if reach is None:
        raise AccessDenied()
    if unit is not None:
        here = Unit.id == unit, Unit.company_id == access.company_id, Unit.deactivated_at.is_(None)
        if not await session.scalar(select(Unit.id).where(*here)):
            raise AccessDenied()  # de outra empresa, desativada ou inexistente: a mesma resposta
        access.require(permission, unit)
    connection = await _connection(operation, connector)
    found = [link for link in await _places(operation, PlaceKind.DEPOSIT, connector, connection) if link.holds]
    works = UnitMembership
    joined = await session.execute(
        select(works.unit_id, works.updated_at).where(
            works.company_id == access.company_id, works.user_id == access.user_id, works.deactivated_at.is_(None)
        )
    )
    return DepositScope(
        connection.generation if connection else 0,
        reach is Reach.COMPANY,
        {link.external_id: link.unit for link in found},
        access.units,
        frozenset((*((link.id, link.confirmed_at) for link in found), *(tuple(row) for row in joined))),
    )


async def connection_generation(operation: Operation, connector: Connector = Connector.BLING_MCP) -> int:
    connection = await _connection(operation, connector)
    return connection.generation if connection else 0


async def list_links(database: Database, identity: Identity, connector: Connector = Connector.BLING_MCP) -> Links:
    person, member = BlingPersonLink, CompanyMembership
    async with company_transaction(database, identity) as operation:
        access, session = operation.access, operation.session
        access.require(Permission.MANAGE_PEOPLE)
        connection = await _connection(operation, connector)
        stores = await _places(operation, PlaceKind.STORE, connector, connection)
        deposits = await _places(operation, PlaceKind.DEPOSIT, connector, connection)
        people = await session.execute(
            select(person, User.name, member.role)
            .join(User, User.id == person.user_id)
            .join(member, (member.company_id == person.company_id) & (member.user_id == person.user_id))
            .where(
                person.company_id == identity.company_id,
                person.connector == connector.value,
                person.ended_at.is_(None),
            )
            .order_by(func.lower(User.name), person.kind, person.external_id)
        )
        units = await session.execute(
            select(Unit.id, Unit.name)
            .where(Unit.company_id == identity.company_id, Unit.deactivated_at.is_(None))
            .order_by(func.lower(Unit.name))
        )
        members = await session.execute(
            select(User.id, User.name, member.role)
            .join(member, member.user_id == User.id)
            .where(member.company_id == identity.company_id, member.deactivated_at.is_(None))
            .order_by(func.lower(User.name), User.id)
        )
        return Links(
            ConnectionInUse(
                connection is not None and connection.status == "active",
                connection.generation if connection else 0,
                connection is not None and connection.account_id is not None,
            ),
            stores,
            deposits,
            [
                PersonLink(
                    link.id,
                    PersonKind(link.kind),
                    link.external_id,
                    link.user_id,
                    name,
                    _holds(link, connection),
                    link.confirmed_at,
                    access.manages(Role(role)),
                )
                for link, name, role in people
            ],
            access.allows(Permission.MANAGE_UNITS),
            tuple(UnitRef(unit, name) for unit, name in units),
            tuple((person_id, name) for person_id, name, role in members if access.manages(Role(role))),
        )


async def selectable_units(
    database: Database, identity: Identity, connector: Connector = Connector.BLING_MCP
) -> list[UnitRef]:
    """As unidades que a página pode oferecer: ativas, ao alcance da pessoa e com uma loja confirmada nesta conexão.

    Nenhuma enquanto o conector não filtrar por loja: oferecer a escolha sem o filtro seria uma promessa falsa.
    """
    if connector not in codes.SEPARATES_UNITS:
        return []
    async with company_transaction(database, identity) as operation:
        connection = await _connection(operation, connector)
        stores = await _places(operation, PlaceKind.STORE, connector, connection)
    return list({link.unit.id: link.unit for link in stores if link.holds}.values())


_REFUSALS = {
    "taken": "Este código já está ligado a outro registro. Remova aquele vínculo antes de criar este.",
    "no_unit": "Essa unidade não existe mais nesta empresa. Atualize a página.",
}


def _check(external: str) -> str:
    external = external.strip()
    if _EXTERNAL.fullmatch(external) is None:
        raise TeamRefused("Informe o código como aparece no Bling, sem espaços, com até 64 caracteres.")
    return external


async def _confirm(operation: Operation, link: Subject, call: str, **values: object) -> uuid.UUID:
    """O banco decide se cria ou confirma de novo, e diz qual registro ficou. A trilha e a resposta falam dele."""
    outcome, link.id = (await operation.session.execute(text(f"SELECT * FROM {call}"), values)).one()  # noqa: S608
    if outcome == "changed":
        raise TeamChanged("A conexão com o Bling mudou depois que a página a carregou. Atualize e confira a conta.")
    if outcome != "confirmed":
        raise TeamRefused(_REFUSALS[outcome])
    return link.id


async def link_place(
    database: Database,
    identity: Identity,
    kind: PlaceKind,
    generation: int,
    external: str,
    unit: uuid.UUID,
    connector: Connector = Connector.BLING_MCP,
) -> uuid.UUID:
    """Liga, ou confirma de novo o que já estava ligado. Uma loja, ou um depósito, pertence a uma unidade só."""
    external = _check(external)
    link = Subject()
    async with administering(database, identity, _PLACES[kind][1], link, Permission.MANAGE_UNITS) as operation:
        return await _confirm(
            operation,
            link,
            f"link_bling_{kind.value}(:connector, :generation, :external, :unit)",
            connector=connector.value,
            generation=generation,
            external=external,
            unit=unit,
        )


async def link_person(
    database: Database,
    identity: Identity,
    generation: int,
    kind: PersonKind,
    external: str,
    person: uuid.UUID,
    connector: Connector = Connector.BLING_MCP,
) -> uuid.UUID:
    external = _check(external)
    link = Subject()
    async with administering(
        database, identity, Action.PERSON_LINK_CONFIRMED, link, Permission.MANAGE_PEOPLE, person=person
    ) as operation:
        if not await operation.session.scalar(select(func.actor_manages(person))):
            raise AccessDenied()  # não existe, saiu, é de outra empresa ou está acima: a mesma resposta
        return await _confirm(
            operation,
            link,
            "link_bling_person(:connector, :generation, :kind, :external, :person)",
            connector=connector.value,
            generation=generation,
            kind=kind.value,
            external=external,
            person=person,
        )


async def unlink_place(database: Database, identity: Identity, kind: PlaceKind, link: uuid.UUID) -> None:
    async with administering(database, identity, _PLACES[kind][2], link, Permission.MANAGE_UNITS) as operation:
        if not await operation.session.scalar(select(getattr(func, f"unlink_bling_{kind.value}")(link))):
            raise AccessDenied()


async def unlink_person(database: Database, identity: Identity, link: uuid.UUID) -> None:
    async with administering(
        database, identity, Action.PERSON_LINK_REMOVED, link, Permission.MANAGE_PEOPLE
    ) as operation:
        if not await operation.session.scalar(select(func.unlink_bling_person(link))):
            raise AccessDenied()
