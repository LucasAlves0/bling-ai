"""As sugestões que valem agora para quem está neste computador, e o que a pessoa escolheu sobre recebê-las.

Quem pergunta é provado pela sessão, e o computador, pelo vínculo dela. O banco confere a validade de cada sugestão em
toda leitura (migrações 0035 e 0036): o que mudou na venda, na regra, na pessoa ou no computador vale na hora.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import Row, text

from app.access.sessions import SessionIncomplete, Step, limits
from app.access.team import TeamRefused
from app.access.tokens import hash_token
from app.config import AccessSettings
from app.database.engine import Database
from app.integrations.secrets import ConnectionKeys
from app.offers.push import Target, address_hash, seal_target
from app.offers.results import Answer
from app.offers.settings import Mode


class AnswerRefused(Exception):
    """A resposta não foi guardada. A mensagem pode ser mostrada."""


@dataclass(frozen=True)
class Reader:
    """De onde vem a pergunta. `live` é a chave do servidor: sem ela, ninguém vê sugestão nenhuma."""

    database: Database
    access: AccessSettings
    session: str
    live: bool

    async def ask(self, call: str, **values: Any) -> Row:
        """`call` é uma função das migrações 0035 e 0036, que devolve a etapa da sessão em `step`."""
        values |= {"session": hash_token(self.session), **limits(self.access)}
        async with self.database.transaction() as session:
            found = (await session.execute(text(call), values)).one()
        if (step := Step(found.step)) is not Step.READY:
            raise SessionIncomplete(step)
        return found


@dataclass(frozen=True)
class OfferView:
    id: uuid.UUID
    order: str | None
    trigger: str
    trigger_code: str | None
    offer: str
    offer_code: str | None
    note: str | None
    unit: str
    available: Decimal
    created_at: datetime
    expires_at: datetime
    seen_at: datetime | None


@dataclass(frozen=True)
class Inbox:
    mode: Mode
    computer: bool  # este computador está autorizado para esta pessoa
    paused: bool
    subscribed: bool
    now: datetime  # no relógio do banco, que decide os prazos
    offers: tuple[OfferView, ...]


def _offer(row: dict[str, Any]) -> OfferView:
    moment = lambda name: row[name] and datetime.fromisoformat(row[name])  # noqa: E731
    return OfferView(
        id=uuid.UUID(row["id"]),
        order=row["number"],
        trigger=row["trigger"],
        trigger_code=row["trigger_code"],
        offer=row["offer"],
        offer_code=row["offer_code"],
        note=row["note"],
        unit=row["unit"],
        available=Decimal(row["available"]),
        created_at=moment("created_at"),
        expires_at=moment("expires_at"),
        seen_at=moment("seen_at"),
    )


@dataclass(frozen=True)
class RecentOffer:
    """Uma que já saiu da tela, mas que a pessoa ainda pode responder."""

    id: uuid.UUID
    order: str | None
    trigger: str
    trigger_code: str | None
    offer: str
    offer_code: str | None
    unit: str
    created_at: datetime
    offered: bool  # já disse que ofereceu


async def recent_offers(reader: Reader) -> tuple[RecentOffer, ...]:
    found = await reader.ask("SELECT * FROM recent_offers(:session, :idle, :seller_idle)")
    return tuple(
        RecentOffer(
            id=uuid.UUID(row["id"]),
            order=row["number"],
            trigger=row["trigger"],
            trigger_code=row["trigger_code"],
            offer=row["offer"],
            offer_code=row["offer_code"],
            unit=row["unit"],
            created_at=datetime.fromisoformat(row["created_at"]),
            offered=row["offered"],
        )
        for row in found.offers
    )


async def answer(reader: Reader, offer: uuid.UUID, kind: Answer) -> None:
    """O que a pessoa fez com a sugestão. Repetir a mesma resposta não muda nada."""
    call = "SELECT * FROM answer_offer(:session, :offer, :kind, :idle, :seller_idle)"
    result = (await reader.ask(call, offer=offer, kind=kind.value)).result
    if result == "missing":
        raise AnswerRefused("Esta sugestão não está mais disponível para você.")
    if result == "late":
        raise AnswerRefused("O prazo para responder a esta sugestão passou.")
    if result == "conflict":
        raise AnswerRefused("Você já respondeu a esta sugestão.")


async def read_inbox(reader: Reader) -> Inbox:
    found = await reader.ask("SELECT * FROM offer_inbox(:session, :live, :idle, :seller_idle)", live=reader.live)
    return Inbox(
        mode=Mode(found.mode),
        computer=found.computer is not None,
        paused=found.paused,
        subscribed=found.subscribed,
        now=found.now,
        offers=tuple(map(_offer, found.offers)),
    )


async def mark_seen(reader: Reader, offers: Sequence[uuid.UUID]) -> None:
    """A pessoa teve a sugestão à vista. Chegar à página não é o mesmo que ser vista."""
    await reader.ask("SELECT * FROM mark_offers_seen(:session, :offers, :idle, :seller_idle)", offers=list(offers))


async def pause(reader: Reader, paused: bool) -> None:
    await reader.ask("SELECT pause_my_offers(:session, :paused, :idle, :seller_idle) AS step", paused=paused)


async def subscribe(reader: Reader, company: uuid.UUID, keys: ConnectionKeys, target: Target) -> None:
    """Este navegador passa a avisar esta pessoa, e mais ninguém."""
    subscription = uuid.uuid4()
    async with reader.database.transaction() as session:
        outcome = await session.scalar(
            text("SELECT subscribe_push(:session, :id, :endpoint, :version, :sealed, :idle, :seller_idle)"),
            {
                "session": hash_token(reader.session),
                "id": subscription,
                "endpoint": address_hash(target),
                "version": keys.require(),
                "sealed": seal_target(keys, company, subscription, target),
                **limits(reader.access),
            },
        )
    if outcome == "no_computer":
        raise TeamRefused("Peça primeiro a autorização deste computador, em Configurações.")
    if outcome != "subscribed":
        raise SessionIncomplete(Step(outcome))


async def unsubscribe(reader: Reader) -> None:
    await reader.ask("SELECT unsubscribe_push(:session, :idle, :seller_idle) AS step")


async def receive(reader: Reader, push: uuid.UUID) -> bool:
    """O navegador recebeu o aviso. Verdadeiro se ainda deve mostrá-lo a quem está nele."""
    call = "SELECT * FROM receive_offer_push(:session, :push, :live, :idle, :seller_idle)"
    return (await reader.ask(call, push=push, live=reader.live)).show
