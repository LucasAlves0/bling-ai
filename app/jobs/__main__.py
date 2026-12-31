"""Linha de comando da fila: python -m app.jobs --help"""

import argparse
import asyncio
import logging
import signal
import sys
import threading
import uuid
from collections.abc import Callable

from procrastinate import App
from sqlalchemy import text

from app.assistant.retention import retention_chores, usage_chore
from app.attachments.cleaning import cleaning_chore
from app.config import (
    AccessConfigurationError,
    ApiDatabase,
    BlingConfigurationError,
    ChatConfigurationError,
    DatabaseConfigurationError,
    DatabaseSettings,
    KnowledgeConfigurationError,
    MailConfigurationError,
    PosConfigurationError,
    WorkerDatabase,
    load_access_settings,
    load_bling_settings,
    load_chat_settings,
    load_knowledge_settings,
    load_mail_settings,
    load_pos_settings,
    require_database_settings,
)
from app.database.engine import Database
from app.database.errors import DatabaseError, DatabaseFailure
from app.insights.alerts import alert_chore
from app.jobs.alive import SILENCE_SECONDS
from app.jobs.demo import EVENT, FILE, register_demo_tasks
from app.jobs.mail import register_mail_tasks
from app.jobs.queue import create_queue, enqueue
from app.jobs.supervisor import (
    MARGIN_SECONDS,
    PULSE_SECONDS,
    STUCK,
    GaveUp,
    leave_after,
    pulse_line,
    supervise,
    when_released,
    worker_process,
)
from app.jobs.worker import Stuck, Worker, WorkerOptions
from app.knowledge.intake import knowledge_chores
from app.knowledge.library_work import meaning_chore
from app.learning.learner import Learner, learning_chores
from app.log_safety import install_sdk_log_redaction
from app.mail import SmtpMailer
from app.offers.push import OfferPusher, push_transport
from app.pos.worker import offer_evaluator, pos_chores, pos_projection, register_pos_tasks, service_connections
from app.runtime import run
from app.websearch.settings import forgetting_chore

_SIGNALS = [signal.SIGINT, signal.SIGTERM, *([signal.SIGBREAK] if sys.platform == "win32" else [])]
_WAITING_CONSTRAINT = "procrastinate_jobs_queueing_lock_idx_v1"
_COUNTS = "SELECT status::text, count(*) FROM fila.procrastinate_jobs GROUP BY status ORDER BY status"
# Os argumentos ficam de fora: a tela de diagnóstico não precisa deles.
_JOBS = """
SELECT id, task_name, status::text, attempts, scheduled_at,
       (SELECT max(at) FROM fila.procrastinate_events WHERE job_id = job.id) AS changed_at
FROM fila.procrastinate_jobs AS job
WHERE CAST(:only AS bigint) IS NULL OR id = :only
ORDER BY id DESC LIMIT 10
"""


_CHECK = """
SELECT EXISTS (SELECT FROM fila.procrastinate_workers
               WHERE last_heartbeat > now() - make_interval(secs => :silence)) AS alive,
       (SELECT count(*) FROM fila.procrastinate_jobs j WHERE j.status = 'todo'
            AND coalesce(j.scheduled_at, (SELECT min(at) FROM fila.procrastinate_events e WHERE e.job_id = j.id))
                < now() - interval '5 minutes') AS late,
       (SELECT count(*) FROM fila.procrastinate_jobs f WHERE f.status = 'failed' AND EXISTS (
            SELECT FROM fila.procrastinate_events e WHERE e.job_id = f.id AND e.type = 'failed'
                AND e.at > now() - interval '24 hours')) AS failed
"""


def _queue(settings: DatabaseSettings, *registrars: Callable[[App], None], connections: int = 4) -> App:
    demo = [] if settings.environment == "production" else [register_demo_tasks]
    return create_queue(settings, *demo, *registrars, max_connections=connections)


