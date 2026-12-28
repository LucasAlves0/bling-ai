"""O que a avaliação das vendas fez em um período: quantas, por quê, quanto demorou e quantas vezes perguntou ao Bling.

Só contagens e tempos. Nenhum pedido, produto, valor ou nome sai daqui.
"""

import math
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import func, select

from app.access.context import Identity, company_transaction
from app.access.permissions import Permission
from app.database.engine import Database
from app.database.models import OfferDecision
from app.integrations.destination import Refusal
from app.offers.engine import Reason

# Um percentil de poucas medidas é o acaso de uma delas. Abaixo destas quantidades, ele não é mostrado.
P95_FROM, P99_FROM = 20, 100
LIMIT = 20_000


@dataclass(frozen=True)
class Spread:
    """Em segundos."""

    count: int
    mean: float | None = None
    p50: float | None = None
    p95: float | None = None
    p99: float | None = None
    worst: float | None = None


def spread(values: Sequence[float]) -> Spread:
    found = sorted(values)
    if not found:
        return Spread(0)
    at = lambda share: found[math.ceil(share * len(found)) - 1]  # noqa: E731 (uma medida que aconteceu, sem média)
    return Spread(
        count=len(found),
        mean=sum(found) / len(found),
        p50=at(0.5),
        p95=at(0.95) if len(found) >= P95_FROM else None,
        p99=at(0.99) if len(found) >= P99_FROM else None,
        worst=found[-1],
    )


# O que fala do serviço, e não da venda nem das regras. O estoque desconhecido é recusado regra por regra: a decisão
# termina como "nenhuma regra", e só `refusals` diz por quê.
_NO_SOURCE, _OLD_STOCK, _NO_RULE = "sem_consulta_de_estoque", "estoque_antigo", "nenhuma_regra"
_FAULTS = {
    _NO_SOURCE: _NO_SOURCE,
    _OLD_STOCK: _OLD_STOCK,
    Reason.STOCK_UNKNOWN.value: Reason.STOCK_UNKNOWN.value,
    Reason.OLD_CONNECTION.value: Reason.OLD_CONNECTION.value,
    Refusal.OLD_CONNECTION.value: Reason.OLD_CONNECTION.value,
    Refusal.NO_CONNECTION.value: Refusal.NO_CONNECTION.value,
}


def faults_of(outcome: str | None, refusals: Mapping[str, int] | None) -> frozenset[str]:
    """Por que esta venda ficou sem uma decisão que preste. Vazio se o serviço fez a parte dele."""
    codes = {outcome, *(refusals or {})} if outcome == _NO_RULE else {outcome}
    return frozenset(_FAULTS[one] for one in codes if one in _FAULTS)


@dataclass(frozen=True)
class Report:
    total: int
    cut: bool  # havia mais: só as mais novas foram contadas
    waiting: int  # todas as que esperam, mesmo de antes do período
    outcomes: dict[str, int]
    refusals: dict[str, int]  # por regra: uma venda com três regras conta três vezes
    stock_calls: int
    steps: dict[str, Spread]
    waiting_since: datetime | None = None  # a mais velha das que esperam
    finished_at: datetime | None = None  # a última decisão, de qualquer período
    faults: Mapping[str, int] = field(default_factory=dict)  # vendas por motivo; uma venda pode ter mais de um
    faulty: int = 0  # vendas com ao menos um


# O que cada passo mede. O primeiro inclui a fila e a leitura do pedido no Bling.
STEPS = {
    "aviso_ate_leitura": ("received_at", "created_at"),
    "leitura_ate_decisao": ("created_at", "finished_at"),
    "aviso_ate_decisao": ("event_at", "finished_at"),
    "idade_do_estoque": ("stock_at", "finished_at"),
}


async def read_report(database: Database, identity: Identity, period: timedelta) -> Report:
    kept = OfferDecision
    columns = (
        kept.outcome,
        kept.refusals,
        kept.stock_calls,
        kept.event_at,
        kept.received_at,
        kept.created_at,
        kept.stock_at,
        kept.finished_at,
    )
    async with company_transaction(database, identity) as operation:
        operation.access.require(Permission.VIEW_AUDIT)
        since = await operation.session.scalar(select(func.clock_timestamp())) - period
        found = select(*columns).where(kept.company_id == identity.company_id, kept.created_at > since)
        rows = (await operation.session.execute(found.order_by(kept.created_at.desc()).limit(LIMIT))).all()
        # À parte: o período esconderia justamente a mais velha, e o corte das mais novas também.
        pending = select(func.count(), func.min(kept.created_at)).where(
            kept.company_id == identity.company_id, kept.outcome.is_(None)
        )
        waiting, waiting_since = (await operation.session.execute(pending)).one()
        ended = select(func.max(kept.finished_at)).where(kept.company_id == identity.company_id)
        finished_at = await operation.session.scalar(ended)
    outcomes, refusals = Counter(row.outcome for row in rows if row.outcome is not None), Counter()
    for row in rows:
        refusals.update(row.refusals or {})
    found = [codes for row in rows if (codes := faults_of(row.outcome, row.refusals))]
    return Report(
        faults=dict(Counter(code for codes in found for code in codes)),
        faulty=len(found),
        total=len(rows),
        cut=len(rows) == LIMIT,
        waiting=waiting,
        waiting_since=waiting_since,
        finished_at=finished_at,
        outcomes=dict(outcomes),
        refusals=dict(refusals),
        stock_calls=sum(row.stock_calls for row in rows),
        steps={
            step: spread(
                [
                    (getattr(row, last) - getattr(row, first)).total_seconds()
                    for row in rows
                    if getattr(row, first) is not None and getattr(row, last) is not None
                ]
            )
            for step, (first, last) in STEPS.items()
        },
    )
