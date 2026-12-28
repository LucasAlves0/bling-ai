"""A entrada dos avisos: quem é a empresa, se a mensagem é do Bling e se já foi gravada.

A resposta de sucesso só sai depois de o aviso e a tarefa dele estarem no banco, na mesma transação. Se algo falhar
antes disso, o Bling recebe um erro e envia de novo.
"""

import logging
import uuid
from enum import StrEnum

from procrastinate import App, PsycopgConnector
from sqlalchemy import text

from app.access.actions import Action
from app.access.audit import Subject, audited
from app.access.context import Identity
from app.access.permissions import Permission
from app.database.engine import Database
from app.integrations.codes import Connector
from app.integrations.secrets import ConnectionKeys, Kind, Owner
from app.jobs.queue import enqueue
from app.pos.events import OrderEvent, read_event, signature_is_valid, well_signed

logger = logging.getLogger("uvicorn.error")

EVENT_TASK = "pdv.evento"


class NotFromBling(Exception):
    """Endereço desconhecido, sem assinatura ou com a assinatura errada. Quem envia não descobre qual dos três."""


class Received(StrEnum):
    NEW = "received"
    REPEATED = "repeated"


class NotAccepted(Exception):
    """Autêntico, mas não pode entrar. O código é o do banco (`receive_bling_event`)."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__("O aviso não foi aceito.")


class SourceChanged(Exception):
    def __init__(self) -> None:
        super().__init__("A conexão com o Bling mudou, ou não existe. Confira a página antes de tentar de novo.")


def _producer() -> App:
    queue = App(connector=PsycopgConnector())

    @queue.task(name=EVENT_TASK)
    def process(**_: object) -> None:
        raise RuntimeError("Só o worker processa os avisos.")

    return queue


_QUEUE = _producer()


async def receive(
    database: Database, keys: ConnectionKeys, source: uuid.UUID, body: bytes, signature: str | None
) -> Received:
    if signature is None or not well_signed(signature):
        raise NotFromBling()
    async with database.transaction() as session:
        found = (await session.execute(text("SELECT * FROM find_bling_event_source(:id)"), {"id": source})).one()
    if found.company is None:
        raise NotFromBling()
    owner = Owner(found.company, Connector(found.connector), str(source))
    if not signature_is_valid(body, signature, keys.open(owner, Kind.WEBHOOK, found.key_version, found.secret)):
        raise NotFromBling()
    event = read_event(body)
    if event.account != found.account:
        # Assinado com o segredo certo e de outra conta: o cadastro ligou o aplicativo à empresa errada.
        raise NotAccepted("other_account")
    return await _keep(database, source, event)


async def _keep(database: Database, source: uuid.UUID, event: OrderEvent) -> Received:
    call = text(
        "SELECT * FROM receive_bling_event(:source, :event, :kind, :order, :store, :seller, :status, :total, :occurred)"
    )
    values = {
        "source": source,
        "event": event.event_id,
        "kind": event.kind.value,
        "order": event.order,
        "store": event.store,
        "seller": event.seller,
        "status": event.status,
        "total": event.total,
        "occurred": event.occurred_at,
    }
    async with database.transaction() as session:
        kept = (await session.execute(call, values)).one()
        if kept.outcome == Received.NEW:
            await enqueue(session, _QUEUE, EVENT_TASK, str(kept.event), evento=str(kept.event))
    if kept.outcome not in list(Received):
        raise NotAccepted(kept.outcome)
    return Received(kept.outcome)


async def register_source(
    database: Database, keys: ConnectionKeys, who: Identity, connector: Connector, account: str, secret: str
) -> uuid.UUID:
    """Quem registra afirma que o aplicativo dos avisos e a conexão em uso são da mesma conta do Bling.

    O Teseu não tem como provar isso sozinho (docs/decisions/0001-conectores-do-bling.md). Conectar de novo desfaz a
    afirmação: os códigos do aviso podem passar a ser de outra conta.
    """
    source = uuid.uuid4()
    sealed = keys.seal(Owner(who.company_id, connector, str(source)), Kind.WEBHOOK, secret)
    async with audited(database, who, Action.EVENT_SOURCE_REGISTERED, source) as operation:
        operation.access.require(Permission.MANAGE_UNITS)
        kept = await operation.session.scalar(
            text("SELECT register_bling_event_source(:connector, :account, :id, :key, :secret)"),
            {"connector": connector.value, "account": account, "id": source, "key": keys.newest, "secret": sealed},
        )
        if not kept:
            raise SourceChanged()
    return source


async def remove_source(database: Database, who: Identity, connector: Connector) -> None:
    subject = Subject()
    async with audited(database, who, Action.EVENT_SOURCE_REMOVED, subject) as operation:
        operation.access.require(Permission.MANAGE_UNITS)
        subject.id = await operation.session.scalar(
            text("SELECT remove_bling_event_source(:connector)"), {"connector": connector.value}
        )
        if subject.id is None:
            raise SourceChanged()
