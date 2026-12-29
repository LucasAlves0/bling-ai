"""De pedidos a cestas: quais vendas contam, e quando a história é duvidosa demais para ensinar algo.

Uma cesta é o conjunto de produtos que ficaram com o cliente em um pedido que a regra da empresa conta como venda. Na
dúvida, a história inteira é recusada: um par errado apoiado em dados ruins parece tão bom quanto um certo.
"""

from collections import Counter
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from fractions import Fraction

from app.learning.history import PastLine, PastOrder


class Refusal(StrEnum):
    """Por que uma análise não tem resultado. É o que fica gravado e o que a tela explica."""

    NO_SOURCE = "sem_fonte"
    INCOMPLETE = "historico_incompleto"
    CHANGED = "historico_mudou"  # o mesmo pedido veio de dois jeitos
    UNCERTAIN = "historico_incerto"
    TOO_BIG = "historico_grande_demais"
    FEW = "poucas_vendas"
    UNREADABLE = "leitura_falhou"
    RULES = "regra_mudou"  # ou não se aplica às situações da conta
    CONNECTION = "conexao_mudou"
    UNIT = "unidade_mudou"
    ACCESS = "acesso_encerrado"  # quem pediu não pode mais


class Refused(Exception):
    def __init__(self, reason: Refusal) -> None:
        self.reason = reason
        super().__init__(reason.value)


@dataclass(frozen=True)
class Named:
    code: str | None
    description: str


@dataclass(frozen=True)
class Basket:
    day: date
    products: frozenset[str]


@dataclass(frozen=True)
class Baskets:
    kept: tuple[Basket, ...]
    names: dict[str, Named] = field(default_factory=dict)  # como cada produto se chamava na última venda dele
    read: int = 0  # pedidos diferentes, já dentro da unidade pedida
    left_out: dict[str, int] = field(default_factory=dict)


# Por que um pedido não virou cesta. Os de `_DOUBTS` são dúvida sobre a história, e não uma regra nossa.
NOT_A_SALE, RETURNED, LARGE = "nao_conta", "devolvido", "itens_demais"
UNKNOWN_STATUS, NAMELESS, ODD, NO_STORE = "situacao_desconhecida", "item_sem_produto", "dados_estranhos", "sem_loja"
_DOUBTS = UNKNOWN_STATUS, NAMELESS, ODD, NO_STORE


def build(  # noqa: PLR0913 (cada um muda o resultado, e nenhum tem um padrão seguro)
    orders: Iterable[PastOrder],
    *,
    start: date,
    end: date,
    included: Collection[int],
    known: Collection[int],
    stores: Collection[str] | None,
    max_items: int,
    max_doubt: Fraction,
) -> Baskets:
    """`stores` são as lojas da unidade pedida; None é a empresa toda."""
    seen: dict[str, PastOrder] = {}
    for one in orders:
        if seen.setdefault(one.order, one) != one:
            raise Refused(Refusal.CHANGED)
    kept, named, left_out = [], {}, Counter()
    read = 0
    for one in sorted(seen.values(), key=lambda order: (order.day, order.order)):  # a ordem da fonte não importa
        if stores is not None and one.store is not None and one.store not in stores:
            continue
        read += 1
        products, why = _products(one, start, end, included, known, stores, max_items)
        if why is not None:
            left_out[why] += 1
            continue
        kept.append(Basket(one.day, frozenset(line.product for line in products)))
        named |= {line.product: Named(line.code, line.description) for line in products}
    if sum(left_out[why] for why in _DOUBTS) > max_doubt * read:
        raise Refused(Refusal.UNCERTAIN)
    return Baskets(tuple(kept), named, read, dict(sorted(left_out.items())))


def _products(order: PastOrder, start, end, included, known, stores, max_items) -> tuple[list[PastLine], str | None]:
    if order.status not in known:
        return [], UNKNOWN_STATUS
    if order.status not in included:
        return [], NOT_A_SALE
    if not start <= order.day <= end:
        return [], ODD
    if stores is not None and order.store is None:
        return [], NO_STORE
    lines: dict[str, PastLine] = {}
    for line in order.lines:
        if lines.setdefault(line.line, line) != line:
            return [], ODD
    for line in lines.values():
        if line.product is None:  # não se prova que Y faltou em uma cesta com um item que não se sabe qual é
            return [], NAMELESS
        numbers = line.quantity, line.returned
        if any(number is None or not number.is_finite() or number < 0 for number in numbers) or not line.quantity:
            return [], ODD
        if line.returned > line.quantity:
            return [], ODD
    left = [line for line in lines.values() if line.quantity > line.returned]
    if not left:
        return [], RETURNED if lines else ODD
    return (left, None) if len({line.product for line in left}) <= max_items else ([], LARGE)
