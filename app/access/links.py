"""Qual loja do Bling é qual unidade, e qual vendedor ou operador é qual pessoa.

Quem administra informa e confirma cada par. O Teseu não os deduz de nome ou e-mail, nem confere o código no Bling:
o MCP não oferece essa consulta. Um vínculo vale para a conexão em que foi confirmado. Regras em docs/LINKS.md.
"""

import re
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from sqlalchemy import Row, func, select, text

from app.access.actions import Action
from app.access.context import Identity, Operation, company_transaction
from app.access.permissions import AccessDenied, Permission, Role
from app.access.team import TeamChanged, TeamRefused, UnitRef, administering
from app.database.engine import Database
from app.database.models import BlingConnection, BlingPersonLink, BlingStoreLink, CompanyMembership, Unit, User
from app.integrations import codes
from app.integrations.codes import Connector

# Opaco: letras, números e sinais, sem espaço. O Bling usa números, mas nada aqui depende disso.
_EXTERNAL = re.compile(r"[!-~]{1,64}")


class PersonKind(StrEnum):
    SELLER = "seller"
    OPERATOR = "operator"


@dataclass(frozen=True)
class ConnectionInUse:
    active: bool
    generation: int
    account_proven: bool


@dataclass(frozen=True)
class StoreLink:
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
    stores: list[StoreLink]
    people: list[PersonLink]
    may_link_stores: bool
    units: tuple[UnitRef, ...]  # as ativas, para escolher
    candidates: tuple[tuple[uuid.UUID, str], ...]  # quem esta pessoa pode ligar


def _holds(link: Row | BlingStoreLink | BlingPersonLink, connection: BlingConnection | None) -> bool:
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


async def list_links(database: Database, identity: Identity, connector: Connector = Connector.BLING_MCP) -> Links:
    store, person, member = BlingStoreLink, BlingPersonLink, CompanyMembership
    async with company_transaction(database, identity) as operation:
        access, session = operation.access, operation.session
        access.require(Permission.MANAGE_PEOPLE)
        connection = await _connection(operation, connector)
        stores = await session.execute(
            select(store, Unit.name)
            .join(Unit, Unit.id == store.unit_id)
            .where(
                store.company_id == identity.company_id, store.connector == connector.value, store.ended_at.is_(None)
            )
            .order_by(func.lower(Unit.name), store.external_id)
        )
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
            [
                StoreLink(
                    link.id,
                    link.external_id,
                    UnitRef(link.unit_id, name),
                    _holds(link, connection),
                    link.confirmed_at,
                )
                for link, name in stores
            ],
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
    store = BlingStoreLink
    async with company_transaction(database, identity) as operation:
        connection = await _connection(operation, connector)
        # Sem filtro pela pessoa: o banco só devolve a ela os vínculos das unidades que alcança.
        rows = await operation.session.execute(
            select(store, Unit.name)
            .join(Unit, Unit.id == store.unit_id)
            .where(
                store.company_id == identity.company_id,
                store.connector == connector.value,
                store.ended_at.is_(None),
                Unit.deactivated_at.is_(None),
            )
            .order_by(func.lower(Unit.name))
        )
        found = {link.unit_id: UnitRef(link.unit_id, name) for link, name in rows if _holds(link, connection)}
    return list(found.values())


_REFUSALS = {
    "taken": "Este código já está ligado a outro registro. Remova aquele vínculo antes de criar este.",
    "no_unit": "Essa unidade não existe mais nesta empresa. Atualize a página.",
}


def _check(external: str) -> str:
    external = external.strip()
    if _EXTERNAL.fullmatch(external) is None:
        raise TeamRefused("Informe o código como aparece no Bling, sem espaços, com até 64 caracteres.")
    return external


def _settle(outcome: str) -> None:
    if outcome == "changed":
        raise TeamChanged("A conexão com o Bling mudou depois que a página a carregou. Atualize e confira a conta.")
    if outcome != "confirmed":
        raise TeamRefused(_REFUSALS[outcome])


async def _known(database: Database, identity: Identity, table, connector: Connector, external: str, *more: Iterable):
    """O vínculo que já existe com este código, para a trilha falar dele. Quem decide é a função do banco."""
    async with company_transaction(database, identity) as operation:
        return await operation.session.scalar(
            select(table.id).where(
                table.company_id == identity.company_id,
                table.connector == connector.value,
                table.external_id == external,
                table.ended_at.is_(None),
                *more,
            )
        )


async def link_store(
    database: Database,
    identity: Identity,
    generation: int,
    external: str,
    unit: uuid.UUID,
    connector: Connector = Connector.BLING_MCP,
) -> uuid.UUID:
    """Liga, ou confirma de novo o que já estava ligado. Uma loja pertence a uma unidade só."""
    external = _check(external)
    link = await _known(database, identity, BlingStoreLink, connector, external) or uuid.uuid4()
    async with administering(
        database, identity, Action.STORE_LINK_CONFIRMED, link, Permission.MANAGE_UNITS
    ) as operation:
        call = text("SELECT link_bling_store(:connector, :generation, :external, :unit, :new)")
        values = {"connector": connector.value, "generation": generation, "external": external}
        _settle(await operation.session.scalar(call, values | {"unit": unit, "new": link}))
    return link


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
    link = (
        await _known(database, identity, BlingPersonLink, connector, external, BlingPersonLink.kind == kind.value)
        or uuid.uuid4()
    )
    async with administering(
        database, identity, Action.PERSON_LINK_CONFIRMED, link, Permission.MANAGE_PEOPLE, person=person
    ) as operation:
        if not await operation.session.scalar(select(func.actor_manages(person))):
            raise AccessDenied()  # não existe, saiu, é de outra empresa ou está acima: a mesma resposta
        call = text("SELECT link_bling_person(:connector, :generation, :kind, :external, :person, :new)")
        values = {"connector": connector.value, "generation": generation, "kind": kind.value, "external": external}
        _settle(await operation.session.scalar(call, values | {"person": person, "new": link}))
    return link


async def unlink_store(database: Database, identity: Identity, link: uuid.UUID) -> None:
    async with administering(database, identity, Action.STORE_LINK_REMOVED, link, Permission.MANAGE_UNITS) as operation:
        if not await operation.session.scalar(select(func.unlink_bling_store(link))):
            raise AccessDenied()


async def unlink_person(database: Database, identity: Identity, link: uuid.UUID) -> None:
    async with administering(
        database, identity, Action.PERSON_LINK_REMOVED, link, Permission.MANAGE_PEOPLE
    ) as operation:
        if not await operation.session.scalar(select(func.unlink_bling_person(link))):
            raise AccessDenied()
