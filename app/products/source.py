"""O que uma fonte de produtos e estoque precisa provar para o Teseu usá-la.

Hoje nenhuma prova: os contratos das ferramentas de produto e estoque do MCP não foram lidos em uma conta real, e nome,
filtros e significado de cada saldo não podem ser supostos. Sem fonte, a consulta responde que não está disponível.
Para ligar uma, escreva-a sobre `bling.call_read_tool`, inclua as ferramentas em READ_TOOLS e passe-a a `create_app`.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Protocol

from app.bling_mcp import BlingReading


class SearchBy(StrEnum):
    ID = "id"
    CODE = "codigo"
    DESCRIPTION = "descricao"


@dataclass(frozen=True)
class Price:
    amount: Decimal
    currency: str
    origin: str  # de onde ele vem, para a tela dizer. Um preço sem origem conhecida não entra aqui


@dataclass(frozen=True)
class Product:
    id: str
    code: str | None  # texto, como está no cadastro: "0012" e "12" são produtos diferentes
    description: str
    price: Price | None = None
    active: bool | None = None


@dataclass(frozen=True)
class ProductPage:
    products: tuple[Product, ...]
    more: bool


@dataclass(frozen=True)
class Deposit:
    id: str
    name: str


@dataclass(frozen=True)
class Balance:
    """Cada campo é o que a fonte afirma com esse nome. Um não se calcula a partir do outro; None é "não informou"."""

    product_id: str
    deposit_id: str
    available: Decimal | None
    physical: Decimal | None = None
    reserved: Decimal | None = None


@dataclass(frozen=True)
class Balances:
    rows: tuple[Balance, ...]
    read_at: datetime  # quando o Bling respondeu, e não quando a página pediu


class ProductSource(Protocol):
    """Toda leitura passa por `bling`, que confere a vez, a permissão e a conexão antes de cada chamada."""

    name: str
    simulated: bool

    async def search(self, bling: BlingReading, by: SearchBy, text: str, page: int, limit: int) -> ProductPage: ...

    async def by_ids(self, bling: BlingReading, products: Sequence[str]) -> tuple[Product, ...]:
        """Os do cadastro com estas identidades, de uma vez. Um que falte na resposta não existe mais nele."""
        ...

    async def deposits(self, bling: BlingReading) -> tuple[Deposit, ...]: ...

    async def balances(self, bling: BlingReading, products: Sequence[str], deposits: Sequence[str]) -> Balances:
        """Só dos depósitos pedidos. Um que falte na resposta fica desconhecido, e não zero."""
        ...
