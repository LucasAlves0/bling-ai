"""Vendas inventadas de uma loja que não existe, com associações plantadas. Só para testes e demonstração."""

import random
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from app.bling_mcp import BlingReading
from app.learning.history import Coverage, HistoryPage, PastLine, PastOrder

FINISHED, CANCELLED = 9, 12


@dataclass(frozen=True)
class Planted:
    """Quem leva `trigger` leva também `offer` com esta chance, além do acaso."""

    trigger: str
    offer: str
    chance: float


def invented_orders(  # noqa: PLR0913 (cada um muda a loja inventada)
    products: Sequence[tuple[str, str | None, str]],
    planted: Sequence[Planted],
    *,
    start: date,
    end: date,
    a_day: int,
    seed: int,
    stores: Sequence[str] = ("1",),
    finished: int = FINISHED,
    cancelled: int = CANCELLED,
) -> tuple[PastOrder, ...]:
    """A mesma semente dá sempre os mesmos pedidos."""
    chance = random.Random(seed)  # noqa: S311 (uma loja inventada, e não um segredo)
    known = {product: (code, name) for product, code, name in products}
    # O primeiro sai muito mais do que o último, como em uma loja de verdade.
    weights = [1 / (place + 1) for place in range(len(products))]
    orders = []
    for day in range((end - start).days + 1):
        for number in range(a_day):
            wanted = set(chance.choices(list(known), weights, k=chance.randint(1, 3)))
            wanted |= {one.offer for one in planted if one.trigger in wanted and chance.random() < one.chance}
            lines = tuple(
                PastLine(str(place), product, *known[product], Decimal(1))
                for place, product in enumerate(sorted(wanted), 1)
            )
            status = cancelled if chance.random() < 0.03 else finished
            store = stores[chance.randrange(len(stores))]
            orders.append(PastOrder(f"{day}-{number}", start + timedelta(days=day), status, store, lines))
    return tuple(orders)


@dataclass
class SimulatedHistory:
    """Entrega estes pedidos em páginas. `covers` diz que período a fonte garante."""

    known: tuple[PastOrder, ...]
    covers: Coverage
    name: str = "vendas inventadas"
    simulated: bool = True
    separates_stores: bool = True
    page_size: int = 500
    asked: list[int] = field(default_factory=list)

    async def coverage(self, bling: BlingReading) -> Coverage:
        await bling.verify()
        return self.covers

    async def orders(self, bling: BlingReading, start: date, end: date, page: int) -> HistoryPage:
        await bling.verify()  # como uma fonte de verdade: a conexão e as condições de quem lê valem em cada página
        self.asked.append(page)
        inside = [one for one in self.known if start <= one.day <= end]
        first = (page - 1) * self.page_size
        return HistoryPage(tuple(inside[first : first + self.page_size]), first + self.page_size < len(inside))