async def work(
    settings: DatabaseSettings, database: Database, options: WorkerOptions, supervised: bool = False
) -> None:
    # Antes de pegar qualquer tarefa: sem um envio válido, o worker não inicia, em vez de perder convites.
    access, bling, pos = load_access_settings(), load_bling_settings(), load_pos_settings()
    bling.check(access)
    pos.check(access)
    chat, knowledge = load_chat_settings(), load_knowledge_settings()
    knowledge.check(access)
    mail = register_mail_tasks(database, SmtpMailer(load_mail_settings()), access.public_url)
    connections = service_connections(database, access, bling)
    # Nenhuma fonte de produtos foi comprovada no Bling real: sem ela, a avaliação registra que não consultou.
    pusher = OfferPusher(database, access, bling.keys(), push_transport(pos), live=pos.offers)
    offers = offer_evaluator(database, access, connections, live=pos.offers, learned=pos.learned, pusher=pusher)
    projection = pos_projection(database, connections, offers)
    queue = _queue(settings, mail, register_pos_tasks(projection), connections=options.concurrency + 3)
    chores = (
        *pos_chores(projection, offers, pusher),
        *retention_chores(chat.retention_days),
        usage_chore(),
        forgetting_chore(),
        cleaning_chore(chat.file_retention_days),
        alert_chore(),
        # Nenhuma fonte de vendas passadas foi comprovada: sem ela, a API nem aceita o pedido.
        *learning_chores(Learner(database, connections, None), on=pos.learned),
        *knowledge_chores(knowledge),
        # Os PDFs da biblioteca esperam o mesmo que os anexos: um verificador de ameaças de verdade.
        *([meaning_chore(embedder)] if (embedder := knowledge.embedder()) else []),
    )
    leaving = threading.Thread(target=leave_after, args=(options.grace_seconds + MARGIN_SECONDS,), daemon=True)
    worker = Worker(database, queue, options, chores, on_stuck=leaving.start)
    stopped = False

    def stop(*_: object) -> None:
        nonlocal stopped
        stopped = True

    async def watch() -> None:
        # No Windows um sinal não acorda o loop de eventos; conferir a cada instante funciona em todos.
        while not stopped:  # noqa: ASYNC110 (um asyncio.Event teria o mesmo problema)
            await asyncio.sleep(0.3)
        logging.getLogger("app.jobs").info("Encerrando: esperando as tarefas em andamento.")
        worker.stop()

    for number in _SIGNALS:
        signal.signal(number, stop)

    async def pulse(beat: Callable[[], None]) -> None:
        while True:
            beat()
            await asyncio.sleep(PULSE_SECONDS)

    helpers = [watch()]
    if supervised:  # o supervisor também tem um prazo, um pouco menor: este só vale se ele não existir mais
        when_released(stop, options.grace_seconds + 2 * MARGIN_SECONDS)
        helpers.append(pulse(pulse_line()))
    running = [asyncio.create_task(helper) for helper in helpers]
    try:
        await worker.run()
    except Stuck:
        logging.getLogger("app.jobs").error("Há tarefas na hora e lugar para elas, e nenhuma começa. Encerrando.")
        raise SystemExit(STUCK) from None
    finally:
        for helper in running:
            helper.cancel()
        await connections.close()  # uma renovação em andamento já gastou o código anterior


async def status(database: Database, job_id: int | None) -> None:
    async with database.transaction() as session:
        counts = (await session.execute(text(_COUNTS))).all()
        jobs = (await session.execute(text(_JOBS), {"only": job_id})).all()
    print("Totais:", ", ".join(f"{name}={count}" for name, count in counts) or "fila vazia")
    for job in jobs:
        # `attempts` conta as execuções que já terminaram em nova tentativa.
        line = f"  id={job.id} {job.task_name} {job.status} execuções={job.attempts}"
        line += f" mudou={job.changed_at:%Y-%m-%d %H:%M:%S}Z"
        if job.status == "todo" and job.scheduled_at:
            line += f" próxima={job.scheduled_at:%H:%M:%S}Z"
        print(line)


async def check(database: Database) -> None:
    """Para um agendador do computador: o código de saída diz se alguém precisa olhar."""
    async with database.transaction() as session:
        found = (await session.execute(text(_CHECK), {"silence": SILENCE_SECONDS})).one()
    problems = [
        said
        for wrong, said in (
            (not found.alive, "nenhum worker em execução"),
            (found.late, f"{found.late} tarefas esperando há mais de cinco minutos"),
            (found.failed, f"{found.failed} tarefas falharam de vez nas últimas 24 horas"),
        )
        if wrong
    ]
    if problems:
        raise SystemExit("Atenção: " + "; ".join(problems) + ".")
    print("Tudo certo: worker em execução, sem atraso e sem falhas nas últimas 24 horas.")


def keep_running(options: argparse.Namespace) -> None:
    stopped = False

    def stop(*_: object) -> None:
        nonlocal stopped
        stopped = True

    for number in _SIGNALS:
        signal.signal(number, stop)
    limits = [f"--concurrency={options.concurrency}", f"--grace={options.grace}", f"--stalled={options.stalled}"]
    try:
        supervise(worker_process(limits), lambda: stopped, options.grace + MARGIN_SECONDS)
    except GaveUp:
        raise SystemExit("O worker cai ou trava seguidas vezes. O motivo está nas mensagens acima.") from None


