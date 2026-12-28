"""O desenho do experimento comercial, ensaiado com uma loja inventada. Desenho em docs/LEARNING.md#experimento.

Serve para provar o método antes de existir uma venda real: quem entra em cada grupo, o que conta como oferta e como
compra, e quando a resposta honesta é "não dá para saber". Nenhum número daqui é um resultado comercial.
"""

import hashlib
import math
import random
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from statistics import fmean, variance

Z = 1.96  # 95%, com blocos bastantes para a aproximação valer
MIN_BLOCKS = 30  # por grupo
MIN_BUYS = 50  # somados os dois grupos


class Group(StrEnum):
    OFFER = "oferta"
    CONTROL = "controle"


class Verdict(StrEnum):
    FEW = "amostra_insuficiente"
    UNCLEAR = "inconclusivo"
    MORE = "mais_compras"
    FEWER = "menos_compras"


def group_of(salt: str, block: str, share: float = 0.5) -> Group:
    """Sempre o mesmo grupo para o mesmo bloco, sem guardar nada e sem ninguém escolher."""
    number = int.from_bytes(hashlib.sha256(f"{salt}\0{block}".encode()).digest()[:8])
    return Group.OFFER if number < share * 2**64 else Group.CONTROL


@dataclass(frozen=True)
class Opportunity:
    """Uma venda em que a regra serviria, nos dois grupos. `block` é a pessoa naquela semana.

    O sorteio é por bloco, e não por venda: quem viu a sugestão se lembra dela na venda seguinte, e o controle deixaria
    de ser controle.
    """

    sale: str
    block: str
    shown: bool  # o aviso apareceu para a pessoa, e não só foi decidido
    bought: bool  # Y entrou na venda depois da oportunidade
    kept: bool  # a venda foi finalizada, e Y não voltou
    margin: Decimal | None = None  # None: a loja não informou


@dataclass(frozen=True)
class Arm:
    blocks: int
    opportunities: int
    shown: int
    bought: int
    kept: int

    @property
    def rate(self) -> float | None:
        return self.kept / self.opportunities if self.opportunities else None


@dataclass(frozen=True)
class Report:
    offer: Arm
    control: Arm
    verdict: Verdict
    difference: float | None  # da média dos blocos, em pontos de proporção
    low: float | None
    high: float | None
    margin: Decimal | None  # a diferença média por oportunidade, só se toda compra mantida a informar
    repeated: int  # a mesma venda duas vezes conta uma
    leaked: int  # controle que viu a oferta: continua no controle, e aparece aqui
    simulated: bool


def analyse(salt: str, opportunities: Iterable[Opportunity], *, simulated: bool) -> Report:
    """Todo mundo é contado no grupo sorteado, tendo visto a oferta ou não.

    Contar só quem viu escolheria as vendas mais longas e as pessoas mais atentas, e chamaria isso de efeito.
    """
    seen: dict[str, Opportunity] = {}
    repeated = 0
    for one in opportunities:
        if one.sale in seen:
            repeated += 1
            if seen[one.sale] != one:
                raise ValueError("A mesma venda com dois resultados.")
        seen[one.sale] = one
    blocks: dict[Group, dict[str, list[Opportunity]]] = {group: {} for group in Group}
    for one in seen.values():
        blocks[group_of(salt, one.block)].setdefault(one.block, []).append(one)
    arms = {group: _arm(found) for group, found in blocks.items()}
    leaked = sum(one.shown for found in blocks[Group.CONTROL].values() for one in found)
    offer, control = arms[Group.OFFER], arms[Group.CONTROL]
    enough = min(offer.blocks, control.blocks) >= MIN_BLOCKS and offer.kept + control.kept >= MIN_BUYS
    if not enough:
        return Report(offer, control, Verdict.FEW, None, None, None, None, repeated, leaked, simulated)
    rates = {group: [fmean(one.kept for one in found) for found in blocks[group].values()] for group in Group}
    difference = fmean(rates[Group.OFFER]) - fmean(rates[Group.CONTROL])
    error = math.sqrt(sum(variance(found) / len(found) for found in rates.values()))
    low, high = difference - Z * error, difference + Z * error
    verdict = Verdict.MORE if low > 0 else Verdict.FEWER if high < 0 else Verdict.UNCLEAR
    return Report(offer, control, verdict, difference, low, high, _margin(blocks), repeated, leaked, simulated)


def _arm(blocks: dict[str, list[Opportunity]]) -> Arm:
    every = [one for found in blocks.values() for one in found]
    return Arm(
        len(blocks),
        len(every),
        sum(one.shown for one in every),
        sum(one.bought for one in every),
        sum(one.kept for one in every),
    )


def _margin(blocks: dict[Group, dict[str, list[Opportunity]]]) -> Decimal | None:
    means = {}
    for group, found in blocks.items():
        every = [one for each in found.values() for one in each]
        kept = [one.margin for one in every if one.kept]
        if any(margin is None for margin in kept):
            return None
        means[group] = sum(kept, Decimal(0)) / len(every)
    return means[Group.OFFER] - means[Group.CONTROL]


@dataclass(frozen=True)
class Shop:
    """Uma loja inventada. `effect` é a verdade que o método precisa encontrar, e que uma loja real não conta."""

    sellers: int = 12
    weeks: int = 12
    sales: int = 25  # oportunidades por pessoa em uma semana
    base: float = 0.10  # quem já levaria Y sem ninguém oferecer
    effect: float = 0.06
    seen: float = 0.8  # avisos que chegam a aparecer
    undone: float = 0.05  # cancelamentos e devoluções
    margin: Decimal | None = None

    @property
    def truth(self) -> float:
        """A diferença que a conta deve achar: o efeito só alcança quem viu o aviso, e parte das compras é desfeita."""
        return self.effect * self.seen * (1 - self.undone)


def simulate(shop: Shop, salt: str, seed: int) -> list[Opportunity]:
    chance = random.Random(seed)  # noqa: S311 (uma loja inventada, e não um segredo)
    made = []
    for seller in range(shop.sellers):
        habit = chance.uniform(0.7, 1.3)  # uma pessoa vende mais do que outra, com ou sem aviso
        for week in range(shop.weeks):
            block = f"pessoa-{seller}/semana-{week}"
            offered = group_of(salt, block) is Group.OFFER
            for number in range(shop.sales):
                shown = offered and chance.random() < shop.seen
                bought = chance.random() < shop.base * habit + (shop.effect if shown else 0)
                kept = bought and chance.random() >= shop.undone
                margin = shop.margin if kept else None
                made.append(Opportunity(f"{block}/venda-{number}", block, shown, bought, kept, margin))
    return made
