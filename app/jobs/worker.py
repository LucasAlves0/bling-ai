"""Processo que executa as tarefas, separado da API: cada um reinicia sem derrubar o outro."""

import asyncio
import logging
from dataclasses import dataclass

from procrastinate import App
from procrastinate.exceptions import ConnectorException, ProcrastinateException
from procrastinate.jobs import Status
from sqlalchemy import text

from app.database.engine import Database, DatabaseUnavailable
from app.jobs.queue import Backoff

logger = logging.getLogger("app.jobs")

_RECOVERY_LOCK = 7_303_002


@dataclass(frozen=True)
class WorkerOptions:
    concurrency: int = 2  # tarefas ao mesmo tempo, neste processo
    grace_seconds: float = 20  # espera pelas tarefas em andamento ao encerrar
    stalled_seconds: float = 30  # sem sinal de vida por esse tempo, o worker é dado como morto
    reconnect_seconds: float = 2
    poll_seconds: float = 5  # tarefas novas avisam na hora; isto vale para as que esperam nova tentativa


async def recover_interrupted(database: Database, queue: App, stalled_seconds: float) -> int:
    """Devolve à fila as tarefas de workers que morreram sem avisar.

    A tarefa interrompida gasta uma tentativa: se for ela que derruba o worker, não volta para sempre.
    """
    recovered = 0
    async with database.transaction() as session:
        # Só um worker recupera por vez; dois fariam a mesma tarefa voltar duas vezes.
        if not await session.scalar(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": _RECOVERY_LOCK}):
            return 0
        for job in await queue.job_manager.get_stalled_jobs(seconds_since_heartbeat=stalled_seconds):
            task = queue.tasks.get(job.task_name)
            strategy = task.retry_strategy if task else None
            exhausted = not isinstance(strategy, Backoff) or strategy.exhausted(job)
            if exhausted:
                await queue.job_manager.finish_job(job, Status.FAILED, delete_job=False)
            else:
                await queue.job_manager.retry_job(job)
            recovered += 1
            outcome = "falhou, sem novas tentativas" if exhausted else "voltou à fila"
            logger.warning("Tarefa abandonada %s: %s id=%s", outcome, job.task_name, job.id)
    return recovered


class Worker:
    def __init__(self, database: Database, queue: App, options: WorkerOptions | None = None) -> None:
        self._database, self._queue = database, queue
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
                except (ProcrastinateException, DatabaseUnavailable) as exc:
                    logger.warning("Conexão com a fila perdida (%s).", type(exc).__name__)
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
            logger.info("Worker pronto: até %d tarefas ao mesmo tempo.", options.concurrency)
            try:
                await asyncio.wait({jobs, recovery, stopping}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for task in (jobs, recovery, stopping):
                    task.cancel()  # para `jobs`, cancelar é pedir o encerramento gracioso
                results = await asyncio.gather(jobs, recovery, stopping, return_exceptions=True)
        for error in results:
            if isinstance(error, Exception):
                raise error

    async def _recover_forever(self) -> None:
        while True:
            try:
                await recover_interrupted(self._database, self._queue, self._options.stalled_seconds)
            except ConnectorException as exc:
                # Outro worker terminou a tarefa entre a leitura e a devolução: não há o que recuperar.
                logger.warning("Recuperação adiada (%s).", type(exc).__name__)
            await asyncio.sleep(self._options.stalled_seconds / 2)
