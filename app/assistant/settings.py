"""O que a empresa decidiu sobre o assistente. Sem uma decisão, ele está desligado."""

from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import select, text

from app.access.actions import Action
from app.access.context import Identity, company_transaction
from app.access.permissions import Permission
from app.access.team import TeamChanged, administering
from app.database.engine import Database
from app.database.models import AssistantSettings


@dataclass(frozen=True)
class Policy:
    enabled: bool = False
    fallback: bool = False  # se outro modelo aprovado pode responder quando o primeiro recusa
    models: tuple[str, ...] = ()  # na ordem do modo automático
    version: int = 0


async def read(database: Database, who: Identity) -> Policy:
    async with company_transaction(database, who) as operation:
        found = await operation.session.scalar(
            select(AssistantSettings).where(AssistantSettings.company_id == who.company_id)
        )
    return Policy(found.enabled, found.fallback, tuple(found.models), found.version) if found else Policy()


async def save(
    database: Database, who: Identity, version: int, *, enabled: bool, fallback: bool, models: Sequence[str]
) -> None:
    """Grava por cima da versão que estava na tela. Se outra pessoa gravou antes, nada muda."""
    async with administering(
        database, who, Action.ASSISTANT_SETTINGS_CHANGED, who.company_id, Permission.MANAGE_ASSISTANT
    ) as operation:
        saved = await operation.session.scalar(
            text("SELECT save_assistant_settings(:version, :enabled, :fallback, :models)"),
            {"version": version, "enabled": enabled, "fallback": fallback, "models": list(models)},
        )
        if saved is None:
            raise TeamChanged()


async def turn_off(database: Database, who: Identity) -> None:
    """Desliga agora, qualquer que seja a versão na tela: quem quer parar não pode esperar uma conferência."""
    while True:
        now = await read(database, who)
        try:
            await save(database, who, now.version, enabled=False, fallback=now.fallback, models=now.models)
        except TeamChanged:
            continue
        return
