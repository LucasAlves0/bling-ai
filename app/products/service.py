"""Produtos com o estoque que a pessoa pode ver. Não conhece HTTP, como app/sales_service.py.

O depósito só entra na consulta se estiver ligado a uma unidade que a pessoa alcança. Pedir os da empresa toda e
esconder depois deixaria o total contar o que ela não pode ver.
"""

import logging
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, Field, PlainSerializer

from app.access.links import DepositScope
from app.access.permissions import AccessDenied
from app.bling_failures import describe_failure
from app.bling_mcp import BlingReading
from app.database.errors import DatabaseError
from app.mcp_auth import AuthorizationInProgress, AuthorizationRequired, ConnectionChanged
from app.products.source import Balance, Balances, Deposit, Price, Product, ProductSource, SearchBy
from app.sales_service import Failure, QueryFailed, bling_errors
from app.tool_response import UnexpectedToolResponse

logger = logging.getLogger("uvicorn.error")

STALE_AFTER = timedelta(minutes=15)
MAX_LIMIT = 50
NO_SOURCE = (
    "A consulta de produtos e estoque ainda não está disponível: o Teseu ainda não comprovou como o Bling os informa."
)
_NO_STOCK = "O estoque não pôde ser consultado agora. Os produtos abaixo estão sem saldo."
_CHANGED = "Os depósitos das unidades mudaram durante a consulta. Consulte de novo."
_SIMILAR = (
    "Outros códigos parecidos foram encontrados e deixados de fora. Confira a digitação ou procure pela descrição."
)
_NOT_A_FAILURE = (
    AccessDenied,
    DatabaseError,
    AuthorizationRequired,
    AuthorizationInProgress,
    ConnectionChanged,
    QueryFailed,
)

# Texto, para o navegador não arredondar.
Quantity = Annotated[Decimal, PlainSerializer(lambda value: f"{value.normalize():f}", return_type=str)]


class StockState(StrEnum):
    AVAILABLE = "disponivel"
    ZERO = "zero"
    NEGATIVE = "negativo"
    UNKNOWN = "desconhecido"  # o Bling respondeu, mas não informou este saldo
    PARTIAL = "parcial"  # falta o saldo de algum depósito: a soma dos outros não é o total
    NO_DEPOSIT = "sem_deposito"  # nenhum depósito ligado
    FAILED = "indisponivel"  # a consulta de estoque falhou


class PriceView(BaseModel):
    valor: Quantity
    moeda: str
    origem: str


class UnitView(BaseModel):
    id: UUID
    nome: str


class DepositView(BaseModel):
    codigo: str
    nome: str | None
    estado: StockState
    disponivel: Quantity | None = Field(description="O que o Bling chama de disponível. Nunca sai do físico.")
    fisico: Quantity | None
    reservado: Quantity | None


class UnitStock(BaseModel):
    unidade: UnitView | None = Field(description="Nulo para os depósitos que ninguém ligou a uma unidade.")
    estado: StockState
    disponivel: Quantity | None
    depositos: list[DepositView]


class StockView(BaseModel):
    estado: StockState
    disponivel: Quantity | None = Field(description="Soma dos depósitos ao alcance; nula se faltar algum.")
    unidades: list[UnitStock]


class ProductView(BaseModel):
    id: str
    codigo: str | None
    descricao: str
    ativo: bool | None
    preco: PriceView | None
    estoque: StockView


class ProductsResponse(BaseModel):
    """O que a página recebe. O alcance usado na consulta vai à parte, em `Found`: ele é do servidor."""

    pagina: int
    tem_mais: bool
    proxima_pagina: int | None
    produtos: list[ProductView]
    avisos: list[str]
    escopo: str
    fonte: str
    simulada: bool
    estoque_em: datetime | None = Field(description="Quando o Bling informou os saldos.")
    defasado: bool


@dataclass(frozen=True)
class Found:
    response: ProductsResponse
    scope: DepositScope  # o mesmo do começo ao fim: os saldos são destes depósitos, e de nenhum outro


def _checked(products: Iterable[Product]) -> list[Product]:
    found = list(products)
    if len({product.id for product in found}) != len(found):
        raise UnexpectedToolResponse("produto repetido na mesma página")
    return found