async def demo(settings: DatabaseSettings, database: Database, options: argparse.Namespace) -> None:
    if settings.environment == "production":
        raise SystemExit("As tarefas de demonstração não existem em produção.")
    if options.kind == "evento":
        task, arguments = EVENT, {"falhas": options.falhas, "invalido": options.invalido}
    else:
        task, arguments = FILE, {"paginas": options.paginas, "segundos_por_pagina": options.segundos}
    key = options.chave or str(uuid.uuid4())
    async with database.transaction() as session:
        job_id = await enqueue(session, _queue(settings), task, key, **arguments)
    print(f"Tarefa {job_id} enfileirada com a chave {key}." if job_id else "Já existe uma tarefa igual esperando.")


async def retry(database: Database, job_id: int) -> None:
    # Só o que falhou de vez. O contador recomeça, e a chave continua impedindo efeito repetido.
    statement = (
        "UPDATE fila.procrastinate_jobs SET status = 'todo', attempts = 0, abort_requested = false, "
        "scheduled_at = now() WHERE id = :id AND status = 'failed' RETURNING id"
    )
    try:
        async with database.transaction() as session:
            found = await session.scalar(text(statement), {"id": job_id})
    except DatabaseFailure as exc:
        if exc.constraint != _WAITING_CONSTRAINT:
            raise
        print("Já existe uma tarefa igual esperando; ela fará o mesmo trabalho.")
        return
    print(f"Tarefa {job_id} de volta à fila." if found else "Só uma tarefa com falha pode ser repetida.")


def parse(arguments: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m app.jobs", description="Fila de tarefas em segundo plano.")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, about in (
        ("worker", "executa as tarefas até Ctrl+C"),
        ("supervise", "o mesmo, e recomeça o worker se ele cair"),
    ):
        worker = commands.add_parser(name, help=about)
        worker.add_argument("--concurrency", type=int, default=WorkerOptions.concurrency, choices=range(1, 11))
        worker.add_argument("--grace", type=float, default=WorkerOptions.grace_seconds, metavar="SEGUNDOS")
        worker.add_argument("--stalled", type=float, default=WorkerOptions.stalled_seconds, metavar="SEGUNDOS")
        if name == "worker":
            worker.add_argument("--supervised", action="store_true", help=argparse.SUPPRESS)  # só o supervisor usa
    commands.add_parser("check", help="termina com erro se o worker parou, a fila atrasou ou algo falhou de vez")
    show = commands.add_parser("status", help="totais e últimas tarefas, sem os argumentos")
    show.add_argument("id", type=int, nargs="?")
    again = commands.add_parser("retry", help="repete uma tarefa que falhou de vez")
    again.add_argument("id", type=int)
    example = commands.add_parser("demo", help="enfileira uma tarefa fictícia")
    example.add_argument("kind", choices=["evento", "arquivo"])
    example.add_argument("--chave", help="identifica o trabalho; repetir a chave não repete o efeito")
    example.add_argument("--falhas", type=int, default=0, help="evento: quantas vezes falha antes de dar certo")
    example.add_argument("--invalido", action="store_true", help="evento: falha permanente")
    example.add_argument("--paginas", type=int, default=3, help="arquivo: quantidade de páginas")
    example.add_argument("--segundos", type=float, default=0.1, help="arquivo: tempo por página")
    return parser.parse_args(arguments)


async def execute(settings: DatabaseSettings, options: argparse.Namespace) -> None:
    database = Database(settings)
    try:
        if options.command == "worker":
            limits = WorkerOptions(options.concurrency, options.grace, options.stalled)
            await work(settings, database, limits, options.supervised)
        elif options.command == "check":
            await check(database)
        elif options.command == "status":
            await status(database, options.id)
        elif options.command == "retry":
            await retry(database, options.id)
        else:
            await demo(settings, database, options)
    finally:
        await database.close()


def main(arguments: list[str] | None = None) -> None:
    options = parse(arguments)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    install_sdk_log_redaction()
    if options.command == "supervise":
        return keep_running(options)
    try:
        # Quem enfileira tem o acesso da API; quem executa ou acompanha, o do worker.
        settings = require_database_settings(ApiDatabase if options.command == "demo" else WorkerDatabase)
        run(execute(settings, options))
    except DatabaseConfigurationError as exc:
        raise SystemExit(f"Banco de dados: {exc}") from None
    except (
        AccessConfigurationError,
        BlingConfigurationError,
        ChatConfigurationError,
        KnowledgeConfigurationError,
        MailConfigurationError,
        PosConfigurationError,
    ) as exc:
        raise SystemExit(f"Configuração: {exc}") from None
    except DatabaseError as exc:
        hint = ""
        if isinstance(exc, DatabaseFailure) and exc.needs_setup:
            hint = " Execute: python -m alembic upgrade head"
        raise SystemExit(f"{exc}{hint} [{exc.diagnosis}]") from None


if __name__ == "__main__":
    main()
