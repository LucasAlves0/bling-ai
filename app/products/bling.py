"""A leitura de produtos, depósitos e saldos do Bling, preparada e **desligada**.

Os nomes das ferramentas vêm da documentação pública do Bling, lida em 30/12/2026. Os argumentos e o formato das
respostas seguem a API REST, como `listSalesOrders` já faz, e isso é uma suposição: ninguém leu estes contratos em uma
conta real (DT-49). Por isso nenhuma ferramenta daqui está em READ_TOOLS, `call_read_tool` recusa todas, e
`create_app` não recebe esta fonte. O que falta para ligar está em docs/BLING_MODULES.md.
"""

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from app.bling_mcp import BlingReading
from app.products.source import Balance, Balances, Deposit, Price, Product, ProductPage, SearchBy
from app.tool_response import UnexpectedToolResponse, read_has_more, read_list

# O que seria enviado. Ao ligar, cada entrada passa a USES, em app/integrations/catalog.py, com o contrato já lido.
PROPOSED: dict[str, dict[str, Any]] = {
    "listProducts": {"pagina": 1, "limite": 100, "criterio": 5, "nome": "borracha"},
    "listWarehouses": {"pagina": 1, "limite": 100},
    "getStockBalance": {"idDeposito": 1, "idsProdutos": [1]},
    "listProductCategories": {"pagina": 1, "limite": 100},
    "listProductSuppliers": {"pagina": 1, "limite": 100, "idProduto": 1},
}
EVERY_STATE = 5  # sem isto, o Bling lista só os "últimos incluídos"
PER_CALL = 100
MOST_PAGES = 20
MOST = Decimal(10) ** 12  # um preço ou saldo acima disto é defeito da resposta
_FILTERS = {SearchBy.ID: "idsProdutos", SearchBy.CODE: "codigos", SearchBy.DESCRIPTION: "nome"}


@dataclass(frozen=True)
class Category:
    id: str
    name: str
    parent: str | None


@dataclass(frozen=True)
class SupplierCode:
    """O código da peça no fornecedor. O custo vem na mesma resposta e não é lido: é de outra permissão."""

    product_id: str
    code: str


class BlingProducts:
    name = "Cadastro do Bling"
    simulated = False

    async def search(self, bling: BlingReading, by: SearchBy, text: str, page: int, limit: int) -> ProductPage:
        value: Any = text
        if by is not SearchBy.DESCRIPTION:
            if by is SearchBy.ID and not _is_id(text):
                return ProductPage((), False)
            value = [int(text) if by is SearchBy.ID else text]
        arguments = {"pagina": page, "limite": limit, "criterio": EVERY_STATE, _FILTERS[by]: value}
        rows, more = await _page(bling, "listProducts", arguments)
        return ProductPage(tuple(_products(rows)), more)

    async def by_ids(self, bling: BlingReading, products: Sequence[str]) -> tuple[Product, ...]:
        found: dict[str, Product] = {}
        for some in _in_parts(products):
            arguments = {"pagina": 1, "limite": PER_CALL, "criterio": EVERY_STATE, "idsProdutos": some}
            rows, more = await _page(bling, "listProducts", arguments)
            came = {_id(row) for row in rows}
            # Quem pediu entende a falta como "não existe mais": só vale se o filtro funcionou e a lista está inteira.
            if came - set(map(str, some)):
                raise UnexpectedToolResponse("produto que não foi pedido")
            if more and len(came) < len(some):
                raise UnexpectedToolResponse("produtos pedidos em mais de uma página")
            found |= {one.id: one for one in _products(rows)}
        return tuple(found[one] for one in dict.fromkeys(products) if one in found)

    async def deposits(self, bling: BlingReading) -> tuple[Deposit, ...]:
        rows = await _every(bling, "listWarehouses")
        return tuple(Deposit(_id(row), _text(row, "descricao") or "Sem nome") for row in rows)

    async def balances(self, bling: BlingReading, products: Sequence[str], deposits: Sequence[str]) -> Balances:
        """Um depósito por vez: o que a pessoa não alcança nem é pedido ao Bling."""
        found = []
        read_at = datetime.now(UTC)  # a hora da primeira leitura: o conjunto não é mais novo do que ela
        # Um vínculo digitado errado não derruba os outros: o saldo dele fica faltando, e quem lê diz isso.
        for deposit in filter(_is_id, dict.fromkeys(deposits)):
            for some in _in_parts(products):
                arguments = {"idDeposito": _number(deposit), "idsProdutos": some}
                rows, more = await _page(bling, "getStockBalance", arguments)
                if more:
                    raise UnexpectedToolResponse("saldos em mais de uma página")
                found.extend(_balance(row, deposit) for row in rows)
        return Balances(tuple(found), read_at)

    async def categories(self, bling: BlingReading) -> tuple[Category, ...]:
        found = []
        for row in await _every(bling, "listProductCategories"):
            parent = row.get("categoriaPai")
            above = _id(parent) if isinstance(parent, dict) and parent.get("id") else None  # 0 é "sem categoria acima"
            found.append(Category(_id(row), _text(row, "descricao") or "Sem nome", above))
        return tuple(found)

    async def supplier_codes(self, bling: BlingReading, product: str) -> tuple[SupplierCode, ...]:
        found = []
        for row in await _every(bling, "listProductSuppliers", idProduto=_number(product)):
            if _id(row.get("produto")) != product:
                raise UnexpectedToolResponse("código de um produto que não foi pedido")
            code = _text(row, "codigo")
            if code:
                found.append(SupplierCode(product, code))
        return tuple(found)


