"""Acompanhar uma venda: ler no Bling o que mudou e guardar o que ele respondeu. Desenho em docs/POS_EVENTS.md.

O aviso só diz que algo mudou, e pode chegar atrasado, repetido ou fora de ordem. Quem diz como a venda está é o
Bling, lido depois dele. O que não puder ser confirmado fica marcado como dúvida, e nunca é completado por suposição.
"""

import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Any, Protocol

from sqlalchemy import Row, text

from app.access.context import SERVICE, Identity, service_transaction
from app.bling_failures import describe_failure
from app.bling_mcp import BlingConnections, ConnectionChanged
from app.business_rules.policy import Policy, resolve
from app.business_rules.versions import RulesVersion, current_rules
from app.database.engine import Database
from app.database.errors import DatabaseError
from app.sales_orders import SaleSnapshot, list_sales_orders, list_sales_statuses, read_sale
from app.tool_response import ResourceNotFound

logger = logging.getLogger("app.jobs")

# O Bling pode avisar antes de a consulta mostrar a mudança. Depois deste prazo, o que ele responde é o que vale: o
# pedido mudou de novo, e o segundo aviso não chegou.
SETTLES_IN_SECONDS = 600
CATALOG_SECONDS = 3600
CHECKS_PER_ROUND = 5
LISTING_SECONDS = 600
LISTING_PAGES = 2
LISTING_LIMIT = 100


class Stage(StrEnum):
    """Como a venda está, pelas regras da empresa. Ficar parada não a termina."""

    OPEN = "open"
    FINISHED = "finished"
    CANCELLED = "cancelled"
    DELETED = "deleted"
    UNKNOWN = "unknown"  # a regra da empresa não diz o que é esta situação


class Doubt(StrEnum):
    """Por que o que está guardado pode não ser o que está no Bling. Com uma dúvida, nada é recomendado."""

    NOT_READ = "not_read"
    STALE = "stale_detail"  # a consulta ainda não mostra o que o aviso disse
    MISSING = "missing"  # o Bling diz que o pedido não existe, e nenhum aviso de exclusão chegou
    NO_ANSWER = "no_answer"


class StaleDetail(Exception):
    """A tarefa volta mais tarde: a consulta ainda não alcançou o aviso."""


@dataclass(frozen=True)
class Place:
    """De quem é um código. O mesmo código em outra geração pode ser de outra conta."""

    company: uuid.UUID
    connector: str
    generation: int


@dataclass(frozen=True)
class Claim:
    """Uma leitura começada, com os avisos que ela responde e o que o mais novo deles dizia."""

    place: Place
    sale: uuid.UUID
    number: int
    order: str
    events: tuple[uuid.UUID, ...]
    store: str | None
    seller: str | None
    status: str | None
    total: Decimal | None
    age: float | None  # segundos desde o aviso mais novo

    @classmethod
    def of(cls, row: Row) -> "Claim | None":
        if row.step != "read":
            return None
        return cls(
            place=Place(row.company, row.connector, row.generation),
            sale=row.sale,
            number=row.claim,
            order=row.order_ref,
            events=tuple(row.events),
            store=row.store_ref,
            seller=row.seller_ref,
            status=row.status_ref,
            total=row.total,
            age=row.age,
        )


@dataclass(frozen=True)
class ListedSale:
    order: str
    status: str | None
    total: Decimal | None


class SaleSource(Protocol):
    """O Bling, para quem acompanha vendas. `ConnectionChanged` se a geração pedida não for a de agora."""

    async def read(self, place: Place, order: str) -> SaleSnapshot: ...

    async def statuses(self, place: Place) -> list[dict[str, Any]]: ...

    async def listed(self, place: Place, start: date, end: date) -> list[ListedSale]: ...


class BlingSales:
    """Pelo mesmo leitor da página: a mesma conexão, o mesmo ritmo e as mesmas pausas."""

    def __init__(self, connections: BlingConnections, clock: Callable[[], float] = time.monotonic) -> None:
        self._connections, self._clock = connections, clock
        self._catalogs: dict[Place, tuple[float, list[dict[str, Any]]]] = {}

    def _reading(self, place: Place):
        return self._connections.of(Identity(SERVICE, place.company)).reading(generation=place.generation)

    async def read(self, place: Place, order: str) -> SaleSnapshot:
        return await read_sale(self._reading(place), order)

    async def statuses(self, place: Place) -> list[dict[str, Any]]:
        until, known = self._catalogs.get(place, (0.0, []))
        if not known or until < self._clock():
            reading = self._reading(place)
            async with reading.kept_open():
                known = (await list_sales_statuses(reading)).statuses
            self._catalogs[place] = self._clock() + CATALOG_SECONDS, known
        return known

    async def listed(self, place: Place, start: date, end: date) -> list[ListedSale]:
        found, reading = [], self._reading(place)
        async with reading.kept_open():
            for page in range(1, LISTING_PAGES + 1):
                answer = await list_sales_orders(reading, start, end, page, LISTING_LIMIT)
                found += [_listed(order) for order in answer.orders]
                if not answer.has_more:
                    break
        return [sale for sale in found if sale is not None]


def _listed(order: dict[str, Any]) -> ListedSale | None:
    code, status, total = order.get("id"), order.get("situacao"), order.get("total")
    status = status.get("id") if isinstance(status, dict) else None
    if not isinstance(code, int):
        return None
    return ListedSale(
        str(code), None if status is None else str(status), None if total is None else Decimal(str(total))
    )


def stage_of(status: str | None, policy: Policy, statuses: list[dict[str, Any]]) -> Stage:
    found = resolve(policy, statuses)
    for stage, codes in (
        (Stage.FINISHED, found.included),
        (Stage.CANCELLED, found.excluded),
        (Stage.OPEN, found.open),
    ):
        if status is not None and status in map(str, codes):
            return stage
    return Stage.UNKNOWN


