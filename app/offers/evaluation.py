"""Uma venda mudou por um aviso do Bling: decidir se ela merece uma sugestão, qual e para quem.

O banco cria a decisão junto com a leitura da venda (0033) e confere tudo de novo ao gravar. Aqui ficam as regras de
engine.py e a única consulta que elas pedem: o estoque de Y, e só quando alguma regra já serviu para o resto.

Nada daqui pode atrapalhar o acompanhamento das vendas: uma falha fica no log e na decisão, e nunca sobe.
"""

import json
import logging
import uuid
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Any, Protocol

from sqlalchemy import Row, text

from app.access.context import SERVICE, Identity, service_transaction
from app.access.sessions import limits
from app.bling_failures import describe_failure
from app.bling_mcp import BlingConnections
from app.config import AccessSettings
from app.database.engine import Database
from app.integrations.codes import Connector
from app.integrations.destination import Destination, resolve_destination
from app.offers.engine import (
    Check,
    Line,
    Reason,
    Rule,
    SaleFacts,
    Verdict,
    about_rule,
    about_sale,
    about_stock,
    in_order,
)
from app.offers.push import OfferPusher
from app.offers.rules import published_rules
from app.pos.projection import Place, Stage
from app.products.service import available_in
from app.products.source import ProductSource
from app.sales_orders import NOBODY

logger = logging.getLogger("app.jobs")

# Quem ainda está no balcão precisa da sugestão agora. Depois disto, ela só confundiria.
LATE_SECONDS = 300
LASTS_SECONDS = 600
STOCK_LASTS = timedelta(minutes=5)
CATCH_UP = 20


class Outcome(StrEnum):
    """Como a decisão terminou. Além destes, os motivos de engine.Reason, os de Refusal e os que o banco escreve."""

    OFFERED = "sugerida"
    SILENT = "em_silencio"
    ALREADY = "ja_sugerida"
    NO_RULE = "nenhuma_regra"
    NO_SOURCE = "sem_consulta_de_estoque"


@dataclass(frozen=True)
class StockAnswer:
    amounts: dict[str, Decimal | None]
    read_at: datetime  # quando o Bling o informou


class StockReader(Protocol):
    async def available(self, place: Place, products: Sequence[str], deposits: Sequence[str]) -> StockAnswer: ...


class BlingStock:
    """Pela mesma conexão, com o mesmo ritmo e as mesmas pausas das outras consultas da empresa."""

    def __init__(self, connections: BlingConnections, source: ProductSource) -> None:
        self._connections, self._source = connections, source

    async def available(self, place: Place, products: Sequence[str], deposits: Sequence[str]) -> StockAnswer:
        reading = self._connections.of(Identity(SERVICE, place.company)).reading(generation=place.generation)
        balances = await self._source.balances(reading, products, deposits)
        amounts = available_in(balances, products, deposits)
        if datetime.now(UTC) - balances.read_at > STOCK_LASTS:  # um saldo antigo é um saldo que não se sabe
            amounts = dict.fromkeys(products)
        return StockAnswer(amounts, balances.read_at)


@dataclass(frozen=True)
class Decision:
    """Uma decisão a tomar, com a venda como ela estava ao começar."""

    id: uuid.UUID
    attempt: int
    place: Place
    store: str | None
    seller: str | None
    revision: int
    offered: bool
    sale: SaleFacts

    @classmethod
    def of(cls, row: Row) -> "Decision | None":
        if row.decision is None:
            return None
        lines = tuple(Line(item["produto"], _number(item["quantidade"])) for item in row.items)
        return cls(
            id=row.decision,
            attempt=row.attempt,
            place=Place(row.company, row.connector, row.generation),
            store=row.store,
            seller=None if row.seller == NOBODY else row.seller,
            revision=row.revision,
            offered=row.offered,
            sale=SaleFacts(open=row.stage == Stage.OPEN, doubt=row.doubt, unit=None, lines=lines),
        )


def _number(value: str | None) -> Decimal | None:
    return None if value is None else Decimal(value)


def _refused(checks: Sequence[Check], *skipping: Reason) -> Reason | None:
    return next((check.reason for check in checks if not check.passed and check.reason not in skipping), None)


