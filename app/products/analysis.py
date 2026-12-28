"""As contas sobre itens vendidos. Só regras, sem banco nem rede, e nenhuma delas recomenda comprar.

O que não se sabe continua sem saber: um valor que falta não é zero, e um período incompleto não dá diferença, alta,
queda, média nem cobertura. Tudo é `Decimal`, arredondado só para mostrar.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum

from app.products.sold import Period, Sold

CENT = Decimal("0.01")


class Metric(StrEnum):
    QUANTITY = "quantidade"
    AMOUNT = "valor"


class Unknown(Exception):
    """A conta pedida não pode ser feita com o que se tem. `str()` diz por quê, para a pessoa."""


@dataclass(frozen=True)
class Ranked:
    products: tuple[Sold, ...]
    tied: bool  # o último da lista empata com quem ficou de fora: a escolha entre eles é só de ordem


@dataclass(frozen=True)
class Change:
    product: Sold  # como estava no período mais novo em que apareceu
    before: Decimal
    after: Decimal

    @property
    def difference(self) -> Decimal:
        return self.after - self.before

    @property
    def percent(self) -> Decimal | None:
        """None se antes era zero: não existe percentual sobre zero."""
        if self.before <= 0:
            return None
        return (self.difference / self.before * 100).quantize(Decimal("0.1"), ROUND_HALF_UP)


def measure(product: Sold | None, metric: Metric) -> Decimal:
    """Quanto vendeu em um período **inteiro**. Fora da lista, não vendeu."""
    if product is None:
        return Decimal(0)
    found = product.quantity if metric is Metric.QUANTITY else product.amount
    if found is None:
        raise Unknown(f"Há vendas de “{product.description}” sem o valor do item.")
    return found


def rank(period: Period, metric: Metric, top: int, among: Iterable[str] | None = None) -> Ranked:
    """Os mais vendidos. Empates saem pelo código e pela identidade, sempre na mesma ordem."""
    chosen = None if among is None else set(among)
    found = [one for key, one in period.products.items() if chosen is None or key in chosen]
    ordered = sorted(found, key=lambda one: (-measure(one, metric), one.code or "~", one.product_id))
    tied = len(ordered) > top and measure(ordered[top - 1], metric) == measure(ordered[top], metric)
    return Ranked(tuple(ordered[:top]), tied)


def _whole(*periods: Period) -> None:
    for one in periods:
        if one.gap:
            raise Unknown(f"{one.gap} Sem o período inteiro, a conta seria um palpite.")


def changes(
    after: Period, before: Period, metric: Metric, among: Sequence[str] | None = None, *, daily: bool = False
) -> tuple[Change, ...]:
    """Quanto cada produto mudou. O conjunto é o pedido ou, sem um, todos os que venderam em algum dos dois.

    Períodos de durações diferentes só se comparam pela média por dia, e só se a pessoa pediu.
    """
    _whole(after, before)
    if after.days != before.days and not daily:
        raise Unknown(f"Os períodos têm {after.days} e {before.days} dias.")
    keys = list(dict.fromkeys(among)) if among is not None else [*dict.fromkeys([*after.products, *before.products])]
    found = []
    for key in keys:
        product = after.of(key) or before.of(key)
        if product is None:
            continue  # não vendeu em nenhum dos dois: quem pergunta diz isso à parte
        old, new = measure(before.of(key), metric), measure(after.of(key), metric)
        found.append(Change(product, old / before.days if daily else old, new / after.days if daily else new))
    return tuple(found)


def extreme(found: Sequence[Change], *, fall: bool) -> tuple[Change, ...]:
    """Quem mais caiu ou mais subiu, em diferença. Vários, se empataram; nenhum, se ninguém caiu ou subiu."""
    moved = [one for one in found if (one.difference < 0 if fall else one.difference > 0)]
    if not moved:
        return ()
    most = (min if fall else max)(one.difference for one in moved)
    return tuple(one for one in moved if one.difference == most)


def daily(period: Period, product_id: str, metric: Metric) -> Decimal:
    """A média por dia do calendário, contando os dias sem venda. A loja fechada também conta: ninguém disse quando."""
    _whole(period)
    return measure(period.of(product_id), metric) / period.days


class Lasts(StrEnum):
    YES = "da"
    NO = "nao_da"


@dataclass(frozen=True)
class Coverage:
    available: Decimal
    per_day: Decimal
    horizon: int
    verdict: Lasts

    @property
    def needed(self) -> Decimal:
        return self.per_day * self.horizon

    @property
    def days(self) -> int:
        """Quantos dias inteiros o saldo dura no ritmo do período."""
        return max(0, int(self.available / self.per_day)) if self.per_day else 0


def coverage(available: Decimal | None, period: Period, product_id: str, horizon: int) -> Coverage:
    """Se o saldo dura o prazo pedido, no ritmo do período pedido. Não prevê a demanda e não sugere comprar."""
    if available is None:
        raise Unknown("O saldo disponível não é conhecido por inteiro.")
    sold = measure(period.of(product_id), Metric.QUANTITY)
    per_day = daily(period, product_id, Metric.QUANTITY)
    if sold == 0:
        raise Unknown("Não houve venda no período usado, então não há um ritmo para calcular.")
    enough = available * period.days >= sold * horizon  # sem dividir: uma dízima não decide se dá
    return Coverage(available, per_day, horizon, Lasts.YES if enough else Lasts.NO)


def shown(number: Decimal) -> str:
    """Uma quantidade para a tela: sem zeros sobrando, até duas casas, com a vírgula."""
    rounded = number.quantize(CENT, ROUND_HALF_UP)
    return f"{rounded.normalize():f}".replace(".", ",") if rounded else "0"
