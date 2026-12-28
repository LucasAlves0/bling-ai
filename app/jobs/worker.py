"""Processo que executa as tarefas, separado da API: cada um reinicia sem derrubar o outro."""

import asyncio
import logging
import os
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from procrastinate import App
from procrastinate.exceptions import ConnectorException, ProcrastinateException
from procrastinate.jobs import Status
from sqlalchemy import Row, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.engine import Database
from app.database.errors import DatabaseError, DatabaseFailure, translate
from app.jobs.queue import Backoff

logger = logging.getLogger("app.jobs")

_RECOVERY_LOCK = 7_303_002
REPORT_MARGIN_SECONDS = 60
STUCK_LOOKS = 3  # seguidas: depois de o computador dormir, a primeira ainda vê a fila de antes
_UNREPORTED = text("""
SELECT job.id, job.task_name, job.attempts
FROM fila.procrastinate_jobs AS job
JOIN unnest(CAST(:names AS text[]), CAST(:seconds AS float8[])) AS lim (name, seconds) ON lim.name = job.task_name
WHERE job.status = 'doing' AND (
    SELECT max(at) FROM fila.procrastinate_events WHERE job_id = job.id AND type = 'started'
) < now() - make_interval(secs => lim.seconds)
""")

# Há trabalho na hora, há lugar para ele, e ninguém pega nada. Com todos os lugares ocupados, a fila só está cheia.
_STUCK = text("""
SELECT EXISTS (SELECT FROM fila.procrastinate_jobs j WHERE j.status = 'todo' AND coalesce(j.scheduled_at,
           (SELECT min(e.at) FROM fila.procrastinate_events e WHERE e.job_id = j.id))
           < clock_timestamp() - make_interval(secs => :seconds))
   AND NOT EXISTS (SELECT FROM fila.procrastinate_events e WHERE e.type = 'started'
           AND e.at > clock_timestamp() - make_interval(secs => :seconds))
   AND (SELECT count(*) FROM fila.procrastinate_jobs j WHERE j.status = 'doing') < :places
""")


class Stuck(Exception):
    """O worker dá sinal, e não pega o que espera. Só um processo novo resolve."""


@dataclass(frozen=True)
class WorkerOptions:
    concurrency: int = 2  # tarefas ao mesmo tempo, neste processo
    grace_seconds: float = 20  # espera pelas tarefas em andamento ao encerrar
    stalled_seconds: float = 30  # sem sinal de vida por esse tempo, o worker é dado como morto
    reconnect_seconds: float = 2
    stuck_seconds: float = 120  # tarefas na hora, lugar para elas e nenhuma começando: a fila travou
    poll_seconds: float = 5  # tarefas novas avisam na hora; isto vale para as que esperam nova tentativa


