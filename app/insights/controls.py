"""O que pode ser desligado na empresa, reunido em uma leitura. Desligar é de cada serviço, com as travas dele.

Aqui não há permissão nova nem atalho: a tela só mostra o que a pessoa já podia fazer em outro lugar. Conversas não
aparecem, nem em número.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from sqlalchemy import func, select, text

from app.access.context import Identity, company_transaction
from app.access.permissions import Permission
from app.assistant import settings as assistant_settings
from app.database.engine import Database
from app.database.models import AlertSettings, AuditEvent
from app.integrations.contracts import AccessState
from app.offers.settings import Mode, read_mode
from app.pos.operations import FeedState, read_feed


class Switch(StrEnum):
    """Cada um tem uma rota que o desliga. A página sabe qual."""

    BLING = "bling"
    EVENTS = "avisos"
    OFFERS = "sugestoes"
    ASSISTANT = "assistente"
    ALERTS = "alertas"


# Quem já podia desligar cada um. Mudar isto não abre nada: a rota de cada serviço confere de novo.
WHO = {
    Switch.BLING: Permission.MANAGE_BLING,
    Switch.EVENTS: Permission.MANAGE_UNITS,
    Switch.OFFERS: Permission.MANAGE_RULES,
    Switch.ASSISTANT: Permission.MANAGE_ASSISTANT,
    Switch.ALERTS: Permission.MANAGE_RULES,
}


@dataclass(frozen=True)
class Control:
    switch: Switch
    on: bool
    can: bool  # quem pergunta pode desligar


@dataclass(frozen=True)
class Tally:
    action: str
    succeeded: int
    denied: int
    failed: int
    last_at: datetime


@dataclass(frozen=True)
class Controls:
    at: datetime
    controls: tuple[Control, ...]
    trail: tuple[Tally, ...]
    sessions: int
    people: int
    ended: Mapping[str, int]  # nas últimas 24 horas, por motivo


async def read_controls(
    database: Database, who: Identity, period: timedelta, *, bling: AccessState, events_enabled: bool
) -> Controls:
    event = AuditEvent
    outcomes = {one: func.count().filter(event.outcome == one) for one in ("succeeded", "denied", "failed")}
    async with company_transaction(database, who) as operation:
        operation.access.require(Permission.VIEW_AUDIT)
        session, access = operation.session, operation.access
        now = await session.scalar(select(func.clock_timestamp()))
        counted = (
            select(event.action, *outcomes.values(), func.max(event.occurred_at))
            .where(event.company_id == who.company_id, event.occurred_at > now - period)
            .group_by(event.action)
            .order_by(func.max(event.occurred_at).desc())
        )
        trail = tuple(Tally(*row) for row in (await session.execute(counted)).all())
        sessions = (await session.execute(text("SELECT * FROM company_sessions()"))).one()
        feed = await read_feed(session, who, enabled=events_enabled)
        asked = select(AlertSettings.enabled_since).where(AlertSettings.company_id == who.company_id)
        alerting = await session.scalar(asked) is not None
        may = {switch: access.allows(permission) for switch, permission in WHO.items()}
    on = {
        Switch.BLING: bling not in (AccessState.NONE, AccessState.DISCONNECTED),
        Switch.EVENTS: feed.avisos is FeedState.ON,
        Switch.OFFERS: (await read_mode(database, who)).mode is not Mode.OFF,
        Switch.ASSISTANT: (await assistant_settings.read(database, who)).enabled,
        Switch.ALERTS: alerting,
    }
    return Controls(
        now,
        tuple(Control(one, on[one], may[one]) for one in Switch),
        trail,
        sessions.opened,
        sessions.people,
        sessions.ended,
    )
