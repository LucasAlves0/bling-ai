"""Alertas da loja: regras fixas sobre as vendas acompanhadas, mostradas só dentro do Teseu. Desenho em docs/PANEL.md.

Nenhum modelo de IA participa. Um alerta fala do que aconteceu na loja; uma sugestão de venda é outra coisa, e vive em
app/offers. O banco decide o que vale agora e quem o vê, ao criar e de novo a cada leitura.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import select, text

from app.access.actions import Action
from app.access.audit import Subject
from app.access.context import Identity, Operation, company_transaction
from app.access.permissions import Permission, Role
from app.access.team import TeamRefused, administering
from app.database.engine import Database
from app.database.models import AlertRule, AlertSettings, Unit
from app.jobs.worker import Chore

EVERY_SECONDS = 15
SIMULATED_DAYS = 7


class Kind(StrEnum):
    NEW_SALE = "new_sale"
    CANCELLED = "cancelled_sale"
    HIGH_VALUE = "high_value"
    STALLED = "stalled_sale"


class Priority(StrEnum):
    NORMAL = "normal"
    HIGH = "high"


# Um vendedor não recebe: ele já acompanha as próprias vendas na Central.
RECIPIENTS = (Role.OWNER, Role.ADMIN, Role.MANAGER)


@dataclass(frozen=True)
class Content:
    kind: Kind
    title: str
    unit: uuid.UUID | None
    amount: Decimal | None
    minutes: int | None
    roles: tuple[Role, ...]
    priority: Priority
    cooldown_minutes: int
    ends_at: datetime | None


@dataclass(frozen=True)
class Version:
    id: uuid.UUID
    number: int
    content: Content
    unit_name: str | None
    simulated: bool
    active_since: datetime | None


@dataclass(frozen=True)
class Known:
    """Uma regra: a versão mais nova e, se for outra, a que está em vigor."""

    rule: uuid.UUID
    newest: Version
    active: Version | None


@dataclass(frozen=True)
class Simulation:
    found: int
    busiest_day: int
    doubtful: int  # vendas do período sem confirmação, que nunca virariam alerta
    numbers: tuple[str, ...]


def _version(row: AlertRule, unit_name: str | None) -> Version:
    content = Content(
        Kind(row.kind),
        row.title,
        row.unit_id,
        row.amount,
        row.minutes,
        tuple(Role(one) for one in row.roles),
        Priority(row.priority),
        row.cooldown_minutes,
        row.ends_at,
    )
    return Version(row.id, row.number, content, unit_name, row.simulated_at is not None, row.active_since)


async def is_on(database: Database, who: Identity) -> bool:
    async with company_transaction(database, who) as operation:
        operation.access.units_for(Permission.VIEW_OFFER_RESULTS)
        asked = select(AlertSettings.enabled_since).where(AlertSettings.company_id == who.company_id)
        return await operation.session.scalar(asked) is not None


async def read_rules(database: Database, who: Identity) -> list[Known]:
    kept = AlertRule
    async with company_transaction(database, who) as operation:
        operation.access.require(Permission.MANAGE_RULES)
        asked = (
            select(kept, Unit.name)
            .outerjoin(Unit, Unit.id == kept.unit_id)
            .where(kept.company_id == who.company_id, kept.archived_at.is_(None))
            .order_by(kept.rule_id, kept.number.desc())
        )
        rows = (await operation.session.execute(asked)).all()
    found: dict[uuid.UUID, list[Version]] = {}
    for row, unit_name in rows:
        found.setdefault(row.rule_id, []).append(_version(row, unit_name))
    return [
        Known(rule, versions[0], next((one for one in versions if one.active_since is not None), None))
        for rule, versions in found.items()
    ]


async def save(database: Database, who: Identity, rule: uuid.UUID | None, content: Content) -> uuid.UUID:
    """Uma versão nova. A que está em vigor continua até a nova ser ativada."""
    subject = Subject(rule)
    async with administering(database, who, Action.ALERT_RULE_SAVED, subject, Permission.MANAGE_RULES) as operation:
        made = await operation.session.scalar(
            text(
                "SELECT save_alert_rule(:rule, :kind, :title, :unit, CAST(:amount AS numeric), "
                "CAST(:minutes AS integer), CAST(:roles AS text[]), "
                ":priority, :cooldown, CAST(:ends_at AS timestamptz))"
            ),
            {
                "rule": rule,
                "kind": content.kind.value,
                "title": content.title,
                "unit": content.unit,
                "amount": content.amount,
                "minutes": content.minutes,
                "roles": [one.value for one in content.roles],
                "priority": content.priority.value,
                "cooldown": content.cooldown_minutes,
                "ends_at": content.ends_at,
            },
        )
        if made is None:
            raise TeamRefused("A regra não foi gravada: ela não existe mais, a unidade fechou ou já há 20 regras.")
        subject.id = await _rule_of(operation, made)
        return made


async def simulate(database: Database, who: Identity, version: uuid.UUID) -> Simulation:
    async with company_transaction(database, who) as operation:
        operation.access.require(Permission.MANAGE_RULES)
        asked = text("SELECT * FROM simulate_alert_rule(:version, :days)")
        found = (await operation.session.execute(asked, {"version": version, "days": SIMULATED_DAYS})).one()
    if found.matches is None:
        raise TeamRefused("Esta regra não existe mais. Abra a tela de novo.")
    return Simulation(found.matches, found.busiest, found.doubtful, tuple(found.numbers))


async def _rule_of(operation: Operation, version: uuid.UUID) -> uuid.UUID | None:
    """A trilha fala da regra, e não de cada versão."""
    asked = select(AlertRule.rule_id).where(
        AlertRule.company_id == operation.access.company_id, AlertRule.id == version
    )
    return await operation.session.scalar(asked)


async def activate(database: Database, who: Identity, version: uuid.UUID) -> None:
    subject = Subject()
    async with administering(database, who, Action.ALERT_RULE_ACTIVATED, subject, Permission.MANAGE_RULES) as operation:
        subject.id = await _rule_of(operation, version)
        if not await operation.session.scalar(text("SELECT activate_alert_rule(:version)"), {"version": version}):
            raise TeamRefused(
                "Só a versão mais nova, simulada e dentro do prazo pode ser ativada. Abra a tela de novo."
            )


async def stop(database: Database, who: Identity, rule: uuid.UUID, *, archive: bool) -> None:
    action = Action.ALERT_RULE_ARCHIVED if archive else Action.ALERT_RULE_PAUSED
    async with administering(database, who, action, rule, Permission.MANAGE_RULES) as operation:
        asked = text("SELECT stop_alert_rule(:rule, :archive)")
        if not await operation.session.scalar(asked, {"rule": rule, "archive": archive}):
            raise TeamRefused("Esta regra não existe mais. Abra a tela de novo.")


async def switch(database: Database, who: Identity, on: bool) -> None:
    action = Action.ALERT_SETTINGS_CHANGED
    async with administering(database, who, action, who.company_id, Permission.MANAGE_RULES) as operation:
        await operation.session.execute(text("SELECT set_alerts(:on)"), {"on": on})


async def read_mine(database: Database, who: Identity) -> list:
    async with company_transaction(database, who) as operation:
        operation.access.units_for(Permission.VIEW_OFFER_RESULTS)
        return list((await operation.session.execute(text("SELECT * FROM my_alerts()"))).all())


async def mark_seen(database: Database, who: Identity, alerts: Sequence[uuid.UUID]) -> None:
    async with company_transaction(database, who) as operation:
        operation.access.units_for(Permission.VIEW_OFFER_RESULTS)
        await operation.session.execute(text("SELECT see_alerts(:alerts)"), {"alerts": list(alerts)})


async def evaluate(database: Database) -> int:
    async with database.transaction() as session:
        return await session.scalar(text("SELECT evaluate_alerts()"))


async def _evaluate(database: Database) -> None:
    await evaluate(database)


def alert_chore() -> Chore:
    return Chore("avaliar alertas", EVERY_SECONDS, _evaluate)