class OfferEvaluator:
    def __init__(
        self,
        database: Database,
        access: AccessSettings,
        stock: StockReader | None,
        *,
        live: bool = False,
        learned: bool = False,
        pusher: OfferPusher | None = None,
    ) -> None:
        # `live` é a chave do servidor. Sem ela, nenhuma empresa avisa ninguém, qualquer que seja a escolha dela.
        self._database, self._access, self._stock, self._live = database, access, stock, live
        self._pusher, self._learned = pusher, learned  # as regras nascidas de uma análise das vendas valem?

    async def judge(self, sale: uuid.UUID | None = None) -> bool:
        """Decide sobre esta venda, ou sobre a decisão mais antiga que espera. Falso se não havia nenhuma."""
        try:
            async with self._database.transaction() as session:
                row = await session.execute(
                    text("SELECT * FROM claim_offer_decision(:sale, :late)"), {"sale": sale, "late": LATE_SECONDS}
                )
                decision = Decision.of(row.one())
            if decision is None:
                return False
            await self._decide(decision)
            if self._pusher is not None:
                await self._pusher.deliver(most=1)  # a venda está acontecendo: não espera a próxima passada
        except Exception as exc:
            # A decisão continua esperando, e `catch_up` tenta de novo. O acompanhamento da venda segue.
            logger.warning("Avaliação de uma sugestão interrompida: %s", describe_failure(exc).code)
            return sale is None
        return True

    async def catch_up(self, _: Database | None = None) -> int:
        """As que ficaram pelo caminho: o worker caiu, ou o Bling não respondeu."""
        for done in range(CATCH_UP):
            if not await self.judge():
                return done
        return CATCH_UP

    async def _decide(self, decision: Decision) -> None:
        refusals: Counter[str] = Counter()
        if decision.offered:
            return await self._finish(decision, Outcome.ALREADY)
        if reason := _refused(about_sale(decision.sale), Reason.NO_UNIT):  # a unidade vem do destino, mais abaixo
            return await self._finish(decision, reason)

        now = datetime.now(UTC)
        who = Identity(SERVICE, decision.place.company)
        found = await published_rules(self._database, who, service_transaction, learned=self._learned)
        rules = self._fitting(found, decision.sale, now, refusals, Reason.OTHER_UNIT)
        if not rules:
            return await self._finish(decision, Outcome.NO_RULE, refusals)

        destination = await self._destination(decision)
        if not isinstance(destination, Destination):
            return await self._finish(decision, destination, refusals)
        sale = replace(decision.sale, unit=destination.unit_id)
        rules = self._fitting(rules, sale, now, refusals)
        if not rules:
            return await self._finish(decision, Outcome.NO_RULE, refusals)
        if self._stock is None:
            return await self._finish(decision, Outcome.NO_SOURCE, refusals)

        deposits, stock = await self._deposits(decision.place, destination.unit_id), None
        if deposits:
            stock = await self._stock.available(decision.place, sorted({rule.offer for rule in rules}), deposits)
        for rule in in_order(rules):
            available = stock.amounts.get(rule.offer) if stock else None
            if reason := Verdict(rule, about_stock(rule, available)).refused:
                refusals[reason] += 1
                continue
            return await self._emit(decision, rule, destination, available, refusals, stock, deposits)
        return await self._finish(decision, Outcome.NO_RULE, refusals, stock)

    @staticmethod
    def _fitting(
        rules: Sequence[Rule], sale: SaleFacts, now: datetime, refusals: Counter[str], *later: Reason
    ) -> list[Rule]:
        """As que servem até aqui. O motivo de cada uma das outras é contado uma vez."""
        fitting = []
        for rule in rules:
            reason = _refused(about_rule(rule, sale, now), *later)
            if reason is None:
                fitting.append(rule)
            else:
                refusals[reason] += 1
        return fitting

    async def _destination(self, decision: Decision) -> Any:
        place = decision.place
        return await resolve_destination(
            self._database,
            self._access,
            place.company,
            Connector(place.connector),
            place.generation,
            store=decision.store or NOBODY,
            seller=decision.seller,
        )

    async def _deposits(self, place: Place, unit: uuid.UUID) -> list[str]:
        async with self._database.transaction() as session:
            return await session.scalar(
                text("SELECT unit_bling_deposits(:company, :connector, :generation, :unit)"),
                {
                    "company": place.company,
                    "connector": place.connector,
                    "generation": place.generation,
                    "unit": unit,
                },
            )

    async def _finish(
        self,
        decision: Decision,
        outcome: StrEnum,
        refusals: Counter[str] | None = None,
        stock: StockAnswer | None = None,
    ) -> None:
        async with self._database.transaction() as session:
            await session.execute(
                text(
                    "SELECT finish_offer_decision(:id, :attempt, :outcome, CAST(:refusals AS jsonb), :calls, :stock_at)"
                ),
                {
                    "id": decision.id,
                    "attempt": decision.attempt,
                    "outcome": outcome.value,
                    "refusals": json.dumps(refusals or {}),
                    "calls": int(stock is not None),
                    "stock_at": stock and stock.read_at,
                },
            )

    async def _emit(
        self,
        decision: Decision,
        rule: Rule,
        destination: Destination,
        available: Decimal,
        refusals: Counter[str],
        stock: StockAnswer,
        deposits: Sequence[str],
    ) -> None:
        call = text(
            "SELECT emit_offer(:id, :attempt, :revision, :version, :user, :unit, :computer, :available, "
            "CAST(:refusals AS jsonb), 1, :stock_at, :deposits, :stock_lasts, :live, :lasts, :idle, :seller_idle)"
        )
        values = {
            "id": decision.id,
            "attempt": decision.attempt,
            "revision": decision.revision,
            "version": rule.id,
            "user": destination.user_id,
            "unit": destination.unit_id,
            "computer": destination.computer_id,
            "available": available,
            "refusals": json.dumps(refusals),
            "stock_at": stock.read_at,
            "deposits": list(deposits),
            "stock_lasts": int(STOCK_LASTS.total_seconds()),
            "live": self._live,
            "lasts": LASTS_SECONDS,
        }
        async with self._database.transaction() as session:
            await session.execute(call, values | limits(self._access))
