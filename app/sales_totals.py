"""A soma de um período: quais pedidos entram, uma vez cada, e quanto valem.

As situações incluídas vêm da regra da empresa (app/business_rules). Um pedido em qualquer outra, como os cancelados e
em devolução na regra inicial, fica fora. Vale a data do pedido e o campo `total` do Bling, com todas as lojas juntas.
"""

from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

# Um pedido a partir de R$ 1 trilhão é dado corrompido e excederia a precisão do arredondamento.
_AMOUNT_LIMIT = 10**12


class InvalidOrder(Exception):
    """Falta em um pedido um dado necessário para aplicar os critérios."""


class OrderChanged(Exception):
    """O mesmo pedido veio duas vezes com dados diferentes: a venda mudou no meio da soma."""


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _status_id(order: dict[str, Any]) -> Any:
    status = order.get("situacao")
    return status.get("id") if isinstance(status, dict) else None


class TotalAccumulator:
    """Aplica os critérios página a página. Um pedido repetido entre páginas conta uma vez."""

    def __init__(
        self, start: date, end: date, status_ids: frozenset[int], known_ids: frozenset[int] | None = None
    ) -> None:
        self._start, self._end, self._status_ids, self._known_ids = start, end, status_ids, known_ids
        self._seen: dict[int, tuple[Any, ...]] = {}
        self._sum = Decimal(0)
        self.count = 0
        self.unknown = 0  # em situações que o catálogo da conta não lista: ficam fora, e quem lê precisa saber

    @property
    def orders_read(self) -> int:
        return len(self._seen)

    @property
    def amount(self) -> Decimal:
        return self._sum.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    def add_page(self, orders: list[dict[str, Any]]) -> int:
        """Soma a página e devolve quantos pedidos eram novos. Uma página inválida não é somada."""
        new: dict[int, Decimal | None] = {}
        read: dict[int, tuple[Any, ...]] = {}
        for order in orders:
            order_id = order.get("id")
            if not _is_int(order_id):
                raise InvalidOrder()
            facts = (_status_id(order), order.get("data"), order.get("total"))
            if (before := self._seen.get(order_id) or read.get(order_id)) is None:
                new[order_id], read[order_id] = self._included_amount(order), facts
            elif before != facts:
                raise OrderChanged()
        self._seen.update(read)
        if self._known_ids is not None:
            self.unknown += sum(facts[0] not in self._known_ids for facts in read.values())
        amounts = [amount for amount in new.values() if amount is not None]
        self.count += len(amounts)
        self._sum += sum(amounts, Decimal(0))
        return len(new)

    def _included_amount(self, order: dict[str, Any]) -> Decimal | None:
        """Valor do pedido, ou None se os critérios o deixam fora."""
        status_id = _status_id(order)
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