def _by_deposit(balances: Balances, products: set[str], deposits: set[str]) -> dict[tuple[str, str], Balance | None]:
    """Um depósito repetido conta uma vez. Se as duas linhas discordam, nenhuma vale."""
    found: dict[tuple[str, str], Balance | None] = {}
    for row in balances.rows:
        key = row.product_id, row.deposit_id
        if row.product_id not in products or row.deposit_id not in deposits:
            raise UnexpectedToolResponse("saldo que não foi pedido")
        found[key] = row if found.get(key, row) == row else None
    return found


def available_in(balances: Balances, products: Sequence[str], deposits: Sequence[str]) -> dict[str, Decimal | None]:
    """O disponível de cada produto, somado nestes depósitos. Nulo se faltar o saldo de algum: a soma não é o total."""
    found = _by_deposit(balances, set(products), set(deposits))
    totals = {}
    for product in products:
        rows = [found.get((product, deposit)) for deposit in deposits]
        amounts = [row.available for row in rows if row is not None and row.available is not None]
        totals[product] = sum(amounts, Decimal(0)) if deposits and len(amounts) == len(deposits) else None
    return totals


def _state(available: Decimal | None) -> StockState:
    if available is None:
        return StockState.UNKNOWN
    return StockState.ZERO if not available else StockState.AVAILABLE if available > 0 else StockState.NEGATIVE


def _sum(deposits: list[DepositView]) -> tuple[StockState, Decimal | None]:
    known = [deposit.disponivel for deposit in deposits if deposit.disponivel is not None]
    if not deposits:
        return StockState.NO_DEPOSIT, None
    if len(known) < len(deposits):
        return (StockState.PARTIAL if known else StockState.UNKNOWN), None
    total = sum(known, Decimal(0))
    return _state(total), total


class _Shelves:
    """Os depósitos desta consulta, agrupados por unidade."""

    def __init__(self, scope: DepositScope, listed: tuple[Deposit, ...], unit: UUID | None) -> None:
        self.names = {deposit.id: deposit.name for deposit in listed}
        wanted = {code for code, owner in scope.units.items() if unit is None or owner.id == unit}
        if unit is None and scope.whole_company:
            wanted |= set(self.names)
        self.codes = sorted(wanted)
        self.groups: dict[UUID | None, tuple[UnitView | None, list[str]]] = {}
        for code in self.codes:
            owner = scope.units.get(code)
            view = UnitView(id=owner.id, nome=owner.name) if owner else None
            self.groups.setdefault(owner.id if owner else None, (view, []))[1].append(code)

    def stock(self, product: str, found: dict[tuple[str, str], Balance | None] | None) -> StockView:
        if found is None:
            return StockView(estado=StockState.FAILED, disponivel=None, unidades=[])
        units, everything = [], []
        for view, codes in sorted(
            self.groups.values(), key=lambda group: (group[0] is None, group[0] and group[0].nome)
        ):
            deposits = [self._deposit(code, found.get((product, code))) for code in codes]
            state, total = _sum(deposits)
            units.append(UnitStock(unidade=view, estado=state, disponivel=total, depositos=deposits))
            everything += deposits
        state, total = _sum(everything)
        return StockView(estado=state, disponivel=total, unidades=units)

    def _deposit(self, code: str, balance: Balance | None) -> DepositView:
        return DepositView(
            codigo=code,
            nome=self.names.get(code),
            estado=_state(balance.available if balance else None),
            disponivel=balance.available if balance else None,
            fisico=balance.physical if balance else None,
            reservado=balance.reserved if balance else None,
        )


def _price(price: Price | None) -> PriceView | None:
    return PriceView(valor=price.amount, moeda=price.currency, origem=price.origin) if price else None


