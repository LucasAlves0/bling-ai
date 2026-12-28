"""Quanto a IA usou, por quê e quanto ainda cabe. Só contagens e valores: nenhuma pergunta, resposta ou pessoa de outra
empresa. O que é estimado, o que está reservado e o que ninguém sabe nunca viram um número só.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum

from sqlalchemy import func, select, text

from app.access.actions import Action
from app.access.context import Identity, company_transaction
from app.access.permissions import Permission
from app.access.team import TeamRefused, administering
from app.assistant.catalog import CATALOG, Model
from app.assistant.settings import Limits, Policy
from app.assistant.settings import read as read_policy
from app.assistant.usage import DAY, MONTH, Total, total_of
from app.database.engine import Database
from app.database.models import AssistantSettings

WARN_AT = 80


class Slice(StrEnum):
    """Por onde se pode dividir o uso. O valor é a coluna."""

    PROVIDER = "provider"
    MODEL = "model"
    FEATURE = "feature"
    PERSON = "user_id"


class Room(StrEnum):
    FREE = "livre"
    NEAR = "perto"
    FULL = "esgotado"
    NONE = "sem_limite"


@dataclass(frozen=True)
class Ceiling:
    name: str
    limit: int | None
    used: int  # o estimado, mais a reserva do que está em andamento ou sem contagem

    @property
    def left(self) -> int | None:
        return None if self.limit is None else max(self.limit - self.used, 0)

    def room(self, warn_at: int) -> Room:
        if self.limit is None:
            return Room.NONE
        if self.used >= self.limit:
            return Room.FULL
        return Room.NEAR if self.used * 100 >= self.limit * warn_at else Room.FREE


@dataclass(frozen=True)
class Tariff:
    """Com que tabela o custo foi estimado."""

    version: str
    models: tuple[str, ...]
    source: str | None  # None: uma tabela antiga, que este programa não conhece mais
    simulated: bool


@dataclass(frozen=True)
class Spending:
    whole: Total
    slices: Mapping[Slice, tuple[Total, ...]]
    ceilings: tuple[Ceiling, ...]
    warn_at: int
    tariffs: tuple[Tariff, ...]
    real_calls: int  # as que não foram simuladas


def tariffs_of(rows: Sequence, catalog: Mapping[str, Model] = CATALOG) -> tuple[Tariff, ...]:
    found: dict[tuple[str, str | None, bool], list[str]] = {}
    for row in rows:
        model = catalog.get(row.model)
        known = model is not None and model.price is not None and model.price.version == row.price_version
        key = (row.price_version, model.price.source if known else None, row.simulated)
        found.setdefault(key, []).append(model.label if model else row.model)
    return tuple(
        Tariff(version, tuple(labels), source, simulated) for (version, source, simulated), labels in found.items()
    )


async def read_spending(database: Database, who: Identity, period: timedelta) -> Spending:
    policy: Policy = await read_policy(database, who)
    limits: Limits | None = policy.limits
    async with company_transaction(database, who) as operation:
        operation.access.require(Permission.MANAGE_ASSISTANT)
        session, hours = operation.session, round(period.total_seconds() / 3600)
        (whole,) = await total_of(session, who, hours)
        slices = {one: await total_of(session, who, hours, by=one.value) for one in Slice}
        (day,), (month,) = await total_of(session, who, DAY), await total_of(session, who, MONTH)
        used = text(
            "SELECT model, price_version, simulated, count(*) AS calls FROM ai_usage "
            "WHERE company_id = :company AND created_at > now() - make_interval(hours => :hours) "
            "GROUP BY model, price_version, simulated ORDER BY price_version, model"
        )
        rows = (await session.execute(used, {"company": who.company_id, "hours": hours})).all()
        warn_at = await session.scalar(
            select(func.coalesce(func.max(AssistantSettings.warn_percent), WARN_AT)).where(
                AssistantSettings.company_id == who.company_id
            )
        )
    return Spending(
        whole=whole,
        slices=slices,
        ceilings=(
            Ceiling("Últimas 24 horas", limits and limits.company_day, day.estimated + day.held),
            Ceiling("Últimos 30 dias", limits and limits.company_month, month.estimated + month.held),
        ),
        warn_at=warn_at,
        tariffs=tariffs_of(rows),
        real_calls=sum(row.calls for row in rows if not row.simulated),
    )


async def warn_at(database: Database, who: Identity, percent: int) -> None:
    async with administering(
        database, who, Action.ASSISTANT_SETTINGS_CHANGED, who.company_id, Permission.MANAGE_ASSISTANT
    ) as operation:
        if not await operation.session.scalar(text("SELECT set_ai_warning(:percent)"), {"percent": percent}):
            raise TeamRefused("Defina antes os limites do assistente, em Administração.")
