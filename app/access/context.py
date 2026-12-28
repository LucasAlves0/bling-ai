"""A única porta para os dados de uma empresa.

`company_transaction` informa ao banco quem é a pessoa e em qual empresa ela está, e lê o perfil na
mesma transação. O contexto vale só até o fim dela: confirmar, desfazer, falhar ou cancelar o apaga,
então a conexão volta limpa ao pool. Uma transação aberta sem ele não enxerga nenhuma empresa.
"""

import uuid
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field, replace

from sqlalchemy import ARRAY, UUID, ColumnElement, Row, func, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from app.access.permissions import Access, AccessDenied, Permission, Role
from app.database.engine import Database
from app.database.models import Company, CompanyMembership, Unit, UnitMembership, User


class ContextOver(AccessDenied):
    """O vínculo acabou, ou a sessão já não está nesta empresa como estava quando a operação começou."""


@dataclass(frozen=True)
class SessionMark:
    """A passagem de uma sessão por uma empresa. Voltar a ela é outra passagem, com outro número."""

    session_id: uuid.UUID
    epoch: int


@dataclass(frozen=True)
class Identity:
    """Quem entrou e qual empresa escolheu, segundo a sessão guardada no servidor.

    Nunca monte a partir de um campo, cabeçalho ou endereço enviado pelo navegador: use
    `CurrentSession.identity`, em app/access/sessions.py.
    """

    user_id: uuid.UUID
    company_id: uuid.UUID
    # Liga a requisição, o log, a auditoria e as sessões que a operação encerrar.
    correlation_id: uuid.UUID = field(default_factory=uuid.uuid4)
    # Com ela, cada transação confere de novo que a sessão não mudou. O worker e os comandos não têm uma.
    mark: SessionMark | None = None

    def settling(self) -> "Identity":
        """Só para encerrar o que já foi feito: devolver uma vaga, acertar um gasto, registrar uma recusa.

        Isso precisa acontecer também depois de a pessoa trocar de empresa. O vínculo continua sendo exigido.
        """
        return replace(self, mark=None)


@dataclass(frozen=True)
class Operation:
    """Uma transação dentro de uma empresa, com o que a pessoa pode fazer nela."""

    session: AsyncSession
    access: Access
    correlation_id: uuid.UUID


async def _enter(
    session: AsyncSession, user_id: uuid.UUID, company_id: uuid.UUID | None, correlation_id: uuid.UUID | None = None
) -> None:
    context = {"app.user_id": user_id, "app.company_id": company_id, "app.correlation_id": correlation_id}
    # O terceiro argumento limita o valor a esta transação.
    await session.execute(select(*(func.set_config(name, str(value or ""), True) for name, value in context.items())))


async def load_access(session: AsyncSession, identity: Identity) -> Access:
    """Uma ida ao banco: toda transação de uma empresa passa por aqui."""
    member, mark = CompanyMembership, identity.mark
    units = (
        select(UnitMembership.unit_id)
        .join(Unit, Unit.id == UnitMembership.unit_id)
        .where(
            UnitMembership.company_id == identity.company_id,
            UnitMembership.user_id == identity.user_id,
            UnitMembership.deactivated_at.is_(None),
            Unit.deactivated_at.is_(None),
        )
    )
    found = await session.execute(
        select(
            member.role,
            member.can_view_costs,
            member.can_curate,
            func.array(units.scalar_subquery(), type_=ARRAY(UUID)).label("units"),
        ).where(
            member.company_id == identity.company_id,
            member.user_id == identity.user_id,
            # Só responde se a pessoa, o vínculo e a empresa estiverem ativos.
            member.company_id == func.actor_company(),
            # E se a sessão ainda estiver na mesma passagem: na mesma consulta, sem outra ida ao banco.
            true() if mark is None else func.session_holds(mark.session_id, mark.epoch),
        )
    )
    row = found.one_or_none()
    if row is None:
        raise ContextOver()
    extras = {Permission.VIEW_COSTS: row.can_view_costs, Permission.CURATE: row.can_curate}
    return Access(
        user_id=identity.user_id,
        company_id=identity.company_id,
        role=Role(row.role),
        units=frozenset(row.units),
        extras=frozenset(permission for permission, enabled in extras.items() if enabled),
    )


def within_reach(access: Access, permission: Permission, unit: ColumnElement[uuid.UUID]) -> ColumnElement[bool]:
    """A condição para uma consulta de recursos ligados a unidades. Uma lista vazia de unidades não traz nada."""
    units = access.units_for(permission)
    return true() if units is None else unit.in_(units)


@asynccontextmanager
async def company_transaction(database: Database, identity: Identity) -> AsyncIterator[Operation]:
    """ContextOver se a pessoa não tiver um vínculo ativo com a empresa, ou se a sessão dela mudou de empresa.

    A conferência vale para o instante em que é feita, aqui no começo. Uma troca confirmada depois dela não desfaz esta
    transação: é como se a operação tivesse terminado antes da troca (docs/SESSIONS.md).
    """
    async with database.transaction() as session:
        await _enter(session, identity.user_id, identity.company_id, identity.correlation_id)
        yield Operation(session, await load_access(session, identity), identity.correlation_id)


# O worker age pela empresa, e não por alguém. O banco só aceita este contexto do papel dele.
SERVICE = uuid.UUID(int=0)


@asynccontextmanager
async def service_transaction(database: Database, identity: Identity) -> AsyncIterator[AsyncSession]:
    """Para o worker, com `identity.user_id` igual a `SERVICE`. Uma empresa desativada não mostra nada."""
    async with database.transaction() as session:
        await _enter(session, None, identity.company_id, identity.correlation_id)
        yield session


@asynccontextmanager
async def member_transaction(database: Database, identity: Identity) -> AsyncIterator[AsyncSession]:
    async with company_transaction(database, identity) as operation:
        yield operation.session


# Como entrar no banco em nome de uma empresa: por uma pessoa, na API, ou pelo serviço, no worker.
Entrance = Callable[[Database, Identity], AbstractAsyncContextManager[AsyncSession]]


async def available_companies(database: Database, user_id: uuid.UUID) -> Sequence[Row[tuple[uuid.UUID, str]]]:
    """Depois do login e antes da escolha: as empresas em que a pessoa tem um vínculo ativo."""
    async with database.transaction() as session:
        await _enter(session, user_id, None)
        return (await session.execute(select(Company.id, Company.name).order_by(Company.name, Company.id))).all()


@dataclass(frozen=True)
class Profile:
    """A própria pessoa e onde ela pode trabalhar, para ela mesma ver."""

    name: str
    email: str
    companies: Sequence[Row[tuple[uuid.UUID, str, str]]]  # id, nome e perfil


async def load_profile(database: Database, user_id: uuid.UUID) -> Profile:
    member = CompanyMembership
    async with database.transaction() as session:
        await _enter(session, user_id, None)
        person = (await session.execute(select(User.name, User.email).where(User.id == user_id))).one_or_none()
        if person is None:  # bloqueada entre a conferência da sessão e esta leitura
            raise AccessDenied()
        companies = await session.execute(
            select(Company.id, Company.name, member.role)
            .join(member, member.company_id == Company.id)
            .where(member.user_id == user_id, member.deactivated_at.is_(None))
            .order_by(Company.name, Company.id)
        )
        return Profile(person.name, person.email, companies.all())
