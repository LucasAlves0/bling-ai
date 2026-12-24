"""O envio dos e-mails: quem pede enfileira só um identificador, e o worker faz o resto.

O código do link nasce aqui, na hora do envio. Ele não passa pela API, pela fila, pelo banco nem pelo log:
só o hash é gravado, antes de a mensagem sair.
"""

import logging
import uuid
from collections.abc import Callable

import psycopg
from procrastinate import App, PsycopgConnector, SyncPsycopgConnector
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.access.tokens import new_token
from app.database.engine import Database
from app.jobs.queue import Backoff, Result, enqueue, idempotent_task
from app.mail import DeliveryFailed, DeliveryRefused, Mailer, compose

logger = logging.getLogger("app.jobs")

EMAIL = "acesso.email"
TIMEOUT_SECONDS = 90
# Cerca de 15 minutos de insistência: um servidor de e-mail fora do ar costuma demorar mais que um erro comum.
RETRY = Backoff(max_attempts=8, first_delay=10)


async def deliver(database: Database, mailer: Mailer, public_url: str, message: uuid.UUID, *, last: bool) -> Result:
    """Prepara e envia. O resultado só é gravado depois, então uma queda aqui repete o envio.

    Nenhuma transação fica aberta durante a conversa com o servidor de e-mail.
    """
    token, token_hash = new_token()
    async with database.transaction() as session:
        statement = text("SELECT * FROM prepare_email(:id, :hash)")
        found = (await session.execute(statement, {"id": message, "hash": token_hash})).one()
    if found.state != "send":
        return {"entrega": "dispensada"}  # cancelada, vencida, já usada ou de um banco restaurado
    mail = compose(
        found.kind,
        found.email,
        public_url=public_url,
        token=token,
        expires_at=found.expires_at,
        company=found.company,
        requested_at=found.requested_at,
    )
    try:
        await mailer.send(mail)
    except DeliveryRefused:
        return {"entrega": "recusada"}
    except DeliveryFailed:
        if not last:
            raise
        return {"entrega": "falhou"}
    return {"entrega": "enviada"}


async def _record(session: AsyncSession, result: Result) -> None:
    if result["entrega"] != "dispensada":
        values = {"id": uuid.UUID(result["mensagem"]), "sent": result["entrega"] == "enviada"}
        await session.execute(text("SELECT record_delivery(:id, :sent)"), values)


def register_mail_tasks(database: Database, mailer: Mailer, public_url: str) -> Callable[[App], None]:
    def register(queue: App) -> None:
        @idempotent_task(queue, EMAIL, timeout=TIMEOUT_SECONDS, effect=_record, retry=RETRY)
        async def send(*, attempt: int, mensagem: str) -> Result:
            last = attempt >= RETRY.max_attempts
            result = await deliver(database, mailer, public_url, uuid.UUID(mensagem), last=last)
            return {**result, "mensagem": mensagem}

    return register


def _producer(connector: PsycopgConnector | SyncPsycopgConnector) -> App:
    """Só para enfileirar, na conexão de quem chama: conhece o nome da tarefa e nunca abre uma conexão própria."""
    queue = App(connector=connector)

    @queue.task(name=EMAIL)
    def send(**_: object) -> None:
        raise RuntimeError("Só o worker envia e-mails.")

    return queue


_API_QUEUE = _producer(PsycopgConnector())
_OPS_QUEUE = _producer(SyncPsycopgConnector())


async def queue_mail(session: AsyncSession, message: uuid.UUID) -> None:
    """Na transação de quem pediu: ou os dois existem, ou nenhum."""
    await enqueue(session, _API_QUEUE, EMAIL, str(message), mensagem=str(message))


def queue_mail_from_ops(connection: psycopg.Connection, message: uuid.UUID) -> None:
    """Como `queue_mail`, para os comandos de ops, que usam uma conexão comum do psycopg."""
    task = _OPS_QUEUE.configure_task(
        EMAIL, allow_unknown=False, connection=connection, queueing_lock=f"{EMAIL}:{message}"
    )
    task.defer(key=str(message), mensagem=str(message))
