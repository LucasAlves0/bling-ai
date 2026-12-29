"""O trabalho do worker: ler as vendas passadas uma vez, contar os pares e guardar só as contagens.

Uma análise por vez no servidor inteiro, fora do caminho das vendas: a avaliação das sugestões não espera por ela, e as
consultas ao Bling seguem o mesmo ritmo das outras da empresa. O banco confere de novo tudo o que pode ter mudado
durante a leitura (`finish_learning_run`), e um resultado que perdeu a validade não é gravado.
"""

import asyncio
import json
import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from sqlalchemy import Row, text

from app.access.context import SERVICE, Identity, service_transaction
from app.bling_failures import describe_failure
from app.bling_mcp import BlingConnections, BlingReading
from app.business_rules.policy import resolve
from app.business_rules.versions import RulesUnreadable, current_rules
from app.database.engine import Database
from app.database.errors import DatabaseError
from app.jobs.worker import Chore
from app.learning.baskets import Baskets, Refusal, Refused, build
from app.learning.history import HistorySource, PastOrder
from app.learning.pairs import Criteria, Pair, discover, split
from app.mcp_auth import AuthorizationRequired, ConnectionChanged
from app.sales_orders import list_sales_statuses

logger = logging.getLogger("app.jobs")

EVERY_SECONDS = 30
LIMIT_SECONDS = 900
STALE_SECONDS = LIMIT_SECONDS + 300  # um worker que ainda trabalha nunca perde a análise para outro


@dataclass(frozen=True)
class Job:
    id: uuid.UUID
    attempt: int
    company: uuid.UUID
    generation: int
    unit: uuid.UUID | None
    stores: tuple[str, ...] | None  # as da unidade pedida; None é a empresa toda
    start: date
    end: date
    criteria: Criteria

    @classmethod
    def of(cls, row: Row) -> "Job":
        stores = None if row.stores is None else tuple(row.stores)
        criteria = Criteria.read(row.criteria)
        return cls(
            row.run, row.attempt, row.company, row.generation, row.unit, stores, row.starts_on, row.ends_on, criteria
        )


@dataclass(frozen=True)
class Result:
    rules: uuid.UUID | None
    baskets: Baskets
    cut: date  # o último dia da descoberta
    pairs: list[Pair]
    passed: int  # quantos passaram dos mínimos: a lista traz só os primeiros


