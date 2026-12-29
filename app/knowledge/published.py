"""Qual publicação da base técnica está em vigor."""

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import KnowledgePublication
from app.knowledge.contract import Channel


async def current(session: AsyncSession, channel: Channel) -> KnowledgePublication | None:
    """A publicação em vigor. Vencida, ela já não responde, mesmo antes de o worker a encerrar."""
    return await session.scalar(
        select(KnowledgePublication).where(
            KnowledgePublication.channel == channel.value,
            KnowledgePublication.ended_at.is_(None),
            KnowledgePublication.expires_at > func.clock_timestamp(),
        )
    )
