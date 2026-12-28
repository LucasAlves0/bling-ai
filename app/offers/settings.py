"""Se a empresa avalia as vendas, e se alguém é avisado. Começa desligado."""

import uuid
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from sqlalchemy import select, text

from app.access.actions import Action
from app.access.context import Identity, company_transaction
from app.access.permissions import Permission
from app.access.team import TeamRefused, administering
from app.database.engine import Database
from app.database.models import OfferSettings


class Mode(StrEnum):
    OFF = "off"
    SHADOW = "shadow"  # avalia e registra, sem avisar ninguém
    LIVE = "live"


@dataclass(frozen=True)
class CurrentMode:
    mode: Mode = Mode.OFF
    since: datetime | None = None


async def _mode(session, company: uuid.UUID) -> CurrentMode:
    found = await session.scalar(select(OfferSettings).where(OfferSettings.company_id == company))
    return CurrentMode(Mode(found.mode), found.since) if found else CurrentMode()


async def read_mode(database: Database, identity: Identity) -> CurrentMode:
    async with company_transaction(database, identity) as operation:
        return await _mode(operation.session, identity.company_id)


async def set_mode(database: Database, identity: Identity, mode: Mode, *, live_allowed: bool) -> None:
    async with administering(
        database, identity, Action.OFFER_SETTINGS_CHANGED, identity.company_id, Permission.MANAGE_RULES
    ) as operation:
        if mode is Mode.LIVE and not live_allowed:
            raise TeamRefused("Os avisos estão desligados neste servidor. Use a avaliação em silêncio.")
        await operation.session.execute(text("SELECT set_offer_mode(:mode)"), {"mode": mode.value})