class Learner:
    def __init__(self, database: Database, connections: BlingConnections, source: HistorySource | None) -> None:
        self._database, self._connections, self._source = database, connections, source

    async def work(self, _: Database | None = None) -> str | None:
        """A análise mais antiga que espera. None se não havia nenhuma, ou se outro worker já faz uma."""
        async with self._database.transaction() as session:
            row = (await session.execute(text("SELECT * FROM claim_learning_run(:s)"), {"s": STALE_SECONDS})).one()
        if row.run is None:
            return None
        job = Job.of(row)
        try:
            result, reason = await self._learn(job), None
        except DatabaseError:
            raise  # o banco caiu: a análise volta sozinha depois do prazo
        except Refused as exc:
            result, reason = None, exc.reason
        except (ConnectionChanged, AuthorizationRequired):
            result, reason = None, Refusal.CONNECTION
        except RulesUnreadable:
            result, reason = None, Refusal.RULES
        except Exception as exc:
            logger.warning("Análise das vendas passadas interrompida: %s", describe_failure(exc).code)
            result, reason = None, Refusal.UNREADABLE
        return await self._finish(job, result, reason)

    async def _learn(self, job: Job) -> Result:
        source = self._source
        if source is None:
            raise Refused(Refusal.NO_SOURCE)
        if job.stores == () or (job.stores is not None and not source.separates_stores):
            raise Refused(Refusal.UNIT)
        who = Identity(SERVICE, job.company)
        reading = self._connections.of(who).reading(generation=job.generation)
        rules = await current_rules(self._database, who, service_transaction)
        async with reading.kept_open():
            if not (await source.coverage(reading)).holds(job.start, job.end):
                raise Refused(Refusal.INCOMPLETE)
            statuses = (await list_sales_statuses(reading)).statuses
            orders = await self._read(source, reading, job)
        resolved = resolve(rules.policy, statuses)
        if resolved.blocking or not resolved.included:
            raise Refused(Refusal.RULES)
        known = frozenset(one["id"] for one in statuses)
        # Fora do loop de eventos: contar não atrasa uma sugestão de quem está no caixa.
        return await asyncio.to_thread(count, job, orders, rules.id, resolved.included, known)

    async def _read(self, source: HistorySource, reading: BlingReading, job: Job) -> list[PastOrder]:
        orders: list[PastOrder] = []
        page, more = 1, True
        while more:
            found = await source.orders(reading, job.start, job.end, page)
            if not found.orders and found.more:  # uma fonte que promete mais e não entrega nunca terminaria
                raise Refused(Refusal.INCOMPLETE)
            orders += found.orders
            if len(orders) > job.criteria.max_orders:
                raise Refused(Refusal.TOO_BIG)
            page, more = page + 1, found.more
        return orders

    async def _finish(self, job: Job, result: Result | None, reason: Refusal | None) -> str:
        values: dict[str, Any] = {
            "run": job.id,
            "attempt": job.attempt,
            "reason": reason,
            "rules": result and result.rules,
            "stores": None if job.stores is None else list(job.stores),
            "facts": json.dumps(_facts(result)) if result else None,
            "pairs": json.dumps(_rows(result.pairs, result.baskets)) if result else None,
        }
        asked = text(
            "SELECT finish_learning_run(:run, :attempt, :reason, :rules, CAST(:stores AS text[]), "
            "CAST(:facts AS jsonb), CAST(:pairs AS jsonb))"
        )
        async with self._database.transaction() as session:
            outcome = await session.scalar(asked, values)
        logger.info("Análise das vendas passadas: %s.", outcome)
        return outcome


def count(
    job: Job, orders: Sequence[PastOrder], rules: uuid.UUID | None, included: frozenset[int], known: frozenset[int]
) -> Result:
    criteria = job.criteria
    baskets = build(
        orders,
        start=job.start,
        end=job.end,
        included=included,
        known=known,
        stores=job.stores,
        max_items=criteria.max_items,
        max_doubt=criteria.max_doubt,
    )
    pairs, passed = discover(baskets.kept, job.start, job.end, criteria)
    return Result(rules, baskets, split(job.start, job.end, criteria), pairs, passed)


def _facts(result: Result) -> dict[str, Any]:
    early = sum(one.day <= result.cut for one in result.baskets.kept)
    return {
        "pedidos": result.baskets.read,
        "cestas": early,
        "cestas_depois": len(result.baskets.kept) - early,
        "descoberta_ate": result.cut.isoformat(),
        "fora": result.baskets.left_out,
        "pares": result.passed,
    }


def _rows(pairs: Sequence[Pair], baskets: Baskets) -> list[dict[str, Any]]:
    rows = []
    for place, pair in enumerate(pairs, 1):
        row = {
            "place": place,
            "with_trigger": pair.found.trigger,
            "with_offer": pair.found.offer,
            "together": pair.found.together,
            "later_trigger": pair.later.trigger,
            "later_offer": pair.later.offer,
            "later_together": pair.later.together,
            "weeks": pair.weeks,
        }
        for side, product in (("trigger", pair.trigger), ("offer", pair.offer)):
            named = baskets.names[product]
            code = named.code and named.code[:64]
            row |= {f"{side}_product": product, f"{side}_code": code, f"{side}_name": named.description[:200]}
        rows.append(row)
    return rows


async def _forget(database: Database) -> None:
    async with database.transaction() as session:
        await session.execute(text("SELECT forget_learning_runs()"))


def learning_chores(learner: Learner, *, on: bool) -> tuple[Chore, ...]:
    """A limpeza vale mesmo com o recurso desligado."""
    forgetting = Chore("limpar análises antigas", 3600, _forget)
    if not on:
        return (forgetting,)
    return Chore("analisar vendas passadas", EVERY_SECONDS, learner.work, LIMIT_SECONDS), forgetting
