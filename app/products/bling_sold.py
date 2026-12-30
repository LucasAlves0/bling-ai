"""Os itens vendidos, lidos pedido por pedido no Bling. Preparada, e desligada até a conferência em uma conta real.

A lista de pedidos não traz os itens: cada pedido custa uma consulta. Por isso a página é pequena, e quem analisa um
período grande recebe uma recusa, e não uma conta pela metade.
"""

from datetime import date
from decimal import Decimal
from typing import Any

from app.bling_mcp import BlingReading
from app.erp.reader import ErpReader
from app.products.sold import Line, SoldPage
from app.sales_service import bling_errors
from app.tool_response import UnexpectedToolResponse, read_amount, read_has_more, read_list

PER_PAGE = 10


class BlingSold:
    name = "Pedidos do Bling"
    simulated = False

    async def sold(self, bling: BlingReading, start: date, end: date, page: int) -> SoldPage:
        with bling_errors("A leitura dos itens vendidos"):
            arguments = {
                "pagina": page, "limite": PER_PAGE, "dataInicial": start.isoformat(), "dataFinal": end.isoformat(),
            }  # fmt: skip
            result = await bling.call_read_tool("listSalesOrders", arguments)
            orders, more = read_list(result), read_has_more(result)
            # Sem comissão, custo ou comprador: o leitor não tem nenhuma dessas permissões.
            reader, lines = ErpReader(()), []
            for order in orders:
                number = order.get("id")
                if isinstance(number, bool) or not isinstance(number, int) or number <= 0:
                    raise UnexpectedToolResponse("pedido sem identidade")
                lines += _lines(await reader.one(bling, "/pedidos/vendas/{idPedidoVenda}", idPedidoVenda=number))
            return SoldPage(tuple(lines), bool(orders) if more is None else more)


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
