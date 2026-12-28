"""A saúde de cada parte que trabalha sozinha, em uma frase e poucos números. Desenho em docs/PANEL.md.

Abrir a tela não consulta o Bling nem um modelo: tudo já estava guardado. "Sem movimento" é diferente de "parado", e
os dois são diferentes de "desligado".
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from sqlalchemy import func, select, text

from app.access.context import Identity, company_transaction
from app.access.permissions import Permission
from app.assistant import settings as assistant_settings
from app.database.engine import Database
from app.integrations.contracts import AccessState, Health
from app.offers.metrics import P95_FROM, Report, read_report
from app.offers.settings import Mode, read_mode
from app.pos.operations import FeedState, FeedView, read_feed

WORKER_SILENCE = timedelta(seconds=60)  # ele dá sinal a cada 10 s
LATE = timedelta(minutes=2)
ENOUGH, SHARE = 3, 0.1  # uma falha isolada em um dia cheio não é um problema


class State(StrEnum):
    WORKING = "funcionando"
    DEGRADED = "degradado"
    DOWN = "indisponivel"
    QUIET = "sem_movimento"
    OFF = "desligado"


@dataclass(frozen=True)
class Part:
    id: str
    name: str
    state: State
    reason: str
    total: int | None = None  # no período
    failed: int | None = None
    failures: Mapping[str, int] | None = None
    waiting: int | None = None
    waiting_since: datetime | None = None
    last_at: datetime | None = None
    p50: float | None = None  # em segundos
    p95: float | None = None
    measured: int | None = None


@dataclass(frozen=True)
class Diagnosis:
    at: datetime
    parts: tuple[Part, ...]


def _often(failed: int, total: int) -> bool:
    return failed >= ENOUGH and failed >= total * SHARE


def _tail(found: Mapping) -> float | None:
    """Um percentil de poucas medidas é o acaso de uma delas."""
    return float(found["p95"]) if found["measured"] >= P95_FROM else None


def _seconds(value) -> float | None:
    return None if value is None else float(value)


def judge_worker(now: datetime, seen: datetime | None, queue: Mapping) -> Part:
    """O sinal de vida prova que o processo existe. Que ele trabalha, só a fila andando prova."""
    if seen is None:
        state, reason = State.DOWN, "Nenhum worker em execução. Vendas, sugestões, arquivos e e-mails esperam."
    elif now - seen > WORKER_SILENCE:
        state, reason = State.DOWN, "O worker parou de dar sinal."
    elif queue["late"] and not queue["moving"]:
        state, reason = State.DOWN, "O worker dá sinal, mas nenhuma tarefa começa nem termina."
    elif queue["late"]:
        state, reason = State.DEGRADED, "Em execução, com tarefas esperando há mais de dois minutos."
    else:
        state, reason = State.WORKING, "Em execução."
    return Part("worker", "Tarefas em segundo plano", state, reason, last_at=seen)


# Um acesso vencido é renovado sozinho na próxima consulta.
_OPEN = frozenset({AccessState.VALID, AccessState.EXPIRED, AccessState.RENEWING})


def judge_bling(access: AccessState, health: Health) -> Part:
    failing = health.failure is not None and (health.answered_at is None or health.failed_at > health.answered_at)
    if access not in _OPEN:
        state, reason = State.DOWN, "Sem um acesso ao Bling em vigor. Conecte em Administração, Integrações."
    elif health.broken:
        state, reason = State.DEGRADED, "O Bling mudou uma ferramenta. Parte das consultas está parada."
    elif failing:
        state, reason = State.DEGRADED, "A última consulta falhou, e nenhuma deu certo depois."
    elif health.answered_at is None:
        state, reason = State.QUIET, "Conectado, e ainda sem nenhuma consulta."
    elif health.limited_at is not None and health.limited_at >= health.answered_at:
        state, reason = State.DEGRADED, "O Bling pediu uma pausa: consultas demais em pouco tempo."
    else:
        state, reason = State.WORKING, "A última consulta deu certo."
    return Part("bling", "Consultas ao Bling", state, reason, last_at=health.answered_at)


def _late(now: datetime, since: datetime | None) -> bool:
    return since is not None and now - since > LATE


def judge_events(now: datetime, feed: FeedView, found: Mapping, worker: State) -> Part:
    total, failed = found["total"], found["failed"]
    since = found["waiting_since"] and datetime.fromisoformat(found["waiting_since"])
    if feed.avisos is FeedState.OFF:
        state, reason = State.OFF, "Os avisos do Bling não estão ligados."
    elif feed.avisos is FeedState.CONFIRM:
        state, reason = State.DOWN, "A conexão mudou. O proprietário precisa cadastrar os avisos de novo."
    elif _late(now, since) and worker is State.DOWN:
        state, reason = State.DOWN, "Há avisos esperando, e nenhum worker trabalhando."
    elif _late(now, since):
        state, reason = State.DEGRADED, "Há avisos esperando há mais de dois minutos."
    elif found["insisting"] >= ENOUGH:
        state, reason = State.DEGRADED, "Vários avisos estão sendo tentados de novo."
    elif _often(failed, total):
        state, reason = State.DEGRADED, "Muitas vendas ficaram sem confirmação do Bling."
    elif not total:
        state, reason = State.QUIET, "Nenhum aviso no período. Pode ser só falta de vendas."
    else:
        state, reason = State.WORKING, "Os avisos estão sendo tratados."
    return Part(
        "vendas", "Avisos das vendas", state, reason,
        total=total, failed=failed, failures=found["failures"], waiting=found["waiting"], waiting_since=since,
        last_at=feed.ultimo_aviso_em, p50=_seconds(found["p50"]), p95=_tail(found), measured=found["measured"],
    )  # fmt: skip


def judge_offers(now: datetime, mode: Mode, report: Report, worker: State) -> Part:
    steps = report.steps["aviso_ate_decisao"]
    late = _late(now, report.waiting_since)
    if mode is Mode.OFF:
        state, reason = State.OFF, "A avaliação das vendas está desligada."
    elif report.waiting and worker is State.DOWN:
        state, reason = State.DOWN, "Há vendas para avaliar, e nenhum worker trabalhando."
    elif late and (report.finished_at is None or report.finished_at < report.waiting_since):
        state, reason = State.DOWN, "Há vendas esperando há mais de dois minutos, e nenhuma foi avaliada desde então."
    elif late:
        state, reason = State.DEGRADED, "Há vendas esperando avaliação há mais de dois minutos."
    elif _often(report.faulty, report.total):
        state, reason = State.DEGRADED, "Muitas vendas ficaram sem uma consulta de estoque ou uma conexão que sirva."
    elif not report.total:
        state, reason = State.QUIET, "Nenhuma venda para avaliar no período."
    else:
        state, reason = State.WORKING, "As vendas estão sendo avaliadas."
    return Part(
        "sugestoes", "Avaliação das vendas", state, reason, total=report.total, failed=report.faulty,
        failures=report.faults,
        waiting=report.waiting, waiting_since=report.waiting_since, p50=steps.p50, p95=steps.p95, measured=steps.count,
    )  # fmt: skip


def judge_calls(on: bool, installed: bool, resting: frozenset[str], found: Mapping) -> Part:
    total, failed = found["total"], found["failed"]
    simulated = " Respostas simuladas, sem uma IA de verdade." if found["simulated"] else ""
    if not installed:
        state, reason = State.OFF, "Nenhum provedor de IA está ligado neste servidor."
    elif not on:
        state, reason = State.OFF, "O proprietário não ligou o assistente."
    elif resting:
        state, reason = State.DEGRADED, "Um provedor falhou várias vezes seguidas e está descansando um minuto."
    elif _often(failed, total):
        state, reason = State.DEGRADED, "Muitas chamadas falharam ou terminaram sem contagem."
    elif not total:
        state, reason = State.QUIET, "Ninguém perguntou no período."
    else:
        state, reason = State.WORKING, "As respostas estão chegando."
    return Part(
        "assistente", "Assistente", state, reason + simulated, total=total, failed=failed, failures=found["failures"],
        p50=_seconds(found["p50"]), p95=_tail(found), measured=found["measured"],
    )  # fmt: skip


def judge_files(now: datetime, enabled: bool, found: Mapping, worker: State) -> Part:
    since = found["waiting_since"] and datetime.fromisoformat(found["waiting_since"])
    failed = found["failed"]
    if not enabled:
        state, reason = State.OFF, "O envio de arquivos não está ligado neste servidor."
    elif _late(now, since):
        state = State.DOWN if worker is State.DOWN else State.DEGRADED
        reason = "Há arquivos esperando análise há mais de dois minutos."
    elif _often(failed, found["total"]):
        state, reason = State.DEGRADED, "Muitos arquivos foram recusados porque a análise falhou."
    elif not found["total"]:
        state, reason = State.QUIET, "Nenhum arquivo no período."
    else:
        state, reason = State.WORKING, "Os arquivos estão sendo analisados."
    return Part(
        "arquivos",
        "Arquivos das conversas",
        state,
        reason,
        total=found["total"],
        failed=failed,
        failures={"falha": failed} if failed else {},
        waiting=found["waiting"],
        waiting_since=since,
    )


async def diagnose(
    database: Database,
    identity: Identity,
    period: timedelta,
    *,
    bling: Part,
    events_enabled: bool,
    assistant_installed: bool,
    resting: frozenset[str],
    files_enabled: bool,
) -> Diagnosis:
    """`bling` já vem pronto: a conexão tem o próprio caminho até o banco, que confere de quem ela é."""
    async with company_transaction(database, identity) as operation:
        operation.access.require(Permission.VIEW_AUDIT)
        session = operation.session
        now = await session.scalar(select(func.clock_timestamp()))
        hours = round(period.total_seconds() / 3600)
        found = (await session.execute(text("SELECT * FROM service_health(:hours)"), {"hours": hours})).one()
        feed = await read_feed(session, identity, enabled=events_enabled)
    mode, report = await read_mode(database, identity), await read_report(database, identity, period)
    on = (await assistant_settings.read(database, identity)).enabled
    worker = judge_worker(now, found.worker_seen_at, found.queue)
    return Diagnosis(
        now,
        (
            worker,
            bling,
            judge_events(now, feed, found.events, worker.state),
            judge_offers(now, mode.mode, report, worker.state),
            judge_calls(on, assistant_installed, resting, found.calls),
            judge_files(now, files_enabled, found.files, worker.state),
        ),
    )
