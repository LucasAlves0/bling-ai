"""Consultas de pedidos de venda pelas ferramentas de leitura do MCP do Bling.

`SalesOrdersPage`, `SalesStatusCatalog` e o detalhe já reduzido são o que o resto da aplicação conhece. Um leitor por
REST, se vier a existir, devolve estes mesmos valores (docs/decisions/0001-conectores-do-bling.md).
"""

import re
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from mcp_types import CallToolResult

from app.bling_mcp import BlingReader
from app.tool_response import (
    ResourceNotFound,
    UnexpectedToolResponse,
    describe_shape,
    read_data,
    read_has_more,
    read_list,
)

NOBODY = "0"  # como o Bling diz "sem vendedor" ou "sem loja". Não informar é outra coisa: None

LIST_TOOL = "listSalesOrders"
DETAIL_TOOL = "getSalesOrder"
MODULES_TOOL = "listStatusModules"
TRANSITIONS_TOOL = "listStatusModuleTransitions"

_LIMIT = 10**14  # um número absurdo não é de uma venda, e o banco o recusaria


def _whole(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and abs(value) < 2**63 else None


def _number(value: Any) -> int | float | None:
    """O valor como veio no JSON: quem soma precisa do que foi escrito. NaN e infinito também não passam."""
    return (
        value if isinstance(value, int | float) and not isinstance(value, bool) and -_LIMIT < value < _LIMIT else None
    )


def _words(value: Any) -> str | int | None:
    """Um texto curto, ou um número no lugar dele: o tipo do número da venda não está provado."""
    return value[:200] if isinstance(value, str) else _whole(value)


def _day(value: Any) -> str | None:
    """O Bling envia 0000-00-00 quando a data não foi preenchida. É uma ausência, e não um dia."""
    valid = isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value)
    return value if valid and value != "0000-00-00" else None


type Shape = Mapping[str, "Shape | Callable[[Any], Any]"]

# O que sai de uma resposta, em todos os níveis e com o tipo de cada campo. Um campo que não está aqui não sai, mesmo
# dentro de um objeto conhecido; um conhecido com outro formato vira "não informado" (D7-01).
_STATUS: Shape = {"id": _whole, "valor": _whole}
_STORE: Shape = {"id": _whole, "unidadeNegocio": {"id": _whole}}
_ORDER: Shape = {
    "id": _whole,
    "numero": _words,
    "numeroLoja": _words,
    "data": _day,
    "total": _number,
    "situacao": _STATUS,
    "loja": _STORE,
}

# Campos pedidos ao Bling e devolvidos pela API. O contato fica de fora porque traz
# dados pessoais do cliente que esta listagem não precisa.
ORDER_FIELDS = tuple(_ORDER)

# Campos do detalhe. getSalesOrder não permite escolher campos, então a seleção é feita
# aqui: contato, etiqueta de entrega, observações, parcelas e vendedor são descartados.
_DETAIL: Shape = {
    "id": _whole,
    "numero": _words,
    "numeroLoja": _words,
    "data": _day,
    "dataSaida": _day,
    "dataPrevista": _day,
    "totalProdutos": _number,
    "outrasDespesas": _number,
    "total": _number,
}
_DISCOUNT: Shape = {"valor": _number, "unidade": _words}
_ITEM: Shape = {
    "codigo": _words,
    "descricao": _words,
    "unidade": _words,
    "quantidade": _number,
    "valor": _number,
    "desconto": _number,
}

# Nome e descrição do módulo de pedidos de venda em listStatusModules.
_SALES_MODULE_LABELS = frozenset({"vendas", "pedidos de venda", "pedidos de vendas"})


class SalesModuleNotFound(Exception):
    """O catálogo não identifica um único módulo de pedidos de venda."""


@dataclass
class SalesOrdersPage:
    orders: list[dict[str, Any]]
    has_more: bool | None  # None: o Bling não informou


@dataclass
class SalesStatusCatalog:
    module_id: int
    statuses: list[dict[str, Any]]


def _read(source: Any, shape: Shape) -> dict[str, Any]:
    """Só os campos do formato que vieram. Um objeto sem nada que se conheça vira None."""
    if not isinstance(source, dict):
        return {}
    return {
        key: kind(source[key]) if callable(kind) else _read(source[key], kind) or None
        for key, kind in shape.items()
        if key in source
    }


def parse_page(result: CallToolResult) -> SalesOrdersPage:
    return SalesOrdersPage(
        orders=[_read(order, _ORDER) for order in read_list(result)],
        has_more=read_has_more(result),
    )


async def list_sales_orders(
    bling: BlingReader, start: date, end: date, page: int, limit: int, statuses: Sequence[int] = ()
) -> SalesOrdersPage:
    """Busca uma única página; `buscar_tudo` não é usado."""
    arguments: dict[str, Any] = {
        "dataInicial": start.isoformat(),
        "dataFinal": end.isoformat(),
        "pagina": page,
        "limite": limit,
        "fields": list(ORDER_FIELDS),
    }
    if statuses:  # sem filtro, nem o nome dele vai: um contrato que mudasse só nisso pararia a lista inteira
        arguments["idsSituacoes"] = list(statuses)
    return parse_page(await bling.call_read_tool(LIST_TOOL, arguments))


