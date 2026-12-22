"""Total de vendas de um período, com os critérios confirmados pela empresa em 22/12/2026.

Entram só os pedidos na situação "Atendido", pela data do pedido, somando o campo `total`
do Bling, com todas as lojas juntas. Pedidos em qualquer outra situação, como cancelados e
em devolução, ficam fora.
"""

from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from app.sales_orders import normalize_label

INCLUDED_STATUS = "Atendido"
# Um pedido a partir de R$ 1 trilhão é dado corrompido e excederia a precisão do arredondamento.
_AMOUNT_LIMIT = 10**12


class IncludedStatusNotFound(Exception):
    """O catálogo da conta não tem a situação usada no total."""


class InvalidOrder(Exception):
    """Falta em um pedido um dado necessário para aplicar os critérios."""


def included_status_ids(statuses: list[dict[str, Any]]) -> frozenset[int]:
    """IDs da situação incluída, pelo nome no catálogo da conta e não por um valor fixo."""
    ids = frozenset(s["id"] for s in statuses if normalize_label(s["nome"]) == normalize_label(INCLUDED_STATUS))
    if not ids:
        raise IncludedStatusNotFound()
    return ids


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


class TotalAccumulator:
    """Aplica os critérios página a página. Um pedido repetido entre páginas conta uma vez."""

    def __init__(self, start: date, end: date, status_ids: frozenset[int]) -> None:
        self._start, self._end, self._status_ids = start, end, status_ids
        self._seen: set[int] = set()
        self._sum = Decimal(0)
        self.count = 0

    @property
    def orders_read(self) -> int:
        return len(self._seen)

    @property
    def amount(self) -> Decimal:
        return self._sum.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    def add_page(self, orders: list[dict[str, Any]]) -> int:
        """Soma a página e devolve quantos pedidos eram novos. Uma página inválida não é somada."""
        new: dict[int, Decimal | None] = {}
        for order in orders:
            order_id = order.get("id")
            if not _is_int(order_id):
                raise InvalidOrder()
            if order_id not in self._seen:
                new[order_id] = self._included_amount(order)
        self._seen.update(new)
        amounts = [amount for amount in new.values() if amount is not None]
        self.count += len(amounts)
        self._sum += sum(amounts, Decimal(0))
        return len(new)

    def _included_amount(self, order: dict[str, Any]) -> Decimal | None:
        """Valor do pedido, ou None se os critérios o deixam fora."""
        status = order.get("situacao")
        status_id = status.get("id") if isinstance(status, dict) else None
        if not _is_int(status_id):
            raise InvalidOrder()
        if status_id not in self._status_ids:
            return None
        try:
            day = date.fromisoformat(order.get("data"))
        except (TypeError, ValueError):
            raise InvalidOrder() from None
        if not self._start <= day <= self._end:
            return None
        total = order.get("total")
        if isinstance(total, bool) or not isinstance(total, (int, float)):
            raise InvalidOrder()
        # A comparação também recusa NaN e infinito e, ao contrário de math.isfinite, não converte
        # o inteiro para float, o que falharia com números gigantes.
        if not -_AMOUNT_LIMIT < total < _AMOUNT_LIMIT:
            raise InvalidOrder()
        # str() preserva o valor escrito no JSON; Decimal(float) traria o erro binário.
        return Decimal(str(total))
