"""Que produtos saem juntos mais do que se esperaria sem relação entre eles. As fórmulas estão em docs/LEARNING.md.

Só frações exatas: arredondar é da tela. O resultado não depende da ordem das cestas nem dos itens.

Nada aqui diz que uma peça serve em outra, que uma venda causou a outra ou que o par dá lucro.
"""

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from fractions import Fraction
from itertools import combinations
from typing import Self

from app.learning.baskets import Basket, Refusal, Refused

MAX_COMBINATIONS = 2_000_000  # pares contados em uma análise, somadas as cestas


@dataclass(frozen=True)
class Criteria:
    """Números de piloto, escolhidos para dados inventados. Os da loja são uma decisão do proprietário."""

    days: int = 180
    confirm_share: Fraction = Fraction(1, 4)  # o fim da janela, que não participa da descoberta
    min_baskets: int = 200
    min_together: int = 10
    min_confidence: Fraction = Fraction(1, 10)
    min_lift: Fraction = Fraction(3, 2)
    min_weeks: int = 4  # semanas diferentes com o par: uma promoção de uma semana não é um hábito
    fresh_days: int = 45  # um produto que parou de vender não é sugerido
    max_items: int = 30
    max_doubt: Fraction = Fraction(1, 20)
    max_orders: int = 100_000
    max_pairs: int = 200

    def stored(self) -> dict[str, int | str]:
        return {name: value if isinstance(value, int) else str(value) for name, value in vars(self).items()}

    @classmethod
    def read(cls, stored: dict[str, int | str]) -> Self:
        """Os de quando a análise foi pedida: mudar o padrão não muda o que já espera."""
        return cls(**{name: value if isinstance(value, int) else Fraction(value) for name, value in stored.items()})


@dataclass(frozen=True)
class Counts:
    """Cestas: todas, com A, com B e com os dois."""

    baskets: int
    trigger: int
    offer: int
    together: int

    @property
    def support(self) -> Fraction:
        """Em que parte das cestas os dois aparecem."""
        return Fraction(self.together, self.baskets) if self.baskets else Fraction(0)

    @property
    def confidence(self) -> Fraction | None:
        """Das cestas com A, em que parte B também está. Sem A, não existe."""
        return Fraction(self.together, self.trigger) if self.trigger else None

    @property
    def popularity(self) -> Fraction | None:
        """Em que parte de todas as cestas B está, com ou sem A."""
        return Fraction(self.offer, self.baskets) if self.baskets else None

    @property
    def lift(self) -> Fraction | None:
        """Quantas vezes B é mais comum com A do que em geral. 1 é o acaso."""
        if not (self.trigger and self.offer):
            return None
        return Fraction(self.together * self.baskets, self.trigger * self.offer)


@dataclass(frozen=True)
class Pair:
    """A → B: quem leva `trigger` costuma levar também `offer`."""

    trigger: str
    offer: str
    found: Counts  # no começo da janela, onde o par foi descoberto
    later: Counts  # no fim dela, só para conferir se ele continua
    weeks: int


def split(start: date, end: date, criteria: Criteria) -> date:
    """O último dia da descoberta. O que vem depois só confere: escolher e medir nos mesmos dias seria um vazamento."""
    days = (end - start).days + 1
    return end - timedelta(days=int(days * criteria.confirm_share))


def discover(baskets: Sequence[Basket], start: date, end: date, criteria: Criteria) -> tuple[list[Pair], int]:
    """Os pares de maior lift, até `max_pairs`, e quantos passaram dos mínimos."""
    cut = split(start, end, criteria)
    early, late = [one for one in baskets if one.day <= cut], [one for one in baskets if one.day > cut]
    if len(early) < criteria.min_baskets:
        raise Refused(Refusal.FEW)
    last: dict[str, date] = {}
    for one in baskets:
        for product in one.products:
            last[product] = max(last.get(product, one.day), one.day)
    alone = _alone(early)
    fresh = end - timedelta(days=criteria.fresh_days)
    # Um par nunca é mais comum do que o menos comum dos dois: o resto nem precisa ser combinado.
    worth = {product for product, times in alone.items() if times >= criteria.min_together and last[product] >= fresh}
    together, weeks = Counter(), {}
    left = MAX_COMBINATIONS
    for one in early:
        products = sorted(one.products & worth)
        left -= len(products) * (len(products) - 1) // 2
        if left < 0:
            raise Refused(Refusal.TOO_BIG)
        for pair in combinations(products, 2):
            together[pair] += 1
            weeks.setdefault(pair, set()).add((one.day - start).days // 7)
    found = []
    for (one, other), times in together.items():
        if times < criteria.min_together or len(weeks[one, other]) < criteria.min_weeks:
            continue
        for trigger, offer in ((one, other), (other, one)):
            counts = Counts(len(early), alone[trigger], alone[offer], times)
            if counts.confidence >= criteria.min_confidence and counts.lift >= criteria.min_lift:
                found.append((trigger, offer, counts, len(weeks[one, other])))
    found.sort(key=lambda one: (-one[2].lift, -one[2].confidence, -one[2].together, one[0], one[1]))
    chosen, later = found[: criteria.max_pairs], _alone(late)
    both = Counter()
    wanted = {frozenset(one[:2]) for one in chosen}
    for one in late:
        both.update(pair for pair in wanted if pair <= one.products)
    pairs = [
        Pair(a, b, counts, Counts(len(late), later[a], later[b], both[frozenset((a, b))]), seen)
        for a, b, counts, seen in chosen
    ]
    return pairs, len(found)


def _alone(baskets: Sequence[Basket]) -> Counter[str]:
    return Counter(product for one in baskets for product in one.products)
