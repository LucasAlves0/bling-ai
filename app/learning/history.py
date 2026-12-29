"""O histórico de vendas de que as cestas saem: o que uma fonte precisa provar antes de alguém contar algo.

Nenhuma fonte de verdade existe. A lista de pedidos do Bling não traz os itens (DT-49), não separa as lojas (DT-45), e
as vendas acompanhadas pelos avisos (app/pos) só cobrem o tempo em que o Teseu estava ligado. Sem fonte, nada se
aprende.

Nenhum campo fala de quem comprou. Uma fonte que receba isso do Bling o descarta antes de montar um `PastOrder`.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Protocol

from app.bling_mcp import BlingReading


@dataclass(frozen=True)
class PastLine:
    """`product` é a identidade no Bling; `code` é texto, e "0012" e "12" são peças diferentes."""

    line: str
    product: str | None
    code: str | None
    description: str
    quantity: Decimal
    returned: Decimal | None = Decimal(0)  # None: a fonte não sabe se voltou


@dataclass(frozen=True)
class PastOrder:
    order: str
    day: date
    status: int
    store: str | None  # a loja no Bling, se a fonte a informar
    lines: tuple[PastLine, ...]


@dataclass(frozen=True)
class HistoryPage:
    orders: tuple[PastOrder, ...]
    more: bool


@dataclass(frozen=True)
class Coverage:
    """O período de que a fonte garante ter todas as vendas. Um buraco conhecido no meio torna `whole` falso."""

    start: date
    end: date
    whole: bool

    def holds(self, start: date, end: date) -> bool:
        return self.whole and self.start <= start and end <= self.end


class HistorySource(Protocol):
    """Toda leitura passa por `bling`, que confere a conexão antes de cada chamada."""

    name: str
    simulated: bool
    separates_stores: bool  # se `store` é provada em todo pedido: sem isso, não há análise de uma unidade

    async def coverage(self, bling: BlingReading) -> Coverage: ...

    async def orders(self, bling: BlingReading, start: date, end: date, page: int) -> HistoryPage: ...
