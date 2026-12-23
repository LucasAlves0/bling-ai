"""Fila persistente: enfileirar, tentar de novo com espera crescente e não repetir efeitos.

A fila entrega cada tarefa **ao menos uma vez**: se o worker cair depois do efeito e antes de
registrar o fim, ela volta. Por isso toda tarefa tem uma chave, e o efeito é gravado na mesma
transação que a linha de `task_results` com essa chave. Na segunda vez, a linha já existe.
"""

import asyncio
import logging
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from procrastinate import App, JobContext, PsycopgConnector, RetryDecision
from procrastinate.exceptions import AlreadyEnqueued, ConnectorException
from procrastinate.jobs import Job
from procrastinate.retry import BaseRetryStrategy
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import DatabaseSettings
from app.database.engine import POOL_TIMEOUT_SECONDS, Database
from app.database.errors import DatabaseError, translate
from app.database.models import TaskResult

logger = logging.getLogger("app.jobs")

MAX_ATTEMPTS = 5  # execuções no total, contando a primeira
FIRST_DELAY_SECONDS = 2
MAX_DELAY_SECONDS = 300
MAX_KEY_LENGTH = 200

Result = dict[str, Any]
Compute = Callable[..., Awaitable[Result]]
Effect = Callable[[AsyncSession, Result], Awaitable[None]]


class TaskCancelled(Exception):
    """A tarefa se cancelou sem o worker estar encerrando: é uma falha dela, com tentativas contadas."""


class PermanentFailure(Exception):
    """Tentar de novo não resolve, como um arquivo em formato inválido. A tarefa falha na hora."""


@dataclass(frozen=True)
class Backoff(BaseRetryStrategy):
    """Espera 2, 4, 8… segundos, com teto. A parte sorteada evita que várias voltem juntas."""

    max_attempts: int = MAX_ATTEMPTS
    first_delay: float = FIRST_DELAY_SECONDS

    def exhausted(self, job: Job) -> bool:
        return job.attempts + 1 >= self.max_attempts

    def get_retry_decision(self, *, exception: BaseException, job: Job) -> RetryDecision | None:
        if isinstance(exception, asyncio.CancelledError):
            # O worker está encerrando. A culpa não é da tarefa: ela volta já, mesmo na última tentativa.
            return RetryDecision(retry_in={"seconds": 0})
        if isinstance(exception, PermanentFailure) or self.exhausted(job):
            return None
        delay = min(self.first_delay * 2**job.attempts, MAX_DELAY_SECONDS)
        return RetryDecision(retry_in={"seconds": delay * random.uniform(0.75, 1.25)})  # noqa: S311 (não é segredo)


async def record_once(database: Database, task: str, key: str, result: Result, effect: Effect | None) -> bool:
    """Grava o efeito e a conclusão juntos. False se a tarefa já tinha sido concluída."""
    async with database.transaction() as session:
        # Duas execuções simultâneas: a segunda espera aqui até a primeira confirmar ou desfazer.
        statement = insert(TaskResult).values(task=task, key=key, result=result).on_conflict_do_nothing()
        inserted = await session.scalar(statement.returning(TaskResult.key))
        if inserted is None:
            return False
        if effect is not None:
            await effect(session, result)
        return True


def idempotent_task(
    queue: App,
    name: str,
    *,
    timeout: float,
    effect: Effect | None = None,
    retry: BaseRetryStrategy | None = None,
) -> Callable[[Compute], Compute]:
    """Registra uma tarefa em duas etapas.

    A função calcula, fora de qualquer transação, e pode ser repetida. `effect` grava, dentro da
    transação que registra a conclusão. Um efeito fora do banco, como um e-mail, não tem essa
    garantia: o serviço de destino precisa aceitar uma chave que evite a repetição.
    """

    def register(compute: Compute) -> Compute:
        async def execute(context: JobContext, *, key: str, **arguments: Any) -> None:
            database: Database = context.additional_context["database"]
            label = f"{name} id={context.job.id} tentativa={context.job.attempts + 1}"
            try:
                async with asyncio.timeout(timeout):
                    async with database.transaction() as session:
                        done = await session.get(TaskResult, (name, key)) is not None
                    if not done:
                        result = await compute(attempt=context.job.attempts + 1, **arguments)
                        done = not await record_once(database, name, key, result, effect)
            except asyncio.CancelledError:
                logger.warning("Tarefa interrompida: %s erro=CancelledError", label)
                if context.abort_reason() is None and not asyncio.current_task().cancelling():
                    raise TaskCancelled() from None
                raise
            except Exception as exc:
                # Só o tipo: a mensagem pode trazer dados do evento ou do arquivo.
                reason = exc.diagnosis if isinstance(exc, DatabaseError) else type(exc).__name__
                logger.warning("Tarefa interrompida: %s erro=%s", label, reason)
                raise
            logger.info("Tarefa %s: %s", "já concluída antes, sem repetir" if done else "concluída", label)

        # Permite reconhecer uma tarefa que terminou sem conseguir avisar a fila.
        execute.time_limit = timeout
        queue.task(name=name, retry=retry or Backoff(), pass_context=True)(execute)
        return compute

    return register


def create_queue(settings: DatabaseSettings, *registrars: Callable[[App], None], max_connections: int = 4) -> App:
    """A conexão só abre com `open_async`, no worker. Quem enfileira usa a própria transação."""
    arguments = settings.connection("bling-ai-fila")
    # A fila só enxerga o próprio esquema.
    arguments["options"] = "-c search_path=fila -c timezone=UTC -c statement_timeout=30s"
    connector = PsycopgConnector(kwargs=arguments, min_size=1, max_size=max_connections, timeout=POOL_TIMEOUT_SECONDS)
    queue = App(connector=connector)
    for register in registrars:
        register(queue)
    return queue


async def enqueue(session: AsyncSession, queue: App, task: str, key: str, **arguments: Any) -> int | None:
    """Enfileira na transação de quem chama: se ela for desfeita, a tarefa não existe.

    None se já há uma igual esperando. Os argumentos ficam gravados na fila e aparecem em
    diagnósticos: envie identificadores, nunca o conteúdo nem dados pessoais.
    """
    if not key or len(key) > MAX_KEY_LENGTH:
        raise ValueError(f"A chave precisa ter de 1 a {MAX_KEY_LENGTH} caracteres.")
    try:
        # O ponto de retorno preserva a transação de quem chama se a tarefa for repetida. A conexão
        # precisa ser pedida dentro dele: o SQLAlchemy só o cria no banco nesse momento.
        async with session.begin_nested():
            connection = await (await session.connection()).get_raw_connection()
            configured = queue.configure_task(
                task, allow_unknown=False, connection=connection.driver_connection, queueing_lock=f"{task}:{key}"
            )
            return await configured.defer_async(key=key, **arguments)
    except AlreadyEnqueued:
        return None
    except ConnectorException as exc:
        # O erro original vem encadeado e pode citar os argumentos.
        raise translate(exc.__cause__) from None
