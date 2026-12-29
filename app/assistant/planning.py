"""Do que a pessoa quis dizer ao que a aplicação vai fazer: um plano fechado, montado por regras e sem o modelo.

O plano tem uma ordem só: identificar os produtos, ler as vendas, fazer as contas e ler o estoque de quem elas
apontaram. Nenhum passo volta atrás nem cria outro, e o que falta vira uma pergunta. O que veio da conversa é anotado em
`reused`, para a resposta dizer.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from enum import StrEnum

from app.assistant.context import Lookup
from app.assistant.meaning import CHANGES, MAX_TOP, SALES, Doubt, Meaning, Operation, Refers
from app.assistant.phrases import period
from app.products.analysis import Metric
from app.products.source import SearchBy

ANALYSIS = "analisar_produtos"
DEFAULT_TOP = 10
MAX_CODES = 5

Span = tuple[date, date]
_ONE = {Operation.SOLD, Operation.STOCK, Operation.COVER, Operation.PURPOSE, Operation.AVERAGE, Operation.COMPARE}
_AFTERWARDS = {Operation.STOCK, Operation.COVER, Operation.PURPOSE}
STOCKED = frozenset({Operation.STOCK, Operation.COVER})


class Waits(StrEnum):
    """O que a aplicação perguntou. Fica guardado para a próxima mensagem poder trazer só isso."""

    WHAT = "analise"
    PERIOD = "periodo"
    PERIODS = "periodos"
    AVERAGE = "media"
    METRIC = "medida"
    PRODUCT = "produto"
    HORIZON = "prazo"
    DEMAND = "ritmo"


QUESTIONS = {
    Waits.WHAT: "O que devo analisar? Posso mostrar os mais vendidos, comparar dois períodos, achar a maior alta ou "
    "queda e conferir o estoque de um produto.",
    Waits.PERIOD: "De qual período? Informe a data inicial e a final com o ano, por exemplo: “entre 1 e 7 de dezembro "
    "de 2026”.",
    Waits.PERIODS: "Quais são os dois períodos? Por exemplo: “compare novembro de 2026 com dezembro de 2026”.",
    Waits.METRIC: "Por quantidade ou por valor?",
    Waits.PRODUCT: "De qual produto? Informe o código, ou diga a posição dele na última lista.",
    Waits.HORIZON: "Para quantos dias o estoque precisa durar? Por exemplo: “para 15 dias”.",
    Waits.DEMAND: "No ritmo de vendas de qual período? Por exemplo: “no ritmo de novembro de 2026”.",
}
_DOUBTS = {
    Doubt.NOTHING: Waits.WHAT,
    Doubt.PERIOD: Waits.PERIOD,
    Doubt.PERIODS: Waits.PERIODS,
    Doubt.HORIZON: Waits.HORIZON,
    Doubt.PRODUCT: Waits.PRODUCT,
    Doubt.METRIC: Waits.METRIC,
}


class Ask(Exception):
    """Falta algo, ou a frase pode ser lida de dois jeitos. `known` é o que já se sabe, para não perguntar de novo."""

    def __init__(self, text: str, known: Lookup | None = None) -> None:
        self.text, self.known = text, known
        super().__init__(text)


@dataclass(frozen=True)
class Plan:
    operations: tuple[Operation, ...]
    metric: Metric | None = None
    top: int = DEFAULT_TOP
    span: Span | None = None  # o mais novo, em uma comparação
    base: Span | None = None  # o mais antigo, em uma comparação
    earlier: Span | None = None  # o da lista anterior: não é lido, só fica para uma comparação depois
    daily: bool = False  # compara pela média por dia
    codes: tuple[str, ...] = ()
    search: tuple[SearchBy, str] | None = None  # o produto da consulta anterior, que não foi uma análise
    products: tuple[str, ...] = ()  # identidades que vieram da conversa, ainda não conferidas
    pick: int | None = None  # a posição na lista que este mesmo plano vai montar
    horizon: int | None = None
    sales: bool = False  # os produtos vieram de uma conta de vendas
    reused: tuple[str, ...] = field(default=(), compare=False)

    @property
    def reads_sales(self) -> bool:
        return bool({*self.operations} & (SALES | {Operation.COVER}))

    @property
    def spans(self) -> tuple[Span, ...]:
        return tuple(one for one in (self.span, self.base) if one)

    @property
    def restricted(self) -> bool:
        """A conta é só sobre os produtos ditos, e não sobre todos os vendidos."""
        return bool(self.products or self.codes or self.search)


def complete(
    found: Meaning,
    spans: tuple[Span | None, Span | None],
    earlier: Lookup | None,
    ranking: Metric | None,
    *,
    elsewhere: bool = False,
) -> Plan:
    """O plano inteiro, ou `Ask`. `spans` são as datas dos períodos que a mensagem disse, e `ranking`, a regra.

    `elsewhere`: ela só trocou de unidade, como em “e na outra?”.
    """
    past = earlier if earlier and earlier.tool == ANALYSIS else None
    waiting = past if past and past.waits else None
    operations, repeats = {*found.operations}, False
    if waiting and operations <= {Operation.AVERAGE}:
        operations |= {*waiting.operations}
        repeats = True
    elif not operations:
        said = found.metric or found.top or any(spans) or found.codes or found.refers or found.horizon or elsewhere
        if past is None or not past.operations or not said:
            raise Ask(QUESTIONS[Waits.WHAT])
        operations, repeats = {*past.operations}, True
    draft = _Draft(found, spans, earlier, past, repeats, tuple(one for one in Operation if one in operations))
    if waiting is None and repeats:
        draft.reused.append("análise")
    return draft.plan(ranking)


class _Draft:
    """O plano enquanto é montado. O que uma pergunta deixa guardado sai daqui."""

    def __init__(self, found, spans, earlier, past, repeats, operations) -> None:  # noqa: PLR0913
        self.found, self.spans, self.earlier, self.past = found, spans, earlier, past
        self.repeats, self.operations = repeats, operations
        self.does = frozenset(operations)
        self.reused: list[str] = []
        self.known = Lookup(ANALYSIS, operations=operations)
        self.kept = past if past and repeats else None  # o que esta mensagem só completa

    def learn(self, **more: object) -> None:
        self.known = replace(self.known, **more)

    def ask(self, waits: Waits, text: str | None = None) -> Ask:
        return Ask(text or QUESTIONS[waits], replace(self.known, waits=waits.value))

    def plan(self, ranking: Metric | None) -> Plan:
        top = self.found.top or (self.kept.top if self.kept else None)
        horizon = self.found.horizon or (self.kept.horizon if self.kept else None)
        self.learn(top=top, horizon=horizon, metric=self.found.metric or (self.kept.metric if self.kept else None))
        if self.past:  # uma resposta a uma pergunta não pode perder a lista de que se falava
            self.learn(
                products=self.past.products, focus=self.past.focus, sales=self.past.sales,
                generation=self.past.generation, unit=self.past.unit,
            )  # fmt: skip
            if self.kept and self.kept.waits:  # a versão é a que deu estas datas, e não a de uma resposta anterior
                self.learn(start=self.past.start, end=self.past.end, base=self.past.base, rules=self.past.rules)
        products = self._products()
        span, base, before = self._periods()
        metric = self._metric(ranking)
        if Operation.COVER in self.does and horizon is None:
            raise self.ask(Waits.HORIZON)
        return Plan(
            self.operations, metric, top or DEFAULT_TOP, span, base, before, self._daily(span, base),
            reused=tuple(dict.fromkeys(self.reused)), horizon=horizon, **products,
        )  # fmt: skip

    # --- produtos ---

    def _products(self) -> dict[str, object]:
        found, does, past = self.found, self.does, self.past
        if found.codes:
            if len(found.codes) > MAX_CODES:
                raise self.ask(Waits.PRODUCT, f"Analiso até {MAX_CODES} códigos por vez. Quais deles?")
            self.learn(codes=found.codes)
            return {"codes": found.codes}
        makes_a_list = Operation.RANK in does
        dependent = does & (_AFTERWARDS | {Operation.SOLD, Operation.AVERAGE})
        if found.refers and makes_a_list and dependent:  # “os 3 mais vendidos e o estoque do segundo”
            if found.position and found.position > (found.top or DEFAULT_TOP):
                raise self.ask(Waits.PRODUCT)
            self.learn(pick=found.position)
            return {"pick": found.position}
        if found.refers is Refers.FOCUS and does & CHANGES and does & _AFTERWARDS:
            return {}  # “qual teve a maior queda, e quanto temos dele?”: é o da própria conta
        if found.refers:
            return self._from_the_conversation(found.refers)
        if self.kept and self.kept.among and self.kept.products:
            return self._reuse(self.kept.products)
        if self.kept and self.kept.waits and self.kept.codes:
            self.learn(codes=self.kept.codes)
            return {"codes": self.kept.codes}
        if self.kept and self.kept.waits and self.kept.pick:
            self.learn(pick=self.kept.pick)
            return {"pick": self.kept.pick}
        if makes_a_list or does & (CHANGES - {Operation.COMPARE}):
            return {}  # sobre todos os vendidos
        if past and (chosen := past.products if Operation.COMPARE in does else self._last_one(past)):
            return self._reuse(chosen)
        if self.earlier and self.earlier.by and self.earlier.text:
            return self._searched()
        raise self.ask(Waits.PRODUCT)

    def _last_one(self, past: Lookup) -> tuple[str, ...]:
        """O produto de que se falava: o destaque ou, sem um, o único da lista."""
        return (past.focus,) if past.focus else past.products if len(past.products) == 1 else ()

    def _reuse(self, products: Sequence[str]) -> dict[str, object]:
        self.reused.append("produto" if len(products) == 1 else "produtos")
        self.learn(products=tuple(products), focus=products[0] if len(products) == 1 else None, among=True)
        return {"products": tuple(products), "sales": self.past.sales}

    def _searched(self) -> dict[str, object]:
        self.reused.append("produto")
        self.learn(by=self.earlier.by, text=self.earlier.text, generation=self.earlier.generation)
        return {"search": (self.earlier.by, self.earlier.text)}

    def _from_the_conversation(self, refers: Refers) -> dict[str, object]:
        past, found = self.past, self.found
        if past is None:
            if refers is Refers.FOCUS and self.earlier and self.earlier.by and self.earlier.text:
                return self._searched()
            raise self.ask(Waits.PRODUCT, "Não há uma lista de produtos nesta conversa. " + QUESTIONS[Waits.PRODUCT])
        if refers is Refers.FOCUS:
            if chosen := self._last_one(past):
                return self._reuse(chosen)
            raise self.ask(Waits.PRODUCT)
        many = len(past.products)
        if not many:
            raise self.ask(Waits.PRODUCT)
        if refers is Refers.LIST:
            if found.count is not None and found.count != many:
                said = "um produto" if many == 1 else f"{many} produtos"
                raise self.ask(Waits.PRODUCT, f"A última lista tem {said}. Quais devo usar?")
            return self._reuse(past.products)
        at = many if found.position == -1 else found.position
        if not 1 <= at <= many:
            said = "um produto" if many == 1 else f"{many} produtos"
            raise self.ask(Waits.PRODUCT, f"A última lista tem {said}. Qual a posição?")
        return self._reuse(past.products[at - 1 : at])

    # --- períodos ---

    def _periods(self) -> tuple[Span | None, Span | None, Span | None]:
        if not self.does & (SALES | {Operation.COVER}):
            return None, None, None
        for span in self.spans:
            if span and span[0] > span[1]:
                raise self.ask(
                    Waits.PERIOD,
                    f"A data inicial ({span[0]:%d/%m/%Y}) é posterior à final ({span[1]:%d/%m/%Y}). Qual é o período "
                    "certo?",
                )
        past = self.past
        last = (past.start, past.end) if past and past.start and past.end else None
        if self.does & CHANGES:
            return (*self._two(last), None)
        span = self.spans[0]
        if span:
            self.learn(start=span[0], end=span[1])
            before = last if last != span else past.base if past else None
            return span, None, before
        if last is None or {*past.operations} & CHANGES:  # uma comparação tem dois períodos: qual deles?
            raise self.ask(Waits.DEMAND if Operation.COVER in self.does else Waits.PERIOD)
        self.reused.append("período")
        self.learn(start=last[0], end=last[1])
        return last, None, past.base

    def _two(self, last: Span | None) -> tuple[Span, Span]:
        said = [one for one in self.spans if one]
        past = self.past
        if len(said) == 1 and last and not (self.kept and past.base):  # “compare com a semana passada”
            said.append(last)
            self.reused.append("período")
        elif not said and last and past.base:
            said = [last, past.base]
            self.reused.append("períodos")
        if len(said) != 2 or said[0] == said[1]:
            if len(said) == 1:
                self.learn(start=said[0][0], end=said[0][1], base=None)
            raise self.ask(Waits.PERIODS)
        before, after = sorted(said)
        if before[1] >= after[0]:
            raise self.ask(
                Waits.PERIODS,
                f"Os períodos {period(*before)} e {period(*after)} têm dias em comum. Informe dois que não se cruzem.",
            )
        self.learn(start=after[0], end=after[1], base=before)
        return after, before

    def _daily(self, span: Span | None, base: Span | None) -> bool:
        if not self.does & CHANGES:
            return False
        if Operation.AVERAGE in self.does:
            return True
        days = [(one[1] - one[0]).days + 1 for one in (span, base)]
        if days[0] != days[1]:
            raise self.ask(
                Waits.AVERAGE,
                f"Um período tem {_days(days[1])} e o outro, {_days(days[0])}. Posso comparar pela média por dia?",
            )
        return False

    # --- medida ---

    def _metric(self, ranking: Metric | None) -> Metric | None:
        if not self.does & (CHANGES | {Operation.RANK}):
            return None
        if self.found.metric:
            return self.found.metric
        if self.past and self.past.metric and (self.kept or self.reused):
            self.reused.append("medida")
            return self.past.metric
        if ranking:
            return ranking
        raise self.ask(Waits.METRIC)


def _days(number: int) -> str:
    return "1 dia" if number == 1 else f"{number} dias"


def waiting_for(waits: Waits, found: Meaning) -> Lookup | None:
    """O que guardar de uma frase que parou antes do plano. Uma referência fica de fora: não foi resolvida."""
    if not found.operations or found.refers:
        return None
    return Lookup(
        ANALYSIS, operations=found.operations, metric=found.metric, top=found.top, codes=found.codes,
        horizon=found.horizon, waits=waits.value,
    )  # fmt: skip


def doubted(found: Meaning) -> Ask:
    """A pergunta para uma frase que a aplicação não entendeu inteira."""
    if Doubt.WORDS in found.doubts:
        said = " ".join(f"“{one}”" for one in found.unknown[:5])
        return Ask(
            f"Não entendi {said} nesta análise. Ela conta todas as vendas da regra da empresa e não filtra por marca, "
            "cliente, situação ou unidade. Reescreva a pergunta sem isso."
        )
    if Doubt.TOP in found.doubts:
        return Ask(f"Mostro de 1 a {MAX_TOP} produtos. Quantos?")
    waits = _DOUBTS[found.doubts[0]]
    if waits is Waits.PRODUCT:
        return Ask(QUESTIONS[waits])
    return Ask(QUESTIONS[waits], waiting_for(waits, found))
