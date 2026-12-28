"""O que a pessoa mandou o Teseu lembrar, nesta empresa. Desligada até ela ligar.

Três coisas diferentes: as conversas (conversations.py), esta memória e o conhecimento da loja, que é de todos e da
entrega 13. Nada passa de uma para outra sozinho: aqui só entra um texto que a própria pessoa escreveu e confirmou.
"""

import re
import uuid
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.access.context import Identity, company_transaction
from app.assistant.conversations import Conflict, NotFound, State
from app.assistant.phrases import fold
from app.database.engine import Database
from app.database.models import ChatAnswer, ChatMemory, ChatMemoryItem, Conversation

MAX_ITEMS = 30
MAX_LENGTH = 200
REFUSED = (
    "A memória não guarda senhas, códigos de acesso, documentos, telefones, e-mails nem dados de clientes. "
    "Escreva sem eles."
)
_OFF = "Ligue a memória antes de guardar algo nela."
_SECRET_WORDS = re.compile(
    r"\b(senhas?|password|token|codigo de acesso|chave de acesso|chave pix|api key|cpf|cnpj|rg|cartao)\b"
)
# Oito algarismos ou mais, com ou sem pontuação no meio: telefone, documento ou cartão.
_LONG_NUMBER = re.compile(r"(?:\d[ .()/+-]*){8,}")
_EMAIL = re.compile(r"\S+@\S+")
_OPAQUE = re.compile(r"(?=\S*\d)(?=\S*[A-Za-z])\S{20,}")
_CONTROL = re.compile(r"[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]")


class Origin(StrEnum):
    SETTINGS = "settings"
    CONVERSATION = "conversation"


class Refused(Exception):
    """O texto não pode ser guardado. A frase é da aplicação e não repete o texto."""


@dataclass(frozen=True)
class Item:
    id: uuid.UUID
    text: str
    origin: Origin
    conversation: uuid.UUID | None
    created_at: datetime
    changed_at: datetime | None


@dataclass(frozen=True)
class Memory:
    enabled: bool
    items: tuple[Item, ...]


def checked(text: str) -> str:
    """O texto como será guardado. Uma barreira contra descuidos, e não uma garantia: a pessoa também é avisada."""
    clean = " ".join(_CONTROL.sub(" ", text).split())
    if not 3 <= len(clean) <= MAX_LENGTH:
        raise Refused(f"Escreva de 3 a {MAX_LENGTH} caracteres.")
    if _SECRET_WORDS.search(fold(clean)) or any(one.search(clean) for one in (_LONG_NUMBER, _EMAIL, _OPAQUE)):
        raise Refused(REFUSED)
    return clean


def _item(row: ChatMemoryItem) -> Item:
    return Item(row.id, row.body, Origin(row.origin), row.conversation_id, row.created_at, row.changed_at)


async def _enabled(session: AsyncSession, *, lock: bool = False) -> bool:
    query = select(ChatMemory.enabled)
    return bool(await session.scalar(query.with_for_update() if lock else query))


async def _items(session: AsyncSession) -> tuple[Item, ...]:
    return tuple(map(_item, await session.scalars(select(ChatMemoryItem).order_by(ChatMemoryItem.id))))


async def _interrupt(session: AsyncSession) -> None:
    """O que está sendo escrito pode ter usado a memória que mudou. A transmissão percebe em até um segundo."""
    await session.execute(
        update(ChatAnswer)
        .where(ChatAnswer.state == State.RUNNING)
        .values(state=State.INTERRUPTED, ended_at=func.clock_timestamp())
    )


async def read(database: Database, who: Identity) -> Memory:
    async with company_transaction(database, who) as operation:
        return Memory(await _enabled(operation.session), await _items(operation.session))


async def active(database: Database, who: Identity) -> tuple[str, ...]:
    """O que vai para o modelo: nada, se a memória estiver desligada."""
    async with company_transaction(database, who) as operation:
        if not await _enabled(operation.session):
            return ()
        return tuple(item.text for item in await _items(operation.session))


async def switch(database: Database, who: Identity, enabled: bool) -> None:
    """Desligar não apaga: para de usar na mesma hora."""
    async with company_transaction(database, who) as operation:
        values = {"enabled": enabled, "changed_at": func.now()}
        await operation.session.execute(
            insert(ChatMemory)
            .values(company_id=who.company_id, user_id=who.user_id, **values)
            .on_conflict_do_update(index_elements=["company_id", "user_id"], set_=values)
        )
        if not enabled:
            await _interrupt(operation.session)


async def add(database: Database, who: Identity, text: str, conversation: uuid.UUID | None = None) -> Item:
    """Guardar de novo o mesmo texto devolve o que já existia."""
    body = checked(text)
    async with company_transaction(database, who) as operation:
        session = operation.session
        if not await _enabled(session, lock=True):  # a trava também faz a contagem valer com duas abas
            raise Conflict(_OFF)
        if conversation and not await session.scalar(select(Conversation.id).where(Conversation.id == conversation)):
            raise NotFound
        if known := await session.scalar(select(ChatMemoryItem).where(ChatMemoryItem.body == body)):
            return _item(known)
        if await session.scalar(select(func.count()).select_from(ChatMemoryItem)) >= MAX_ITEMS:
            raise Conflict(f"A memória guarda até {MAX_ITEMS} itens. Apague um antes.")
        row = ChatMemoryItem(
            company_id=who.company_id,
            user_id=who.user_id,
            body=body,
            origin=Origin.CONVERSATION if conversation else Origin.SETTINGS,
            conversation_id=conversation,
        )
        session.add(row)
        await session.flush()
        await session.refresh(row)
        return _item(row)


async def edit(database: Database, who: Identity, item: uuid.UUID, text: str) -> Item:
    body = checked(text)
    async with company_transaction(database, who) as operation:
        session = operation.session
        await _enabled(session, lock=True)
        if await session.scalar(
            select(ChatMemoryItem.id).where(ChatMemoryItem.body == body, ChatMemoryItem.id != item)
        ):
            raise Conflict("Isto já está na memória.")
        row = await session.scalar(
            update(ChatMemoryItem)
            .where(ChatMemoryItem.id == item)
            .values(body=body, changed_at=func.now())
            .returning(ChatMemoryItem)
        )
        if row is None:
            raise NotFound
        await _interrupt(session)
        return _item(row)


async def forget(database: Database, who: Identity, item: uuid.UUID | None = None) -> None:
    """Apaga um item, ou todos. Repetir não é erro."""
    async with company_transaction(database, who) as operation:
        query = delete(ChatMemoryItem)
        await operation.session.execute(query.where(ChatMemoryItem.id == item) if item else query)
        await _interrupt(operation.session)
