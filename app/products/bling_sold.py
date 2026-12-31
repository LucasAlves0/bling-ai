"""Os itens vendidos, lidos pedido por pedido no Bling. Preparada, e desligada até a conferência em uma conta real.

A lista de pedidos não traz os itens: cada pedido custa uma consulta, e o Bling aceita três por segundo da empresa
inteira. Por isso a lista vem antes: um período que não cabe no prazo da pergunta é recusado sem abrir nenhum pedido.
"""

from datetime import date
from decimal import Decimal
from typing import Any

from app.bling_mcp import BlingReading
from app.erp.reader import CHANGED, ErpReader
from app.products.sold import Line, SoldPage
from app.sales_service import Failure, QueryFailed, bling_errors
from app.tool_response import UnexpectedToolResponse, read_amount

MOST_ORDERS = 40  # cerca de 14 segundos dos 25 que uma pergunta tem


class BlingSold:
    name = "Pedidos do Bling"
    simulated = False

    async def sold(self, bling: BlingReading, start: date, end: date, page: int) -> SoldPage:
        with bling_errors("A leitura dos itens vendidos"):
            # Sem comissão, custo ou comprador: o leitor não tem nenhuma dessas permissões.
            reader, lines = ErpReader(()), []
            # A lista vem inteira: o Bling pode não dizer que há mais, e um pedido que falte faria sobrar estoque.
            orders = await reader.every(bling, "/pedidos/vendas", most=3, dataInicial=start, dataFinal=end)
            if orders.gap == CHANGED:
                raise QueryFailed(Failure.UNAVAILABLE, "Os pedidos mudaram durante a leitura. Refaça a pergunta.")
            if len(orders.rows) > MOST_ORDERS:
                raise QueryFailed(
                    Failure.INVALID,
                    f"O período tem mais de {MOST_ORDERS} pedidos, e ler os itens de cada um demoraria demais. "
                    "Escolha um período menor.",
                )
            if orders.gap:
                raise QueryFailed(Failure.INVALID, "A lista de pedidos não veio inteira. Escolha um período menor.")
            for order in orders.rows:
                number = order.get("id")
                if isinstance(number, bool) or not isinstance(number, int) or number <= 0:
                    raise UnexpectedToolResponse("pedido sem identidade")
                lines += _lines(await reader.one(bling, "/pedidos/vendas/{idPedidoVenda}", idPedidoVenda=number))
            return SoldPage(tuple(lines), False)


def _lines(order: dict[str, Any]) -> list[Line]:
    situation, items = order.get("situacao") or {}, order.get("itens")
    status = situation.get("id")
    try:
        day = date.fromisoformat(str(order.get("data"))[:10])
    except ValueError:
        raise UnexpectedToolResponse("pedido sem data") from None
    if not isinstance(status, int) or not isinstance(items, list) or not order.get("id"):
        raise UnexpectedToolResponse("pedido sem situação ou sem itens")
    # Um desconto do pedido não diz quanto tira de cada item: o valor fica "não informado", e a quantidade vale.
    whole = not read_amount((order.get("desconto") or {}).get("valor"), "desconto")
    return [_line(order["id"], day, status, item, whole) for item in items]


def _line(order: int, day: date, status: int, item: dict[str, Any], whole: bool) -> Line:
    quantity, price = read_amount(item.get("quantidade"), "quantidade"), read_amount(item.get("valor"), "valor")
    product = (item.get("produto") or {}).get("id")
    if quantity is None or not item.get("id"):
        raise UnexpectedToolResponse("item sem identidade ou sem quantidade")
    known = whole and price is not None and not read_amount(item.get("desconto"), "desconto")
    amount: Decimal | None = quantity * price if known else None
    code, name = item.get("codigo"), item.get("descricao")
    return Line(
        str(order), str(item["id"]), day, status, str(product) if product else None, code if code else None,
        name or "Sem nome", quantity, amount,
    )  # fmt: skip
