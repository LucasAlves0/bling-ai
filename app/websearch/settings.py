"""O que a empresa decidiu sobre a pesquisa na internet, e o livro do que foi pesquisado. Sem uma decisão, nada sai."""

import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.access.actions import Action
from app.access.context import Identity, company_transaction
from app.access.permissions import Permission, Role
from app.access.team import TeamChanged, administering
from app.database.engine import Database
from app.database.models import WebSettings
from app.jobs.worker import Chore
from app.websearch.service import Found

logger = logging.getLogger("app.jobs")

BATCH, MOST_BATCHES = 1000, 50  # o resto fica para a próxima vez


class Mode(StrEnum):
    OFF = "off"
    MANUAL = "manual"  # só quando a pessoa pede a internet
    AUTOMATIC = "automatic"  # também quando a base e a biblioteca não têm a resposta


class Origin(StrEnum):
    MANUAL = "manual"
    AUTOMATIC = "automatic"


class NotNow(StrEnum):
    """Por que `reserve_web_search` recusou."""

    OFF = "off"
    ROLE = "role"
    PRIVATE = "private"
    PERSON_DAY = "person_day"
    COMPANY_DAY = "company_day"
    CHANGED = "changed"  # este não vem do banco: a decisão mudou enquanto se pesquisava


@dataclass(frozen=True)
class WebPolicy:
    mode: Mode = Mode.OFF
    roles: tuple[Role, ...] = tuple(Role)
    person_day: int = 20
    company_day: int = 100
    version: int = 0

    def lets(self, role: Role) -> bool:
        return self.mode is not Mode.OFF and role in self.roles

    def searches(self, origin: "Origin") -> bool:
        return self.mode is Mode.AUTOMATIC or (self.mode is Mode.MANUAL and origin is Origin.MANUAL)


@dataclass(frozen=True)
class Used:
    searches: int
    failed: int
    cached: int
    cost: int  # em bilionésimos de dólar


async def read(database: Database, who: Identity) -> WebPolicy:
    async with company_transaction(database, who) as operation:
        return await read_in(operation.session, who.company_id)


async def read_in(session: AsyncSession, company: uuid.UUID) -> WebPolicy:
    found = await session.scalar(select(WebSettings).where(WebSettings.company_id == company))
    if found is None:
        return WebPolicy()
    return WebPolicy(
        Mode(found.mode),
        tuple(one for one in Role if one in found.roles),
        found.person_day_limit,
        found.company_day_limit,
        found.version,
    )


async def standing(database: Database, who: Identity, version: int) -> NotNow | None:
    """Se a decisão de quando a pesquisa começou ainda é a mesma, e se a pessoa ainda pode. Tudo lido agora."""
    async with company_transaction(database, who) as operation:
        policy, role = await read_in(operation.session, who.company_id), operation.access.role
    if policy.mode is Mode.OFF:
        return NotNow.OFF
    if not policy.lets(role):
        return NotNow.ROLE
    return None if policy.version == version else NotNow.CHANGED


async def save(database: Database, who: Identity, wanted: WebPolicy) -> None:
    """`wanted.version` é a que estava na tela. Se outra pessoa gravou antes, nada muda."""
    async with administering(
        database, who, Action.WEB_SETTINGS_CHANGED, who.company_id, Permission.MANAGE_ASSISTANT
    ) as operation:
        saved = await operation.session.scalar(
            text("SELECT save_web_settings(:version, :mode, :roles, :person_day, :company_day)"),
            {
                "version": wanted.version, "mode": wanted.mode, "roles": [one.value for one in wanted.roles],
                "person_day": wanted.person_day, "company_day": wanted.company_day,
            },
        )  # fmt: skip
        if saved is None:
            raise TeamChanged()


async def used(database: Database, who: Identity, hours: int) -> Used:
    async with company_transaction(database, who) as operation:
        operation.access.require(Permission.MANAGE_ASSISTANT)
        row = await operation.session.execute(
            text(
                "SELECT count(*), count(*) FILTER (WHERE state = 'failed'), count(*) FILTER (WHERE cached),"
                " coalesce(sum(cost), 0)::bigint FROM web_searches"
                " WHERE company_id = :company AND created_at > now() - make_interval(hours => :hours)"
            ),
            {"company": who.company_id, "hours": hours},
        )
        return Used(*row.one())


async def reserve(database: Database, who: Identity, origin: Origin, words: Sequence[str]) -> uuid.UUID | NotNow:
    """A vez desta pesquisa, contada antes de qualquer pedido sair. As palavras são conferidas e não ficam no banco."""
    made = uuid.uuid4()
    async with company_transaction(database, who) as operation:
        why = await operation.session.scalar(
            text("SELECT reserve_web_search(:id, :origin, :words)"),
            {"id": made, "origin": origin, "words": list(words)},
        )
    return made if why is None else NotNow(why)


async def forget(database: Database) -> None:
    """Pelo worker: apaga as linhas de mais de 30 dias, em lotes. O prazo é do banco, e foi decidido por Lucas."""
    gone = 0
    for _ in range(MOST_BATCHES):
        async with database.transaction() as session:
            found = await session.scalar(text("SELECT forget_web_searches(:batch)"), {"batch": BATCH})
        gone += found
        if found < BATCH:
            break
    if gone:
        logger.info("Pesquisas na internet apagadas pelo prazo de 30 dias: %d.", gone)


def forgetting_chore() -> Chore:
    return Chore("prazo das pesquisas", 3600, forget)


async def settle(database: Database, who: Identity, search: uuid.UUID, found: Found | None) -> None:
    """`found` None: nenhum mecanismo respondeu."""
    state = "failed" if found is None else "found" if found.references else "empty"
    async with company_transaction(database, who) as operation:
        await operation.session.execute(
            text("SELECT settle_web_search(:id, :state, :engine, :simulated, :cached, :pages, :cost)"),
            {
                "id": search, "state": state, "engine": found and found.engine, "simulated": found and found.simulated,
                "cached": found is not None and found.cached, "pages": found.read if found else 0,
                "cost": found.cost if found else 0,
            },
        )  # fmt: skip
