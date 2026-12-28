"""Uma fonte de produtos simulada. Os dados são inventados, e o formato é o do Teseu, não o do Bling."""

from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal

from app.bling_mcp import BlingReading
from app.products.sold import Line, SoldPage
from app.products.source import Balance, Balances, Deposit, Price, Product, ProductPage, SearchBy

DONE = 9  # a situação "Atendido" do Bling simulado de `tests/integration`


def line(  # noqa: PLR0913 (um item tem estes campos)
    order: str, day: str, product: str | None, quantity: str, amount: str | None = None, *, status: int = DONE,
    code: str | None = None, description: str | None = None, item: str = "1",
) -> Line:  # fmt: skip
    return Line(
        order, item, date.fromisoformat(day), status, product, code, description or f"Produto fictício {product}",
        Decimal(quantity), Decimal(amount) if amount is not None else None,
    )  # fmt: skip


class SimulatedSold:
    """Itens vendidos inventados, em páginas. Como a de produtos, passa pela vez, pela permissão e pela conexão."""

    name = "Vendas simuladas"
    simulated = True

    def __init__(self, *lines: Line, per_page: int = 100) -> None:
        self.lines, self.per_page = list(lines), per_page
        self.reads: list[tuple[date, date, int]] = []
        self.fail: dict[int, Exception] = {}  # por página
        self.pages: list[SoldPage] | None = None  # páginas prontas, para o que uma fonte não devia responder
        self.after: Callable[[int], Awaitable[None]] | None = None

    async def sold(self, bling: BlingReading, start: date, end: date, page: int) -> SoldPage:
        await bling.verify()
        self.reads.append((start, end, page))
        if self.after is not None:
            await self.after(len(self.reads))
        if page in self.fail:
            raise self.fail[page]
        if self.pages is not None:
            return self.pages[page - 1]
        found = [one for one in self.lines if start <= one.day <= end]
        first = (page - 1) * self.per_page
        return SoldPage(tuple(found[first : first + self.per_page]), len(found) > first + self.per_page)


PRICE = Price(Decimal("19.90"), "BRL", "Preço de venda do cadastro")


class SimulatedProducts:
    """Lê de verdade os contratos do Bling simulado antes de responder: vez, permissão e conexão são as reais."""

    name = "Catálogo simulado"
    simulated = True

    def __init__(self) -> None:
        self.products = [
            Product("1", "0012", "Borracha fictícia de geladeira", PRICE, True),
            Product("2", "12", "Borracha fictícia de freezer", None, True),
            Product("3", "0012-A", "Kit fictício de borrachas", PRICE, False),
        ]
        self.listed = [Deposit("10", "Prateleira"), Deposit("20", "Galpão")]
        self.stock: dict[tuple[str, str], Balance] = {}
        self.extra: list[Balance] = []
        self.read_at: datetime | None = None
        self.fail: Exception | None = None
        self.more = False
        self.asked: list[tuple[str, ...]] = []  # os depósitos de cada consulta de saldo
        self.answered: list[str] = []  # o que o Bling chegou a responder
        self.before: Callable[[str], Awaitable[None]] | None = None
        self.after: Callable[[str], Awaitable[None]] | None = None  # com a resposta já lida

    def put(self, product: str, deposit: str, available: str | None, physical: str | None = None) -> None:
        amounts = [Decimal(value) if value is not None else None for value in (available, physical)]
        self.stock[product, deposit] = Balance(product, deposit, *amounts)

    async def _read(self, bling: BlingReading, what: str) -> None:
        if self.before is not None:
            await self.before(what)
        await bling.verify()
        self.answered.append(what)
        if self.after is not None:
            await self.after(what)

    async def search(self, bling: BlingReading, by: SearchBy, text: str, page: int, limit: int) -> ProductPage:
        await self._read(bling, "search")
        # Como muitas buscas, traz também os parecidos: separar é obrigação do Teseu.
        found = [
            product
            for product in self.products
            if text.casefold()
            in {SearchBy.ID: product.id, SearchBy.CODE: product.code or ""}.get(by, product.description).casefold()
        ]
        start = (page - 1) * limit
        return ProductPage(tuple(found[start : start + limit]), self.more or len(found) > start + limit)

    async def by_ids(self, bling: BlingReading, products: Sequence[str]) -> tuple[Product, ...]:
        await self._read(bling, "by_ids")
        return tuple(one for one in self.products if one.id in products)

    async def deposits(self, bling: BlingReading) -> tuple[Deposit, ...]:
        await self._read(bling, "deposits")
        return tuple(self.listed)

    async def balances(self, bling: BlingReading, products: Sequence[str], deposits: Sequence[str]) -> Balances:
        self.asked.append(tuple(deposits))
        await self._read(bling, "balances")
        if self.fail is not None:
            raise self.fail
        rows = [row for key, row in self.stock.items() if key[0] in products and key[1] in deposits]
        return Balances((*rows, *self.extra), self.read_at or datetime.now(UTC))
