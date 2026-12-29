"""Faz o que o plano manda e escreve a resposta. O modelo já saiu de cena: nada daqui volta para ele.

Os passos são sempre os mesmos, na mesma ordem, e cada leitura confere de novo a pessoa, a conexão e a aprovação do
assistente. Um número só aparece com o período inteiro lido; sem ele, a resposta diz o que faltou.
"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any
from uuid import UUID

from app.access.links import DepositScope
from app.access.permissions import Permission
from app.assistant import guidance
from app.assistant.meaning import CHANGES, Operation
from app.assistant.phrases import brl, period
from app.assistant.planning import QUESTIONS, STOCKED, Plan, Waits
from app.assistant.proof import Witness
from app.bling_mcp import BlingReading
from app.business_rules.versions import RulesVersion
from app.products.analysis import (
    Change,
    Lasts,
    Metric,
    Ranked,
    Unknown,
    changes,
    coverage,
    daily,
    extreme,
    measure,
    rank,
    shown,
)
from app.products.service import Stocked, StockState, named_products, stock_of
from app.products.sold import Period, SoldSource, sold_of
from app.products.source import Product, ProductSource, SearchBy
from app.sales_service import Failure, QueryFailed, bling_errors

MAX_READS = 60  # páginas de itens vendidos em uma pergunta, somados os períodos
SECONDS = 25.0  # o plano inteiro. A resposta tem 60, e o modelo já usou até 30
SHOWN = 20

STATES = {
    StockState.UNKNOWN: "Não informado pelo Bling",
    StockState.PARTIAL: "Incompleto: falta o saldo de algum depósito",
    StockState.NO_DEPOSIT: "Nenhum depósito ligado",
    StockState.FAILED: "Não foi possível consultar",
}


class Stop(Exception):
    """O plano não pode seguir. O texto é da aplicação; `waits` diz se a pessoa pode completar."""

    def __init__(self, text: str, waits: Waits | None = None) -> None:
        self.text, self.waits = text, waits
        super().__init__(text)


@dataclass
class Found:
    """O que os passos leram e calcularam."""

    span: Period | None = None
    base: Period | None = None
    rules: RulesVersion | None = None
    asked: tuple[str, ...] = ()  # os produtos ditos, conferidos no cadastro
    names: dict[str, tuple[str | None, str]] = field(default_factory=dict)  # código e descrição, por identidade
    ranked: Ranked | None = None
    changed: tuple[Change, ...] = ()
    winners: dict[Operation, tuple[Change, ...]] = field(default_factory=dict)
    why: str | None = None  # por que a comparação não foi feita
    targets: tuple[str, ...] = ()  # de quem o estoque, a duração e a utilidade falam
    stock: Stocked | None = None
    looked: DepositScope | None = None  # o alcance com que o cadastro foi lido

    @property
    def rows(self) -> tuple[str, ...]:
        """Os produtos que a resposta mostra, na ordem dela. É a lista que a próxima pergunta pode citar."""
        if self.ranked:
            return tuple(one.product_id for one in self.ranked.products)
        if self.changed:
            return tuple(one.product.product_id for one in self.changed)[:SHOWN]
        return self.asked

    @property
    def focus(self) -> str | None:
        return self.targets[0] if len(self.targets) == 1 else None

    @property
    def scope(self) -> DepositScope | None:
        return self.stock.scope if self.stock else self.looked

    def name(self, product: str) -> str:
        code, description = self.names[product]
        return f"{description} (código {code})" if code else description


@dataclass(frozen=True)
class Sources:
    products: ProductSource | None
    sold: SoldSource | None
    scope: Callable[[], Awaitable[DepositScope]]  # os depósitos ao alcance, lidos de novo a cada pergunta
    unit: UUID | None = None
    rules: RulesVersion | None = None  # a versão com que o plano foi montado: as vendas são somadas por ela, ou não são


async def carry_out(plan: Plan, seen: Witness, sources: Sources) -> Found:
    try:
        async with asyncio.timeout(SECONDS):
            return await _steps(plan, seen, sources)
    except TimeoutError:
        raise QueryFailed(
            Failure.UNAVAILABLE, "A análise demorou demais e foi interrompida. Escolha um período menor."
        ) from None


async def _steps(plan: Plan, seen: Witness, sources: Sources) -> Found:
    found = Found()
    if plan.restricted:
        await _identify(plan, seen, sources, found)
    if plan.reads_sales:
        await _read_sales(plan, seen, sources, found)
        _calculate(plan, found)
    found.targets = found.targets or found.asked
    if {*plan.operations} & STOCKED and found.targets:

        async def read(bling: BlingReading) -> Stocked:
            return await stock_of(bling, sources.products, sources.scope, found.targets, sources.unit)

        found.stock = await seen.run(Permission.VIEW_STOCK, read)
    return found


async def _identify(plan: Plan, seen: Witness, sources: Sources, found: Found) -> None:
    """Os produtos ditos, sempre conferidos no cadastro de agora. O código e o nome saem de lá, e não da conversa."""
    source = sources.products

    async def by_code(bling: BlingReading) -> list[Product]:
        chosen = []
        by, texts = (plan.search[0], (plan.search[1],)) if plan.search else (SearchBy.CODE, plan.codes)
        for text in texts:
            with bling_errors("A consulta de produtos"):
                page = await source.search(bling, by, text, 1, 10)
            same = [one for one in page.products if by is not SearchBy.CODE or one.code == text]
            if len(same) > 1 or (same and page.more and by is not SearchBy.CODE):
                raise Stop(f"Há mais de um produto para “{text}”, e não sei qual deles é. Informe outro código.")
            if not same:
                raise Stop(f"Não encontrei nenhum produto para “{text}”.")
            chosen += same
        return chosen

    async def by_id(bling: BlingReading) -> list[Product]:
        known = await named_products(bling, source, plan.products)
        if gone := len(plan.products) - len(known):
            raise Stop(
                f"{'Um produto' if gone == 1 else f'{gone} produtos'} da lista anterior não "
                f"{'está' if gone == 1 else 'estão'} mais no cadastro. Refaça a lista ou informe o código."
            )
        return [known[one] for one in plan.products]

    found.looked = await sources.scope()
    chosen = await seen.run(Permission.VIEW_STOCK, by_id if plan.products else by_code)
    if len({one.id for one in chosen}) != len(chosen):
        raise Stop("Dois dos códigos são do mesmo produto. " + QUESTIONS[Waits.PRODUCT])
    found.asked = tuple(one.id for one in chosen)
    found.names |= {one.id: (one.code, one.description) for one in chosen}


async def _read_sales(plan: Plan, seen: Witness, sources: Sources, found: Found) -> None:
    left = MAX_READS

    async def spend() -> None:
        nonlocal left
        left -= 1
        if left < 0:
            raise QueryFailed(Failure.UNAVAILABLE, "A análise leria páginas demais. Escolha um período menor.")

    read, found.rules = await sold_of(seen, sources.sold, plan.spans, spend, sources.rules)
    found.span, found.base = (*read, None)[:2]
    for one in read:
        for key, product in one.products.items():
            found.names.setdefault(key, (product.code, product.description))


def _calculate(plan: Plan, found: Found) -> None:
    does, among = {*plan.operations}, found.asked if plan.restricted else None
    if Operation.RANK in does:
        try:
            found.ranked = rank(found.span, plan.metric, plan.top, among)
        except Unknown as exc:
            raise Stop(f"{exc} Peça a lista por quantidade.") from None
        found.targets = found.rows
        if plan.pick:
            at = len(found.targets) if plan.pick == -1 else plan.pick
            found.targets = found.targets[at - 1 : at] if at else ()
        among = found.rows
    if does & CHANGES:
        try:
            found.changed = changes(found.span, found.base, plan.metric, among, daily=plan.daily)
        except Unknown as exc:
            found.why, found.targets = str(exc), found.asked if Operation.COMPARE in does else ()
            return
        found.winners = {
            one: extreme(found.changed, fall=one is Operation.DROP)
            for one in (Operation.RISE, Operation.DROP)
            if one in does
        }
        if found.winners:
            found.targets = tuple(
                dict.fromkeys(one.product.product_id for each in found.winners.values() for one in each)
            )[:SHOWN]
        way = Operation.DROP in does or Operation.RISE not in does
        found.changed = tuple(
            sorted(found.changed, key=lambda one: (one.difference if way else -one.difference, one.product.product_id))
        ) if among is None else found.changed  # fmt: skip


# --- a resposta ------------------------------------------------------------------------------------


def _said(number: Decimal, metric: Metric) -> str:
    return brl(number) if metric is Metric.AMOUNT else shown(number)


def _units(number: Decimal) -> str:
    return f"{shown(number)} {'unidade' if number == 1 else 'unidades'}"


def describe(plan: Plan, found: Found) -> tuple[str, dict[str, Any] | None, list[str]]:
    """O texto, a tabela e os avisos. O texto basta sozinho: a tabela não fica guardada na conversa."""
    text: list[str] = []
    warnings = [
        f"{period(one.start, one.end).capitalize()}: {one.gap}" for one in (found.span, found.base) if one and one.gap
    ]
    does = {*plan.operations}
    if Operation.RANK in does:
        text.append(_ranking(plan, found))
        if found.ranked.tied:
            warnings.append("Há empate com produtos que ficaram fora da lista. A ordem entre eles é pelo código.")
    if does & CHANGES:
        text.append(_changes(plan, found))
    if Operation.SOLD in does or (Operation.AVERAGE in does and not does & CHANGES):
        text += [_sold(plan, found, one) for one in found.asked or found.targets]
    if does & STOCKED and not found.targets:
        text.append("Sem um produto apontado pela conta, não consultei o estoque.")
    for one in found.targets if does & STOCKED else ():
        text.append(_stock(plan, found, one))
    if Operation.PURPOSE in does:
        text += _purposes(found)
    return "\n".join(text), _table(plan, found), warnings


def _ranking(plan: Plan, found: Found) -> str:
    when = period(found.span.start, found.span.end)
    listed = found.ranked.products
    by = "por quantidade" if plan.metric is Metric.QUANTITY else "por valor"
    partial = "Lista parcial: faltam vendas do período. " if found.span.gap else ""
    if not listed:
        return f"{partial}Não encontrei itens vendidos {when}."
    title = "O mais vendido" if len(listed) == 1 else f"Os {len(listed)} mais vendidos"
    lines = [
        f"{number}. {found.name(one.product_id)}: "
        + (brl(one.amount) if plan.metric is Metric.AMOUNT else _units(one.quantity))
        for number, one in enumerate(listed, 1)
    ]
    return "\n".join([f"{partial}{title} {when}, {by}:", *lines])


def _changes(plan: Plan, found: Found) -> str:
    if found.why:
        return f"Não fiz a comparação. {found.why}"
    before, after = _short(found.base), _short(found.span)
    each = " por dia" if plan.daily else ""
    if not found.changed:
        return f"Nenhum desses produtos vendeu nos dois períodos: {before} e {after}."
    lines = []
    for operation, winners in found.winners.items():
        fall = operation is Operation.DROP
        if not winners:
            lines.append(f"Nenhum produto {'caiu' if fall else 'subiu'}: comparei {before} com {after}.")
            continue
        start = f"A maior {'queda' if fall else 'alta'} foi de" if len(winners) == 1 else "Empataram com a maior " + (
            "queda" if fall else "alta"
        )  # fmt: skip
        named = "; ".join(f"{found.name(one.product.product_id)}: {_moved(one, plan)}{each}" for one in winners[:5])
        more = f"; e mais {len(winners) - 5}" if len(winners) > 5 else ""
        lines.append(f"{start} {named}{more}. Comparei {before} com {after}.")
    if not found.winners:
        lines = [f"Comparei {before} com {after}:"]
        lines += [f"{found.name(one.product.product_id)}: {_moved(one, plan)}{each}." for one in found.changed[:SHOWN]]
    still = [one for one in found.asked if one not in {each.product.product_id for each in found.changed}]
    lines += [f"{found.name(one)}: não vendeu em nenhum dos dois períodos." for one in still]
    return "\n".join(lines)


def _moved(one: Change, plan: Plan) -> str:
    said = f"de {_said(one.before, plan.metric)} para {_said(one.after, plan.metric)}"
    return f"{said} ({_percent(one)})" if one.percent is not None else said


def _percent(one: Change) -> str:
    return f"{one.percent:+}%".replace(".", ",")


def _sold(plan: Plan, found: Found, product: str) -> str:
    when, one = period(found.span.start, found.span.end), found.span.of(product)
    if found.span.gap:
        known = f"ao menos {_units(one.quantity)}" if one else "nada"
        return f"{found.name(product)}: contei {known} {when}, e faltam vendas do período. Não use como total."
    if one is None:
        return f"{found.name(product)}: não vendeu {when}."
    amount = f", somando {brl(one.amount)}" if one.amount is not None else ", com o valor de algum item sem informação"
    text = f"{found.name(product)}: {_units(one.quantity)} {when}{amount}."
    if Operation.AVERAGE in plan.operations:
        text += f" Média de {shown(daily(found.span, product, Metric.QUANTITY))} por dia, contando todos os dias."
    return text


def _stock(plan: Plan, found: Found, product: str) -> str:
    stock = found.stock.stock[product]
    if stock.disponivel is None:
        state = STATES[stock.estado]
        return f"{found.name(product)}. Estoque: {state[0].lower()}{state[1:]}."
    text = f"{found.name(product)}. Disponível no estoque consultado: {shown(stock.disponivel)}."
    if Operation.COVER not in plan.operations:
        return text
    try:
        lasts = coverage(stock.disponivel, found.span, product, plan.horizon)
    except Unknown as exc:
        return f"{text} Não calculei se ele dura {_days(plan.horizon)}. {exc}"
    when = period(found.span.start, found.span.end)
    verdict = "dura" if lasts.verdict is Lasts.YES else "não dura"
    return (
        f"{text} No ritmo de vendas {when}, {shown(lasts.per_day)} por dia, ele {verdict} {_days(plan.horizon)}: "
        f"chegaria a {_days(lasts.days)} inteiros. É uma conta, e não uma previsão."
    )


def _days(number: int) -> str:
    return "1 dia" if number == 1 else f"{number} dias"


def _purposes(found: Found) -> list[str]:
    if not found.targets:
        return ["Sem um produto apontado pela conta, não há o que explicar."]
    lines, knows = [], False
    for one in found.targets:
        use = guidance.purpose(found.names[one][1])
        knows = knows or use is not None
        lines.append(f"{found.name(one)}: {use or 'não tenho uma orientação pronta para este tipo de peça'}.")
    return [*lines, guidance.PURPOSE_LIMIT] if knows else lines


def _table(plan: Plan, found: Found) -> dict[str, Any] | None:
    does, rows = {*plan.operations}, found.rows
    if not rows or not does - {Operation.PURPOSE}:
        return None
    columns: list[tuple[str, Callable[[str], str | None]]] = [
        ("Código", lambda one: found.names[one][0]),
        ("Produto", lambda one: found.names[one][1]),
    ]
    span, base = found.span, found.base
    if does & {Operation.RANK, Operation.SOLD, Operation.AVERAGE, Operation.COVER} and not does & CHANGES:
        least = " (parcial)" if span.gap else ""
        columns.append((f"Quantidade{least}", lambda one: _quantity(span, one)))
        columns.append((f"Valor{least}", lambda one: _amount(span, one)))
    if found.changed:
        moved = {one.product.product_id: one for one in found.changed}
        each = " (por dia)" if plan.daily else ""
        for title, value in (
            (_short(base) + each, lambda one: _said(moved[one].before, plan.metric) if one in moved else "0"),
            (_short(span) + each, lambda one: _said(moved[one].after, plan.metric) if one in moved else "0"),
            ("Diferença" + each, lambda one: _said(moved[one].difference, plan.metric) if one in moved else "0"),
            ("Variação", lambda one: _change(moved.get(one))),
        ):
            columns.append((title, value))
    if found.stock and {*rows} <= {*found.targets}:
        columns.append(("Disponível", lambda one: _available(found.stock, one)))
    if len(columns) == 2:
        return None  # a comparação não foi feita: não há número para mostrar
    several = len(found.changed) - len(rows)
    return {
        "titulo": _title(plan, found),
        "colunas": [title for title, _ in columns],
        "linhas": [[value(one) for _, value in columns] for one in rows],
        "nota": f"Mais {several} produtos venderam nestes períodos." if several > 0 else None,
    }


def _short(one: Period) -> str:
    return f"{one.start:%d/%m/%Y}" if one.start == one.end else f"{one.start:%d/%m/%Y} a {one.end:%d/%m/%Y}"


def _quantity(span: Period, product: str) -> str | None:
    one = span.of(product)
    return shown(one.quantity) if one else None if span.gap else "0"


def _amount(span: Period, product: str) -> str | None:
    one = span.of(product)
    if one is None:
        return None if span.gap else brl(measure(None, Metric.AMOUNT))
    return brl(one.amount) if one.amount is not None else None


def _change(one: Change | None) -> str:
    return "Sem base para o percentual" if one is None or one.percent is None else _percent(one)


def _available(stock: Stocked, product: str) -> str:
    one = stock.stock[product]
    return shown(one.disponivel) if one.disponivel is not None else STATES[one.estado]


def _title(plan: Plan, found: Found) -> str:
    if found.changed:
        return f"Vendas de {_short(found.base)} e de {_short(found.span)}"
    if found.span:
        name = "Produtos mais vendidos" if found.ranked else "Vendas dos produtos"
        return f"{name} {period(found.span.start, found.span.end)}"
    return "Estoque dos produtos"


def criteria(plan: Plan, found: Found) -> list[tuple[str, str]]:
    """O que foi feito, para conferir: períodos, medida, produtos, regra e depósitos."""
    listed: list[tuple[str, str]] = [("O que foi feito", _steps_said(plan, found))]
    if found.span and found.base:
        listed += [("Período mais novo", _short(found.span)), ("Período mais antigo", _short(found.base))]
    elif found.span:
        listed.append(("Período", _short(found.span)))
    if plan.metric:
        listed.append(("Medida", "Quantidade" if plan.metric is Metric.QUANTITY else "Valor dos itens"))
    if plan.daily:
        listed.append(("Comparação", "Pela média por dia, contando todos os dias"))
    if found.span:
        listed.append(("Produtos", _short_names(found) if plan.restricted else "Todos os vendidos"))
        listed.append(("Lojas", "Todas as lojas somadas"))
        number = found.rules.number
        listed.append(("Regra da empresa", f"versão {number}" if number else "regra inicial do Teseu"))
        read = [one for one in (found.span, found.base) if one]
        listed.append(("Itens contados", str(sum(one.lines for one in read))))
    if Operation.COVER in plan.operations:
        listed.append(("Prazo do estoque", _days(plan.horizon)))
    if found.stock:
        listed.append(("Depósitos", found.stock.places))
    return listed


def _steps_said(plan: Plan, found: Found) -> str:
    """Os passos que aconteceram, na ordem deles."""
    does = {*plan.operations}
    steps = [
        ("produtos conferidos no cadastro", found.asked),
        ("vendas lidas", found.span),
        ("lista montada", found.ranked),
        ("períodos comparados", found.changed),
        ("estoque consultado", found.stock),
        ("orientação escolhida pelo tipo da peça", Operation.PURPOSE in does and found.targets),
    ]
    return "; ".join(text for text, done in steps if done)


def _short_names(found: Found) -> str:
    return ", ".join(found.names[one][0] or found.names[one][1] for one in found.asked)