async def _page(bling: BlingReading, tool: str, arguments: dict[str, Any]) -> tuple[list[dict[str, Any]], bool]:
    result = await bling.call_read_tool(tool, arguments)
    rows = read_list(result)
    more = read_has_more(result)
    # Sem o aviso de que há mais, uma página cheia pode não ser a última.
    return rows, len(rows) >= arguments.get("limite", PER_CALL + 1) if more is None else more


async def _every(bling: BlingReading, tool: str, **filters: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for page in range(1, MOST_PAGES + 1):
        rows, more = await _page(bling, tool, {"pagina": page, "limite": PER_CALL} | filters)
        found.extend(rows)
        if not more:
            if len({_id(row) for row in found}) != len(found):
                raise UnexpectedToolResponse("item repetido entre as páginas")
            return found
    raise UnexpectedToolResponse("mais páginas do que o previsto")  # uma lista pela metade não vale como inteira


def _in_parts(products: Iterable[str]) -> Iterator[list[int]]:
    numbers = [_number(one) for one in dict.fromkeys(products)]
    for start in range(0, len(numbers), PER_CALL):
        yield numbers[start : start + PER_CALL]


def _is_id(text: str) -> bool:
    return text.isascii() and text.isdigit() and not text.startswith("0")


def _number(identity: str) -> int:
    if not _is_id(identity):
        raise ValueError("Identidade inválida.")
    return int(identity)


def _id(row: Any) -> str:
    value = row.get("id") if isinstance(row, dict) else None
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise UnexpectedToolResponse("registro sem identidade")
    return str(value)


def _text(row: dict[str, Any], name: str) -> str | None:
    """O texto como está no cadastro. Um código que virou número já perdeu os zeros, e não vale."""
    value = row.get(name)
    if value is None:
        return None
    if not isinstance(value, str):
        raise UnexpectedToolResponse(f"{name} não é texto")
    return value.strip() or None


def _amount(row: dict[str, Any], name: str) -> Decimal | None:
    value = row.get(name)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        raise UnexpectedToolResponse(f"{name} não é número")
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        raise UnexpectedToolResponse(f"{name} não é número") from None
    if not amount.is_finite() or abs(amount) > MOST:
        raise UnexpectedToolResponse(f"{name} não é número")
    return amount


def _products(rows: Iterable[dict[str, Any]]) -> Iterator[Product]:
    for row in rows:
        state = _text(row, "situacao")
        if state not in {"A", "I", None}:
            continue  # um produto excluído não é do cadastro
        price = _amount(row, "preco")
        yield Product(
            _id(row),
            _text(row, "codigo"),
            _text(row, "nome") or "Sem nome",
            # Zero é um cadastro sem preço, e não uma peça de graça. O custo, que vem ao lado, não é lido.
            Price(price, "BRL", "Preço de venda do cadastro do Bling") if price and price > 0 else None,
            None if state is None else state == "A",
        )


def _balance(row: dict[str, Any], deposit: str) -> Balance:
    # A resposta documentada não diz de que depósito é. Se disser, tem de ser só o pedido: o total da empresa não pode
    # passar por saldo de uma unidade. Se não disser, só a conferência em uma conta real prova (docs/BLING_MODULES.md).
    named = row.get("depositos") or row.get("deposito") or []
    if any(_id(one) != deposit for one in (named if isinstance(named, list) else [named])):
        raise UnexpectedToolResponse("saldo de um depósito que não foi pedido")
    # Na documentação, o "virtual" já desconta o reservado. O reservado sozinho não vem, e não se calcula.
    return Balance(
        _id(row.get("produto")), deposit, _amount(row, "saldoVirtualTotal"), _amount(row, "saldoFisicoTotal")
    )