def is_stale(claim: Claim, sale: SaleSnapshot) -> bool:
    """A resposta contraria o aviso mais novo, e ele é recente. O que um dos dois não informou não conta."""
    if claim.age is None or claim.age > SETTLES_IN_SECONDS:
        return False
    pairs = (
        (claim.store, sale.store),
        (claim.seller, sale.seller),
        (claim.status, sale.status),
        (claim.total, sale.total),
    )
    return any(said is not None and read is not None and said != read for said, read in pairs)


def _content(sale: SaleSnapshot, stage: Stage, name: str | None, rules: RulesVersion) -> str:
    plain = lambda value: None if value is None else format(value, "f")  # noqa: E731
    return json.dumps(
        {
            "numero": sale.number,
            "loja": sale.store,
            "vendedor": sale.seller,
            "situacao": sale.status,
            "situacao_nome": name,
            "etapa": stage,
            "total": plain(sale.total),
            "regras": rules.number,
            "itens": [
                {
                    "produto": item.product,
                    "codigo": item.code,
                    "descricao": item.description,
                    "quantidade": plain(item.quantity),
                    "valor": plain(item.value),
                }
                for item in sale.items
            ],
        }
    )


class Projection:
    """As vendas acompanhadas, no banco. Vários workers podem usá-la ao mesmo tempo."""

    def __init__(
        self, database: Database, source: SaleSource, judge: Callable[[uuid.UUID], Awaitable[object]] | None = None
    ) -> None:
        # `judge` decide sobre uma sugestão depois de a venda estar guardada (app/offers/evaluation.py), e nunca falha.
        self._database, self._source, self._judge = database, source, judge

    async def follow(self, event: uuid.UUID) -> None:
        """Responde a um aviso, com todos os que esperam pelo mesmo pedido."""
        claim = await self._claim("claim_pos_order(:event)", event=event)
        if claim is not None:
            await self._read(claim)

    async def check_due(self, _: Database | None = None) -> int:
        """Confere o que está na hora, poucos por vez: as consultas são as mesmas que as pessoas usam."""
        for done in range(CHECKS_PER_ROUND):
            claim = await self._claim("claim_due_pos_order()")
            if claim is None:
                return done
            try:
                await self._read(claim)
            except StaleDetail:
                continue
            except DatabaseError:
                raise
            except Exception as exc:
                # Se o Bling não responde a esta, também não responderia às próximas.
                logger.warning("Conferência das vendas interrompida: %s", describe_failure(exc).code)
                return done
        return CHECKS_PER_ROUND

    async def find_missing(self, _: Database | None = None) -> int:
        """Procura entre as vendas de ontem e de hoje as que nenhum aviso contou."""
        async with self._database.transaction() as session:
            place = (
                await session.execute(text("SELECT * FROM claim_pos_listing(:every)"), {"every": LISTING_SECONDS})
            ).one()
        if place.company is None:
            return 0
        place = Place(place.company, place.connector, place.generation)
        # Em UTC, "hoje" já pode ser amanhã na loja. Com o dia anterior, o dia dela está sempre incluído.
        today = datetime.now(UTC).date()
        try:
            found = await self._source.listed(place, today - timedelta(days=1), today)
        except ConnectionChanged:
            return 0
        orders = [
            {"pedido": sale.order, "situacao": sale.status, "total": None if sale.total is None else str(sale.total)}
            for sale in found
        ]
        async with self._database.transaction() as session:
            return await session.scalar(
                text("SELECT note_listed_pos_orders(:company, :connector, :generation, CAST(:orders AS jsonb))"),
                {
                    "company": place.company,
                    "connector": place.connector,
                    "generation": place.generation,
                    "orders": json.dumps(orders),
                },
            )

    async def _claim(self, call: str, **values: Any) -> Claim | None:
        async with self._database.transaction() as session:
            row = (await session.execute(text(f"SELECT * FROM {call}"), values)).one()  # noqa: S608 (constante)
        return Claim.of(row)

    async def _read(self, claim: Claim) -> None:
        try:
            # As regras, antes: se mudarem durante a consulta, a próxima leitura usa as novas.
            rules = await current_rules(self._database, Identity(SERVICE, claim.place.company), service_transaction)
            sale = await self._source.read(claim.place, claim.order)
            statuses = await self._source.statuses(claim.place)
        except ResourceNotFound:
            # Pode ter sido excluída, e o aviso ainda não chegou. Só ele encerra a venda.
            await self._settle(claim, finish=True, doubt=Doubt.MISSING)
            return
        except (ConnectionChanged, DatabaseError):
            raise
        except Exception:
            await self._settle(claim, finish=False, doubt=Doubt.NO_ANSWER)
            raise
        stage = stage_of(sale.status, rules.policy, statuses)
        name = next((status["nome"][:80] for status in statuses if str(status["id"]) == sale.status), None)
        stale = is_stale(claim, sale)
        await self._settle(
            claim, finish=not stale, doubt=Doubt.STALE if stale else None, content=_content(sale, stage, name, rules)
        )
        if stale:
            raise StaleDetail()
        if claim.events and self._judge is not None:
            await self._judge(claim.sale)

    async def _settle(self, claim: Claim, *, finish: bool, doubt: Doubt | None, content: str | None = None) -> str:
        async with self._database.transaction() as session:
            return await session.scalar(
                text("SELECT settle_pos_order(:sale, :claim, :events, :finish, :doubt, CAST(:content AS jsonb))"),
                {
                    "sale": claim.sale,
                    "claim": claim.number,
                    "events": list(claim.events),
                    "finish": finish,
                    "doubt": doubt,
                    "content": content,
                },
            )
