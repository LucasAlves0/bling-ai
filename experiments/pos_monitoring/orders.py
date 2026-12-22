"""Leitura mínima do pedido, diferenças entre duas leituras e janela de atividade."""

import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from experiments.pos_monitoring.webhook import OrderEvent, decimal_or_none, nested_id, positive_int


class UnexpectedOrder(Exception):
    """O detalhe não tem o formato do contrato."""


@dataclass(frozen=True)
class Product:
    code: str  # como veio do Bling: zeros à esquerda fazem parte do código
    quantity: Decimal
    prices: frozenset[tuple[Decimal | None, Decimal | None]]  # (valor unitário, desconto) de cada linha


@dataclass(frozen=True)
class Snapshot:
    """O que o experimento guarda de um pedido. Cliente, endereço e observações são descartados."""

    order_id: int
    status_id: int | None
    seller_id: int | None
    store_id: int | None
    unit_id: int | None
    total: Decimal | None
    discount: tuple[Decimal | None, str | None]
    from_store_channel: bool  # tem número da loja virtual: indício de pedido importado
    products: dict[str, Product]

    def has(self, code: str) -> bool:
        return any(product.code == code for product in self.products.values())


@dataclass(frozen=True)
class Change:
    kind: str
    code: str | None = None
    before: str | None = None
    after: str | None = None


def read_order(data: Any, order_id: int) -> Snapshot:
    if not isinstance(data, dict) or data.get("id") != order_id:
        raise UnexpectedOrder()
    items = data.get("itens") or []
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise UnexpectedOrder()

    lines: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in items:
        # O ID da linha pode mudar quando o pedido é salvo de novo; o do produto, não.
        product_id, code = nested_id(item, "produto"), item.get("codigo")
        if product_id is None and not code:
            raise UnexpectedOrder()
        lines[f"id:{product_id}" if product_id else f"codigo:{code}"].append(item)

    products = {}
    for key, rows in lines.items():
        quantities = [decimal_or_none(row.get("quantidade")) for row in rows]
        if None in quantities:
            raise UnexpectedOrder()
        products[key] = Product(
            code=str(rows[0].get("codigo") or ""),
            quantity=sum(quantities, Decimal(0)),
            prices=frozenset((decimal_or_none(r.get("valor")), decimal_or_none(r.get("desconto"))) for r in rows),
        )

    store = data.get("loja")
    discount = data.get("desconto") if isinstance(data.get("desconto"), dict) else {}
    unit = discount.get("unidade")
    return Snapshot(
        order_id=order_id,
        status_id=nested_id(data, "situacao"),
        seller_id=nested_id(data, "vendedor"),
        store_id=nested_id(data, "loja"),
        unit_id=nested_id(store, "unidadeNegocio"),
        total=decimal_or_none(data.get("total")),
        discount=(decimal_or_none(discount.get("valor")), unit if isinstance(unit, str) else None),
        from_store_channel=bool(data.get("numeroLoja")),
        products=products,
    )


def reflects(snapshot: Snapshot, event: OrderEvent) -> bool:
    """O detalhe já mostra o que o evento anunciou?

    Uma troca de itens com o mesmo total escapa. A unidade de negócio também: o evento não a traz.
    """
    return (
        (event.total is None or snapshot.total == event.total)
        and (event.status_id is None or snapshot.status_id == event.status_id)
        and (snapshot.seller_id == event.seller_id or _silent(event, "vendedor", event.seller_id))
        and (snapshot.store_id == event.store_id or _silent(event, "loja", event.store_id))
    )


def _silent(event: OrderEvent, key: str, value: int | None) -> bool:
    return value is None and key not in event.unlinked


def _text(value: Any) -> str | None:
    return None if value is None else str(value)


def diff(before: Snapshot | None, after: Snapshot) -> list[Change]:
    """Diferença entre duas leituras. Não diz quantos passos houve entre elas, nem em que ordem."""
    if before is None:
        return [Change("primeira_leitura", p.code, None, str(p.quantity)) for p in after.products.values()] or [
            Change("primeira_leitura")
        ]
    changes = []
    for key, product in after.products.items():
        old = before.products.get(key)
        if old is None:
            changes.append(Change("produto_adicionado", product.code, None, str(product.quantity)))
            continue
        if old.quantity != product.quantity:
            changes.append(Change("quantidade", product.code, str(old.quantity), str(product.quantity)))
        if old.prices != product.prices:
            changes.append(Change("preco_ou_desconto", product.code))
    changes += [
        Change("produto_removido", product.code, str(product.quantity), None)
        for key, product in before.products.items()
        if key not in after.products
    ]
    if before.discount != after.discount:
        changes.append(Change("desconto_do_pedido"))
    for kind, field in (
        ("situacao", "status_id"),
        ("vendedor", "seller_id"),
        ("loja", "store_id"),
        ("unidade", "unit_id"),
    ):
        old_value, new_value = getattr(before, field), getattr(after, field)
        if old_value != new_value:
            changes.append(Change(kind, None, _text(old_value), _text(new_value)))
    return changes


def normalize(name: Any) -> str:
    if not isinstance(name, str):
        return ""
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return " ".join(plain.lower().split())


def sales_module_id(modules: Any) -> int | None:
    """Módulo de pedidos de venda, pelo nome e só se houver um único candidato."""
    labels = {"vendas", "pedidos de venda", "pedidos de vendas"}
    found = {
        module["id"]
        for module in modules
        if isinstance(module, dict)
        and positive_int(module.get("id"))
        and labels & {normalize(module.get("nome")), normalize(module.get("descricao"))}
    }
    return found.pop() if len(found) == 1 else None


def classify(
    status_name: str | None, active_names: frozenset[str], deleted: bool, idle_seconds: float, window_seconds: float
) -> str:
    """ativa | inativa | encerrada | excluida | situacao_desconhecida"""
    if deleted:
        return "excluida"
    if status_name is None:
        return "situacao_desconhecida"
    if normalize(status_name) not in active_names:
        return "encerrada"
    return "ativa" if idle_seconds < window_seconds else "inativa"