async def find_products(
    bling: BlingReading,
    source: ProductSource,
    read_scope: Callable[[], Awaitable[DepositScope]],
    by: SearchBy,
    text: str,
    page: int,
    limit: int,
    unit: UUID | None = None,
) -> Found:
    async def same_scope() -> None:
        if await read_scope() != scope:
            raise QueryFailed(Failure.UNAVAILABLE, _CHANGED)

    with bling_errors("A consulta de produtos"):
        scope = await read_scope()
        answer = await source.search(bling, by, text, page, limit)
        if bling.generation != scope.generation:
            raise ConnectionChanged()
        products, notes = _checked(answer.products), []
        # Um código é comparado como texto. Um parecido nunca entra no lugar do pedido.
        exact = {SearchBy.ID: "id", SearchBy.CODE: "code"}.get(by)
        if exact and len(same := [one for one in products if getattr(one, exact) == text]) < len(products):
            products = same
            notes.append(_SIMILAR)
        balances, found = None, {}
        # Quem perde uma unidade e mantém outra ainda pode ver estoque, mas não o daquela: o alcance é conferido antes
        # de cada consulta de depósito ou de saldo, inclusive das repetidas, e de novo com a resposta na mão (D7-02).
        with bling.only_while(same_scope):
            listed = await source.deposits(bling) if products and scope.whole_company else ()
            shelves = _Shelves(scope, listed, unit)
            if products and shelves.codes:
                balances, found = await _balances(bling, source, [one.id for one in products], shelves.codes)
        if products:
            await same_scope()
    if found is None:
        notes.append(_NO_STOCK)
    response = ProductsResponse(
        pagina=page,
        tem_mais=answer.more,
        proxima_pagina=page + 1 if answer.more else None,
        produtos=[
            ProductView(
                id=one.id,
                codigo=one.code,
                descricao=one.description,
                ativo=one.active,
                preco=_price(one.price),
                estoque=shelves.stock(one.id, found),
            )
            for one in products
        ],
        avisos=notes,
        escopo=_scope_name(scope, unit),
        fonte=source.name,
        simulada=source.simulated,
        estoque_em=balances.read_at if balances else None,
        defasado=balances is not None and datetime.now(UTC) - balances.read_at > STALE_AFTER,
    )
    return Found(response, scope)


@dataclass(frozen=True)
class Stocked:
    """O estoque de produtos já identificados, em uma leitura só."""

    stock: dict[str, StockView]
    scope: DepositScope
    places: str
    read_at: datetime | None
    stale: bool


async def named_products(bling: BlingReading, source: ProductSource, ids: Sequence[str]) -> dict[str, Product]:
    """Confere no cadastro de agora: uma identidade guardada na conversa, sozinha, não prova nada."""
    with bling_errors("A consulta de produtos"):
        found = _checked(await source.by_ids(bling, ids))
    if {one.id for one in found} - set(ids):
        raise UnexpectedToolResponse("produto que não foi pedido")
    return {one.id: one for one in found}


async def stock_of(
    bling: BlingReading,
    source: ProductSource,
    read_scope: Callable[[], Awaitable[DepositScope]],
    ids: Sequence[str],
    unit: UUID | None = None,
) -> Stocked:
    async def same_scope() -> None:
        if await read_scope() != scope:
            raise QueryFailed(Failure.UNAVAILABLE, _CHANGED)

    with bling_errors("A consulta de estoque"):
        scope = await read_scope()
        with bling.only_while(same_scope):
            listed = await source.deposits(bling) if scope.whole_company else ()
            shelves = _Shelves(scope, listed, unit)
            balances, found = await _balances(bling, source, list(ids), shelves.codes) if shelves.codes else (None, {})
        # Só depois da primeira leitura se sabe em que conexão ela foi feita. Sem nenhum depósito, nada foi lido.
        if bling.generation not in (None, scope.generation):
            raise ConnectionChanged()
        await same_scope()
    return Stocked(
        {one: shelves.stock(one, found) for one in ids},
        scope,
        _scope_name(scope, unit),
        balances.read_at if balances else None,
        balances is not None and datetime.now(UTC) - balances.read_at > STALE_AFTER,
    )


async def _balances(
    bling: BlingReading, source: ProductSource, products: list[str], deposits: list[str]
) -> tuple[Balances | None, dict[tuple[str, str], Balance | None] | None]:
    """Sem o estoque, o produto continua valendo. Sem o acesso ou a conexão, nada vale."""
    try:
        balances = await source.balances(bling, products, deposits)
        return balances, _by_deposit(balances, set(products), set(deposits))
    except _NOT_A_FAILURE:
        raise
    except Exception as exc:
        failure = describe_failure(exc)
        logger.error("A consulta de estoque falhou na etapa %s: %s", failure.stage, failure.message)
        return None, None


def _scope_name(scope: DepositScope, unit: UUID | None) -> str:
    names = {owner.id: owner.name for owner in scope.units.values() if unit is None or owner.id == unit}
    if scope.whole_company and unit is None:
        return "Todos os depósitos da empresa"
    return ", ".join(sorted(names.values())) or "Nenhum depósito ligado"