def parse_detail(result: CallToolResult, order_id: int) -> dict[str, Any]:
    data = read_data(result)
    if not data:
        raise ResourceNotFound()
    if not isinstance(data, dict) or data.get("id") != order_id:
        raise UnexpectedToolResponse(describe_shape(result))
    items = data.get("itens") or []
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise UnexpectedToolResponse(describe_shape(result))

    detail = _read(data, _DETAIL)
    detail["desconto"] = _read(data.get("desconto"), _DISCOUNT) or None
    detail["frete"] = _read(data.get("transporte"), {"frete": _number}).get("frete")
    detail["situacao"] = _read(data.get("situacao"), _STATUS) or None
    detail["loja"] = _read(data.get("loja"), _STORE) or None
    detail["itens"] = [_read(item, _ITEM) for item in items]
    return detail


async def get_sales_order(bling: BlingReader, order_id: int) -> dict[str, Any]:
    result = await bling.call_read_tool(DETAIL_TOOL, {"idPedidoVenda": order_id})
    return parse_detail(result, order_id)


@dataclass(frozen=True)
class SaleItem:
    """O produto é o código interno do Bling, como texto. None quando o item foi digitado sem um cadastro."""

    product: str | None
    code: str | None
    description: str | None
    quantity: Decimal | None
    value: Decimal | None


@dataclass(frozen=True)
class SaleSnapshot:
    """O que acompanhar uma venda precisa. "0" em loja ou vendedor: o Bling declarou que não há; None: não informou."""

    order: str
    number: str | None
    store: str | None
    seller: str | None
    status: str | None
    total: Decimal | None
    items: tuple[SaleItem, ...] = ()


def read_amount(value: Any) -> Decimal | None:
    """Um valor em dinheiro ou quantidade, sem o erro binário de um float."""
    if isinstance(value, bool) or not isinstance(value, int | float | Decimal):
        return None
    number = Decimal(str(value))
    return number if number.is_finite() and abs(number) < _LIMIT else None


def read_reference(source: Any) -> str | None:
    """O código de `{"id": 7}`, como texto. "0" se o Bling declarou que não há; None se não informou."""
    value = source.get("id") if isinstance(source, dict) else None
    return str(value) if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _text(value: Any, limit: int) -> str | None:
    return value.strip()[:limit] or None if isinstance(value, str) else None


def parse_snapshot(result: CallToolResult, order: str) -> SaleSnapshot:
    data = read_data(result)
    if not data:
        raise ResourceNotFound()
    items = data.get("itens") or [] if isinstance(data, dict) else None
    if (
        items is None
        or read_reference(data) != order
        or not isinstance(items, list)
        or not all(isinstance(item, dict) for item in items)
    ):
        raise UnexpectedToolResponse(describe_shape(result))
    number = data.get("numero")
    return SaleSnapshot(
        order=order,
        number=str(number) if isinstance(number, int) else _text(number, 64),
        store=read_reference(data.get("loja")),
        seller=read_reference(data.get("vendedor")),
        status=read_reference(data.get("situacao")),
        total=read_amount(data.get("total")),
        items=tuple(
            SaleItem(
                product=None if (product := read_reference(item.get("produto"))) == "0" else product,
                code=_text(item.get("codigo"), 60),
                description=_text(item.get("descricao"), 200),
                quantity=read_amount(item.get("quantidade")),
                value=read_amount(item.get("valor")),
            )
            for item in items
        ),
    )


async def read_sale(bling: BlingReader, order: str) -> SaleSnapshot:
    """O pedido para acompanhar: com vendedor e produtos, e sem quem comprou."""
    return parse_snapshot(await bling.call_read_tool(DETAIL_TOOL, {"idPedidoVenda": int(order)}), order)


def normalize_label(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    plain = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    return " ".join(plain.lower().split())


def find_sales_module(modules: list[dict[str, Any]]) -> int:
    """ID do módulo de pedidos de venda, sem supor um valor fixo."""
    ids = {
        module["id"]
        for module in modules
        if isinstance(module.get("id"), int)
        and _SALES_MODULE_LABELS & {normalize_label(module.get("nome")), normalize_label(module.get("descricao"))}
    }
    if len(ids) != 1:
        raise SalesModuleNotFound()
    return ids.pop()


def parse_statuses(result: CallToolResult) -> list[dict[str, Any]]:
    """Situações distintas citadas como origem ou destino das transições."""
    transitions = read_list(result)
    names: dict[int, str] = {}
    for transition in transitions:
        for side in ("situacaoOrigem", "situacaoDestino"):
            status = _read(transition.get(side), {"id": _whole, "nome": _words})
            if status.get("id") is not None and isinstance(status.get("nome"), str) and status["nome"]:
                names.setdefault(status["id"], status["nome"])
    if transitions and not names:
        raise UnexpectedToolResponse(describe_shape(result))
    return [{"id": status_id, "nome": names[status_id]} for status_id in sorted(names)]


async def list_sales_statuses(bling: BlingReader) -> SalesStatusCatalog:
    """Situações do módulo de pedidos de venda.

    O MCP não oferece uma ferramenta que liste as situações de um módulo; elas são
    reunidas a partir das transições. Uma situação sem transições não aparece aqui.
    """
    module_id = find_sales_module(read_list(await bling.call_read_tool(MODULES_TOOL, {})))
    transitions = await bling.call_read_tool(TRANSITIONS_TOOL, {"idModuloSistema": module_id})
    return SalesStatusCatalog(module_id=module_id, statuses=parse_statuses(transitions))
