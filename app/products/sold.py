"""Os itens vendidos em um período: o que uma fonte precisa provar, e a leitura que soma sem supor nada.

Nenhuma fonte de verdade existe. A lista de pedidos do Bling não traz os itens, lê-los um a um gastaria uma consulta por
pedido, e nenhum relatório de produtos teve o contrato lido em uma conta real (DT-49). As vendas acompanhadas pelos
avisos (app/pos) também não servem: só cobrem o tempo em que o Teseu estava ligado, e um item pode mudar depois.
Sem fonte, a análise responde que não está disponível.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Protocol

from app.access.permissions import Permission
from app.bling_mcp import BlingReading
from app.business_rules.policy import resolve
from app.business_rules.versions import RulesVersion
from app.sales_service import (
    Company,
    Failure,
    QueryFailed,
    bling_errors,
    does_not_apply,
    fetch_statuses,
    only_valid_period,
)

RULE_CHANGED = "A regra da empresa mudou durante a análise. Faça a pergunta de novo."
MAX_PAGES = 50  # de cada período. Passar disso é um resultado incompleto, e nunca um corte em silêncio


@dataclass(frozen=True)
class Line:
    """Um item de um pedido. `product_id` é a identidade; o código é texto, e dois produtos podem ter o mesmo."""

    order_id: str
    line_id: str
    day: date
    status_id: int
    product_id: str | None
    code: str | None
    description: str
    quantity: Decimal
    amount: Decimal | None  # o valor do item na venda. None é "não informou", e não zero


@dataclass(frozen=True)
class SoldPage:
    lines: tuple[Line, ...]
    more: bool


class SoldSource(Protocol):
    """Toda leitura passa por `bling`, que confere a vez, a permissão e a conexão antes de cada chamada."""

    name: str
    simulated: bool

    async def sold(self, bling: BlingReading, start: date, end: date, page: int) -> SoldPage: ...


@dataclass(frozen=True)
class Sold:
    """Um produto no período. `amount` é None se algum item dele veio sem valor."""

    product_id: str
    code: str | None
    description: str
    quantity: Decimal
    amount: Decimal | None


@dataclass(frozen=True)
class Period:
    """O que foi vendido em um período, pela regra da empresa. `gap` diz por que os números não valem por ele todo."""

    start: date
    end: date
    products: dict[str, Sold] = field(default_factory=dict)
    gap: str | None = None
    pages: int = 0
    lines: int = 0  # as que a regra conta

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1

    def of(self, product_id: str) -> Sold | None:
        """None em um período inteiro quer dizer que não vendeu; em um incompleto, que não se sabe."""
        return self.products.get(product_id)


async def sold_of(
    use: Company,
    source: SoldSource,
    spans: tuple[tuple[date, date], ...],
    spend: Callable[[], Awaitable[None]] | None = None,
    planned: RulesVersion | None = None,
) -> tuple[tuple[Period, ...], RulesVersion]:
    """Os períodos pela regra em vigor, só para quem vê o faturamento da empresa toda (DT-45).

    `planned` é a versão que escolheu os períodos e a medida. Se ela já não for a que vale, nada é lido: a conta seria
    de uma regra, e a pergunta, de outra.
    """
    for span in spans:
        only_valid_period(*span)
    await use.require(Permission.VIEW_REVENUE)
    rules = await use.rules()
    if planned is not None and planned.id != rules.id:
        raise QueryFailed(Failure.UNAVAILABLE, RULE_CHANGED)

    async def read(bling: BlingReading) -> tuple[Period, ...]:
        with bling_errors("A análise de produtos vendidos"):
            return await read_sold(bling, source, spans, rules, spend)

    found = await use.run(Permission.VIEW_REVENUE, read)
    if (await use.rules()).id != rules.id:
        raise QueryFailed(Failure.UNAVAILABLE, RULE_CHANGED)
    return found, rules


async def read_sold(
    bling: BlingReading,
    source: SoldSource,
    spans: tuple[tuple[date, date], ...],
    rules: RulesVersion,
    spend: Callable[[], Awaitable[None]] | None = None,
) -> tuple[Period, ...]:
    """Lê cada período uma vez, com a mesma regra. `spend` é chamado antes de cada página e pode recusar."""
    catalog = await fetch_statuses(bling)
    found = resolve(rules.policy, catalog.statuses)
    for problem in found.blocking:
        raise does_not_apply(problem, "a análise depende dela")
    known = frozenset(status["id"] for status in catalog.statuses)
    read: dict[tuple[date, date], Period] = {}
    for span in spans:
        if span not in read:
            read[span] = await _read_one(bling, source, span, found.included, known, spend)
    return tuple(read[span] for span in spans)


async def _read_one(bling, source, span, included, known, spend) -> Period:
    seen: dict[tuple[str, str], Line] = {}
    gap = None
    number = 0
    for number in range(1, MAX_PAGES + 1):  # noqa: B007 (o número da última página é usado depois)
        if spend is not None:
            await spend()
        try:
            page = await source.sold(bling, *span, number)
        except QueryFailed as exc:
            if number == 1:
                raise
            gap = f"A página {number} dos itens vendidos falhou. {exc.shown}"
            break
        fresh = 0
        for line in page.lines:
            key = line.order_id, line.line_id
            if key in seen:
                if seen[key] != line:  # a lista andou, e o pedido mudou no meio
                    gap = "Um pedido mudou enquanto os itens eram lidos."
                continue
            seen[key], fresh = line, fresh + 1
        if gap or not page.more:
            break
        if not fresh:
            gap = "A fonte indicou mais itens, mas a página não trouxe nenhum novo."
            break
    else:
        gap = f"O período passa do limite de {MAX_PAGES} páginas de itens. Escolha um intervalo menor."
    products, counted, problem = _summed(seen.values(), span, included, known)
    return Period(*span, products, gap or problem, number, counted)


def _summed(lines, span, included, known) -> tuple[dict[str, Sold], int, str | None]:
    products: dict[str, Sold] = {}
    counted, odd, nameless, unknown = 0, 0, 0, 0
    for one in lines:
        numbers = [one.quantity, *([one.amount] if one.amount is not None else [])]
        if not (span[0] <= one.day <= span[1]) or not all(n.is_finite() for n in numbers) or one.quantity <= 0:
            odd += 1
            continue
        if one.status_id not in known:
            unknown += 1
            continue
        if one.status_id not in included:
            continue
        counted += 1
        if one.product_id is None:
            nameless += 1
            continue
        before = products.get(one.product_id)
        products[one.product_id] = Sold(
            one.product_id,
            one.code,
            one.description,
            one.quantity + (before.quantity if before else 0),
            _plus(before.amount if before else Decimal(0), one.amount),
        )
    said = [
        f"{amount} {'item' if amount == 1 else 'itens'} {why}"
        for amount, why in (
            (odd, "com data ou quantidade que não se entende"),
            (unknown, "em uma situação que a conta não lista"),
            (nameless, "sem um produto do cadastro"),
        )
        if amount
    ]
    return products, counted, f"Ficaram de fora {', '.join(said)}." if said else None


def _plus(before: Decimal | None, more: Decimal | None) -> Decimal | None:
    return None if before is None or more is None else before + more