async def recover_interrupted(database: Database, queue: App, stalled_seconds: float) -> int:
    """Devolve à fila as tarefas que ninguém mais está executando.

    A tarefa interrompida gasta uma tentativa: se for ela que derruba o worker, não volta para sempre.
    """
    recovered = 0
    async with database.transaction() as session:
        # Só um worker recupera por vez; dois fariam a mesma tarefa voltar duas vezes.
        if not await session.scalar(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": _RECOVERY_LOCK}):
            return 0
        abandoned = {
            job.id: job for job in await queue.job_manager.get_stalled_jobs(seconds_since_heartbeat=stalled_seconds)
        }
        abandoned |= {job.id: job for job in await _unreported(session, queue)}
        for job in abandoned.values():
            task = queue.tasks.get(job.task_name)
            strategy = task.retry_strategy if task else None
            exhausted = not isinstance(strategy, Backoff) or strategy.exhausted(job)
            if exhausted:
                await queue.job_manager.finish_job_by_id_async(job.id, Status.FAILED, delete_job=False)
            else:
                await queue.job_manager.retry_job_by_id_async(job.id, retry_at=datetime.now(UTC))
            recovered += 1
            outcome = "falhou, sem novas tentativas" if exhausted else "voltou à fila"
            logger.warning("Tarefa abandonada %s: %s id=%s", outcome, job.task_name, job.id)
    return recovered


async def _unreported(session: AsyncSession, queue: App) -> Sequence[Row]:
    """Tarefas de um worker vivo que passaram do próprio tempo limite.

    A função já parou, mas o banco estava fora do ar quando ela foi registrar o fim. Sem isto,
    ficariam "em andamento" até o worker reiniciar.
    """
    limits = {name: getattr(task.func, "time_limit", None) for name, task in queue.tasks.items()}
    names = [name for name, limit in limits.items() if limit is not None]
    seconds = [float(limits[name] + REPORT_MARGIN_SECONDS) for name in names]  # o psycopg recusa tipos misturados
    return (await session.execute(_UNREPORTED, {"names": names, "seconds": seconds})).all()


@dataclass(frozen=True)
class Chore:
    """Algo que o worker faz de tempos em tempos. Outro worker pode fazer o mesmo ao mesmo tempo: precisa ser seguro."""

    name: str
    every_seconds: float
    do: Callable[[Database], Awaitable[None]]
    limit_seconds: float = 300  # uma volta presa não impede todas as seguintes


class Worker:
    def __init__(
        self,
        database: Database,
        queue: App,
        options: WorkerOptions | None = None,
        chores: Sequence[Chore] = (),
        on_stuck: Callable[[], None] = lambda: None,
    ) -> None:
        self._on_stuck = on_stuck  # chamado antes de tentar encerrar: quem travou pode não conseguir
        self._database, self._queue, self._chores = database, queue, chores
        self._options = options or WorkerOptions()
        self._stopping = asyncio.Event()

    def stop(self) -> None:
        """Não pega tarefas novas e espera as atuais, até `grace_seconds`."""
        self._stopping.set()

    async def run(self) -> None:
        """Trabalha até `stop()`. Se o banco cair, espera e recomeça sozinho."""
        waiting = False
        while not self._stopping.is_set():
            if await self._database.is_available():
                if waiting:
                    logger.info("Banco de dados de volta.")
                waiting = False
                try:
                    await self._session()
                except (ProcrastinateException, DatabaseError) as exc:
                    error = exc if isinstance(exc, DatabaseError) else translate(exc.__cause__)
                    if isinstance(error, DatabaseFailure) and error.needs_setup:
                        raise error from None  # insistir não cria uma tabela nem uma permissão
                    what = "Falha na fila" if isinstance(error, DatabaseFailure) else "Conexão com a fila perdida"
                    logger.warning("%s: %s", what, error.diagnosis)
            elif not waiting:
                waiting = True
                logger.warning(
                    "Banco de dados indisponível. Nova tentativa a cada %g s.", self._options.reconnect_seconds
                )
            await self._pause(self._options.reconnect_seconds)
        logger.info("Worker encerrado.")

    async def _pause(self, seconds: float) -> None:
        try:
            async with asyncio.timeout(seconds):
                await self._stopping.wait()
        except TimeoutError:
            pass

    async def _session(self) -> None:
        """Uma conexão com a fila, do início até uma parada ou a queda do banco."""
        options = self._options
        async with self._queue.open_async():
            jobs = asyncio.create_task(
                self._queue.run_worker_async(
                    concurrency=options.concurrency,
                    shutdown_graceful_timeout=options.grace_seconds,
                    fetch_job_polling_interval=options.poll_seconds,
                    update_heartbeat_interval=options.stalled_seconds / 3,
                    stalled_worker_timeout=options.stalled_seconds,
                    additional_context={"database": self._database},
                    install_signal_handlers=False,  # no Windows a biblioteca ignora os sinais; ver __main__
                )
            )
            recovery = asyncio.create_task(self._recover_forever())
            stopping = asyncio.create_task(self._stopping.wait())
            watching = asyncio.create_task(self._watch_progress())
            chores = [asyncio.create_task(self._repeat(chore)) for chore in self._chores]
            logger.info("Worker pronto: até %d tarefas ao mesmo tempo. PID %d", options.concurrency, os.getpid())
            try:
                await asyncio.wait({jobs, recovery, stopping, watching}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for task in (jobs, recovery, stopping, watching, *chores):
                    task.cancel()  # para `jobs`, cancelar é pedir o encerramento gracioso
                await asyncio.gather(*chores, return_exceptions=True)
                results = await asyncio.gather(jobs, recovery, stopping, watching, return_exceptions=True)
        for error in results:
            if isinstance(error, Exception):
                raise error

    async def _watch_progress(self) -> None:
        """Termina com `Stuck` só com prova: uma tarefa longa, a fila cheia e o banco fora do ar não são uma trava."""
        seconds, seen = self._options.stuck_seconds, 0
        await asyncio.sleep(seconds)
        while True:
            try:
                async with self._database.transaction() as session:
                    asked = {"seconds": seconds, "places": self._options.concurrency}
                    seen = seen + 1 if await session.scalar(_STUCK, asked) else 0
            except DatabaseError:
                seen = 0
            if seen >= STUCK_LOOKS:
                self._on_stuck()
                raise Stuck()
            await asyncio.sleep(seconds / 8)

    async def _repeat(self, chore: Chore) -> None:
        """Uma falha aqui não derruba o worker: as tarefas da fila continuam, e a próxima vez tenta de novo."""
        while True:
            try:
                async with asyncio.timeout(chore.limit_seconds):
                    await chore.do(self._database)
            except Exception as exc:
                reason = exc.diagnosis if isinstance(exc, DatabaseError) else type(exc).__name__
                logger.warning("Rotina adiada: %s erro=%s", chore.name, reason)
            await asyncio.sleep(chore.every_seconds)

    async def _recover_forever(self) -> None:
        while True:
            try:
                await recover_interrupted(self._database, self._queue, self._options.stalled_seconds)
            except ConnectorException as exc:
                # Outro worker terminou a tarefa entre a leitura e a devolução: não há o que recuperar.
                logger.warning("Recuperação adiada (%s).", type(exc).__name__)
            await asyncio.sleep(self._options.stalled_seconds / 2)
