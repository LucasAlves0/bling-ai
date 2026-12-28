"""O que uma pergunta de análise quer dizer, em campos fechados (docs/decisions/0004-interpretacao-estruturada.md).

O modelo propõe um `Meaning`; a aplicação lê outro, da mensagem, sem o modelo. Só vale o que for igual nos dois. A
leitura é de mundo fechado: tira da frase cada pedaço que reconhece e, se sobrar uma palavra desconhecida, diz qual é.
"Os mais vendidos da marca X" não vira "os mais vendidos": vira uma pergunta.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum

from app.assistant import heard
from app.assistant.heard import Time, When
from app.assistant.phrases import fold
from app.products.analysis import Metric


class Operation(StrEnum):
    RANK = "mais_vendidos"
    SOLD = "vendas_do_produto"
    COMPARE = "comparar"
    RISE = "maior_alta"
    DROP = "maior_queda"
    AVERAGE = "media_diaria"
    STOCK = "estoque"
    COVER = "cobertura"
    PURPOSE = "para_que_serve"


CHANGES = frozenset({Operation.COMPARE, Operation.RISE, Operation.DROP})
SALES = CHANGES | {Operation.RANK, Operation.SOLD, Operation.AVERAGE}
MAX_TOP = 20
MAX_HORIZON = 365


class Refers(StrEnum):
    """Uma referência ao que a conversa já tem. Quem a resolve é a aplicação, e nunca o modelo."""

    LIST = "lista"  # “esses três”, “deles”
    ITEM = "posicao"  # “o segundo produto”
    FOCUS = "destaque"  # “dessa peça”, “o que teve a maior queda”


class Doubt(StrEnum):
    """Por que a frase não basta. Cada uma tem a própria pergunta."""

    NOTHING = "nada"  # não pede uma análise
    PERIOD = "periodo"
    PERIODS = "periodos"
    HORIZON = "prazo"
    TOP = "quantos"
    PRODUCT = "produto"
    METRIC = "medida"
    WORDS = "palavras"


@dataclass(frozen=True)
class Meaning:
    operations: tuple[Operation, ...] = ()  # na ordem em que a resposta as mostra, e não na da frase
    metric: Metric | None = None
    top: int | None = None
    when: When = field(default_factory=lambda: When(Time.NONE))
    base: When | None = None  # o outro período de uma comparação, na ordem em que foi dito
    codes: tuple[str, ...] = ()
    refers: Refers | None = None
    position: int | None = None  # -1 é o último
    count: int | None = None  # “esses três”: a lista precisa ter três
    horizon: int | None = None  # em dias
    evidence: Mapping[str, str] = field(default_factory=dict)  # de que pedaço da frase saiu cada campo
    doubts: tuple[Doubt, ...] = ()
    unknown: tuple[str, ...] = ()  # as palavras que ninguém entendeu

    @property
    def confirmed(self) -> bool:
        return not self.doubts


_NUMBERS = {
    "um": 1, "uma": 1, "dois": 2, "duas": 2, "tres": 3, "quatro": 4, "cinco": 5, "seis": 6, "sete": 7, "oito": 8,
    "nove": 9, "dez": 10, "quinze": 15, "vinte": 20, "trinta": 30,
}  # fmt: skip
_ORDINALS = {
    name: number
    for number, name in enumerate(
        ("primeir", "segund", "terceir", "quart", "quint", "sext", "setim", "oitav", "non", "decim"), 1
    )
}  # fmt: skip
_N = rf"(\d{{1,4}}|{'|'.join(_NUMBERS)})"
_THING = r"(?:produtos?|itens|item|pecas?|codigos?)"
_SOLD = r"(?:vendid[oa]s?|vend(?:eu|eram|em|e)|sa(?:iu|iram|em|i))"
_TOP = (
    re.compile(rf"\btop\s*(?P<n>\d{{1,4}})\b(?:\s+{_THING})?(?:\s+mais\s+{_SOLD})?"),
    re.compile(rf"\b(?:[oa]s\s+)?{_N}\s+(?:{_THING}\s+)?(?:que\s+)?mais\s+{_SOLD}"),
)
_ONE = re.compile(
    rf"\b(?:qual(?: foi| e)?\s+)?(?:o|a)\s+(?:{_THING}\s+)?(?:que\s+)?mais\s+(?:vendid[oa]|vendeu|saiu)\b"
)

# A ordem importa: o que é mais específico sai da frase antes do que é mais solto.
_FALL = (
    r"(?:(?:teve |tiveram |com )?(?:a |as )?maior(?:es)? (?:quedas?|reduc(?:ao|oes))|"
    r"mais (?:ca(?:iu|iram)|diminui(?:u|ram)|perde(?:u|ram)|recu(?:ou|aram))|(?:ca(?:iu|iram)|diminui(?:u|ram)) mais)"
)
_GROW = (
    r"(?:(?:teve |tiveram |com )?(?:[oa] |[oa]s )?maior(?:es)? (?:altas?|aumentos?|crescimentos?)|"
    r"mais (?:cresce(?:u|ram)|subi(?:u|ram)|aument(?:ou|aram))|"
    r"(?:cresce(?:u|ram)|subi(?:u|ram)|aument(?:ou|aram)) mais)"
)
_SHAPES: tuple[tuple[Operation, re.Pattern], ...] = (
    (Operation.PURPOSE, re.compile(r"\b(?:para|pra) que (?:que )?(?:serve[m]?|e usad[oa]|usa)\b|"
                                   r"\bqual (?:e )?a funcao\b|\bo que (?:ess?a peca )?faz\b")),
    (Operation.DROP, re.compile(rf"\b{_FALL}\b(?:\s+(?:de|nas|em) vendas?)?")),
    (Operation.RISE, re.compile(rf"\b{_GROW}\b(?:\s+(?:de|nas|em) vendas?)?")),
    (Operation.RANK, re.compile(rf"\bmais\s+{_SOLD}\b|\branking(?: de (?:produtos?|vendas?))?\b|"
                                r"\bcampeoes de vendas?\b")),
    (Operation.AVERAGE, re.compile(r"\b(?:n?[ao] |em |pel[ao] )?medias? (?:diarias?|por dia)(?: de vendas?)?\b|"
                                   r"\b(?:n?a |em |pela )?media de vendas? (?:diaria|por dia)\b|"
                                   r"\bem media por dia\b|\bpor dia\b")),
    (Operation.COMPARE, re.compile(r"\bcompar(?:e|a|ar|ando|acao|ado|ada|ados|adas)\b|\bdiferenca(?: de vendas?)?\b|"
                                   r"\bvariacao(?: de vendas?)?\b|\bvari(?:ou|aram)\b|\bversus\b|\bvs\b")),
    (Operation.COVER, re.compile(r"\b(?:estoque|saldo) (?:(?:e|sera|vai ser) )?(?:suficiente|bastante)\b|"
                                 r"\bsuficientes?\b|"
                                 r"\b(?:o )?(?:estoque|saldo)(?: del[ea]s?)? (?:da|chega|dura|aguenta|basta|cobre)\b|"
                                 r"\b(?:vai |vao )?dur(?:a|am|ar|arao|ara)\b")),
    (Operation.STOCK, re.compile(r"\bquant[oa]s? (?:temos|tem|ha|resta[m]?|sobr(?:ou|aram))\b(?: em estoque)?|"
                                 r"\b(?:em |no |o |de )?(?:estoques?|saldos?)\b")),
    (Operation.SOLD, re.compile(r"\bquant[oa]s? (?:unidades )?(?:vend(?:eu|eram|emos)|sa(?:iu|iram))\b|\bvendas?\b|"
                                r"\bvend(?:eu|eram|emos|id[oa]s?)\b|\bsa(?:iu|iram)\b")),
)  # fmt: skip
_ORDER = tuple(Operation)
_METRICS = {
    Metric.QUANTITY: re.compile(
        r"\b(?:em|por|pela)\s+(?:quantidades?|unidades?)\b|\bem numero de (?:unidades|pecas)\b"
    ),
    Metric.AMOUNT: re.compile(r"\b(?:em|por|pelo|no)\s+(?:valor(?:es)?|reais|dinheiro|faturamento|receita)\b"),
}
_HORIZON = re.compile(
    rf"\b(?:(?:para|pra|por|pel[oa]s|n[oa]s)\s+)?(?:(?:mais|[oa]s|uns|umas|proxim[oa]s)\s+)*{_N}\s+(dias?|semanas?)\b"
    r"(?:\s+(?:de venda|a frente|adiante))?"
)
_SOME_HORIZON = re.compile(
    r"\b(?:semana|mes|ano) que vem\b|\bproxim[oa]s? (?:semanas?|mes|meses|dias?|ano)\b|\bmeses\b"
)
_PACE = re.compile(r"\b(?:(?:n|pel|com |)o )?(?:mesmo )?ritmo(?: de vendas?)?\b")
_FROM_NOW = re.compile(r"\b(?:mais|proxim|para|pra|dur\w+)\b")

_THESE = r"(?:(?:entre |d)?(?:ess|est|aquel)[ea]s|del[ea]s|entre el[ea]s|el[ea]s|dess[ea]s|dest[ea]s|daquel[ea]s)"
_WHICH = re.compile(rf"\b(?:(?:d?[oa]|n[oa]) que|del[ea] que)\s+(?:{_FALL}|{_GROW}|mais\s+{_SOLD})\b")
_ITEM = re.compile(
    rf"\b(?:d?[oa]|n[oa]|del?)\s+({'|'.join(_ORDINALS)}|ultim)[oa](?:\s+{_THING}|\s+(?:colocad[oa]|lugar))?"
    r"(?:\s+da lista)?\b(?!\s*(?:-?\s*feira|quinzena|semana|dia|mes|pagina|vez|metade))"
)
_LIST = re.compile(rf"\b{_THESE}\b(?:\s+{_N}\b)?(?:\s+{_THING})?(?:\s+mesm[oa]s)?|\bcada um(?:a)?(?: del[ea]s)?\b")
_THIS = re.compile(
    rf"\b(?:n?ess[ea]|n?est[ea]|n?aquel[ea]|dess[ea]|dest[ea]|daquel[ea])\s+(?:mesm[oa]\s+)?{_THING}\b|"
    r"\b(?:del[ea]|nel[ea]|diss[oe]|iss[oe])\b"
)
_CODES = re.compile(
    r"\b(?:cod(?:igo)?s?|ref(?:erencia)?s?|sku)\b[\s.:nº°“\"']*"
    r"((?:(?=[\w./-]*\d)[\w./-]*\w[”\"']*(?:\s*(?:,|\be\b|\bcom\b|\bx\b)\s*(?:o\s+|do\s+)?(?:cod(?:igo)?\s+)?[“\"']*(?=[\w./-]*\d))?)+)"
)
_ONE_CODE = re.compile(r"(?=[\w./-]*\d)[\w./-]*\w")
_LINK = r"\s*(?:,\s*)?(?:com|contra|versus|vs|x|e|para|ate|em relacao (?:a|ao|aos)|frente a|que)\s+"

# O que pode sobrar: palavras que ligam ou pedem, e que não mudam o que se quer.
_FILLER = heard.listed(
    """
    a o as os um uma e eu me nos no na nas em de do da dos das ao aos por para pra pro com que qual quais quanto
    quanta quantos quantas como foi foram e sao era teve tiveram ficou ficaram houve tem temos ha entre
    quero queria preciso gostaria pode poderia ver veja mostre mostra mostrar diga dizer fala fale informe informar
    liste lista listar traga traz calcule calcula calcular explique explica explicar saber sabe consulte consulta
    consultar por favor pf pfv obrigado obrigada oi ola bom boa agora entao tambem so somente apenas aqui ai la ja
    ainda nossa nosso nossas nossos loja empresa toda todo inteira geral produto produtos item itens peca pecas codigo
    codigos unidades quantidade isso isto cada vez deu venderam vendeu vendemos vendido vendidos vendida vendidas
    venda vendas vender periodo dia dias data datas mes semana ano mesmo mesma mesmos mesmas seu sua seus suas se
    ele ela eles elas todas todos
    """
)


def _number(text: str) -> int:
    return _NUMBERS.get(text) or int(text)


class _Text:
    """A frase, de onde cada pedaço reconhecido sai e deixa uma vírgula no lugar."""

    def __init__(self, text: str) -> None:
        self.left = text
        self.evidence: dict[str, str] = {}

    def cut(self, name: str, shape: re.Pattern) -> re.Match | None:
        found = shape.search(self.left)
        if found:
            self.evidence.setdefault(name, found[0].strip())
            self.left = f"{self.left[: found.start()]} , {self.left[found.end() :]}"
        return found


def read(message: str, known: tuple[date, date] | None = None) -> Meaning:
    """O que a mensagem pede. `known` é o período da consulta que ela continua: só completa o mês ou o ano."""
    text = _Text(fold(message))
    doubts: list[Doubt] = []
    if heard.corrected(message):  # “ontem, digo, hoje”: uma análise tem campos demais para saber o que foi corrigido
        return Meaning(doubts=(Doubt.WORDS,), unknown=("a correção",))
    codes: list[str] = []
    while found := text.cut("codigos", _CODES):
        codes += _ONE_CODE.findall(found[1])
    refers, position, count = _reference(text)
    operations, top, wants_top = _operations(text)
    if wants_top and not (top and 1 <= top <= MAX_TOP):
        doubts.append(Doubt.TOP)
    metrics = [one for one, shape in _METRICS.items() if text.cut("medida", shape)]
    horizon = None
    if Operation.COVER in operations or _FROM_NOW.search(text.left):
        if found := text.cut("prazo", _HORIZON):
            horizon = _number(found[1]) * (7 if found[2].startswith("semana") else 1)
            if not 1 <= horizon <= MAX_HORIZON:
                doubts.append(Doubt.HORIZON)
        elif text.cut("prazo", _SOME_HORIZON):  # “a semana que vem” tem quantos dias de venda? Só a pessoa sabe
            doubts.append(Doubt.HORIZON)
    text.cut("ritmo", _PACE)  # “no ritmo de ontem” só diz de que período é a conta
    when, base = _periods(text.left, known, compares=bool(CHANGES & operations.keys()))
    if when.time is Time.UNCLEAR:
        doubts.append(Doubt.PERIODS if CHANGES & operations.keys() else Doubt.PERIOD)
    if len(metrics) > 1:
        doubts.append(Doubt.METRIC)
    if len(set(codes)) != len(codes) or (codes and refers):
        doubts.append(Doubt.PRODUCT)
    left = heard.without_time(text.left) if when.time is not Time.UNCLEAR else ""
    unknown = tuple(dict.fromkeys(one for one in re.findall(r"[\w][\w./-]*", left) if one not in _FILLER))
    if unknown:
        doubts.append(Doubt.WORDS)
    return Meaning(
        tuple(one for one in _ORDER if one in operations),
        metrics[0] if len(metrics) == 1 else None,
        top,
        when,
        base,
        tuple(codes),
        refers,
        position,
        count,
        horizon,
        text.evidence,
        tuple(doubts),
        unknown,
    )


_UNIT = r"(?:unidade|loja|filial|deposito)"
_ALREADY = frozenset({Operation.SOLD, Operation.STOCK})  # o que as outras consultas também respondem


def is_an_analysis(message: str) -> bool:
    """Pede uma conta que nem a lista de pedidos, nem o total, nem a procura de um produto fazem."""
    text = _Text(fold(message))
    of_a_product = text.cut("codigos", _CODES) is not None
    found = _operations(text)[0].keys()
    return bool(found - _ALREADY) or (of_a_product and Operation.SOLD in found)


def as_horizon(message: str) -> str:
    """“5 dias”, ou só “5”, quando a aplicação acabou de perguntar para quantos dias. Fora disso, é ambíguo."""
    said = re.fullmatch(rf"\W*{_N}(?:\s+(dias?|semanas?))?\W*", fold(message))
    return f"para {said[1]} {said[2] or 'dias'}" if said else message


def without_units(message: str, names: Sequence[str]) -> str:
    """A frase sem a unidade que ela diz: quem confere a unidade é outra leitura, e aqui ela sobraria sem sentido."""
    text = heard.without_everywhere(fold(message))
    for name in sorted({fold(one) for one in names}, key=len, reverse=True):
        said = rf"\b(?:n[ao]|d[ao]|em|de|pr[ao]|para(?: a)?)\s+(?:{_UNIT}\s+)?(?:d[aeo]\s+)?{re.escape(name)}(?!\w)"
        text = re.sub(said, " , ", text)
    another = rf"\b(?:n[ao]|d[ao]|em|pr[ao]|para(?: a)?)\s+outr[ao](?:\s+{_UNIT}\b|(?=\W*$))"
    return re.sub(another, " , ", text)


def _reference(text: _Text) -> tuple[Refers | None, int | None, int | None]:
    found: list[tuple[Refers, int | None, int | None]] = []
    if one := text.cut("referencia", _ITEM):
        found.append((Refers.ITEM, -1 if one[1] == "ultim" else _ORDINALS[one[1]], None))
    if one := text.cut("referencia", _LIST):
        found.append((Refers.LIST, None, _number(one[1]) if one[1] else None))
    if one := text.cut("referencia", _THIS):
        found.append((Refers.FOCUS, None, None))
    # “O segundo deles”: a posição vale, e a lista só diz de onde ela sai.
    return found[0] if found else (None, None, None)


def _operations(text: _Text) -> tuple[dict[Operation, str], int | None, bool]:
    found: dict[Operation, str] = {}
    top, asked = None, False
    for shape in _TOP:
        if one := text.cut(Operation.RANK, shape):
            found[Operation.RANK], asked = one[0], True
            top = _number(one["n"] if "n" in shape.groupindex else one[1])
            break
    else:
        if one := text.cut(Operation.RANK, _ONE):
            found[Operation.RANK], top, asked = one[0], 1, True
    for operation, shape in _SHAPES:
        if operation is Operation.SOLD and found.keys() - {Operation.AVERAGE, Operation.STOCK}:
            continue  # “vendas” ao lado de outra conta só diz do que ela é
        while one := text.cut(operation, shape):
            found[operation] = one[0]
    if Operation.COVER in found:
        found.pop(Operation.STOCK, None)  # “estoque suficiente” não pede o saldo à parte: a conta já o mostra
    if Operation.AVERAGE in found:
        found.pop(Operation.SOLD, None)
    return found, top, asked


def _periods(left: str, known: tuple[date, date] | None, *, compares: bool) -> tuple[When, When | None]:
    whole = heard.read_when(left, known)
    if not compares:
        return whole, None
    # “Entre novembro e dezembro”: para uma comparação são dois períodos, e não um só de dois meses.
    pairs = []
    for link in re.finditer(_LINK, left):
        sides = heard.read_when(left[: link.start()], known), heard.read_when(left[link.end() :], known)
        if all(one.time in (Time.NAMED, Time.DATES) for one in sides):
            pairs.append(sides)
    return pairs[0] if len(set(pairs)) == 1 else (whole, None)


def differs(proposed: Meaning, read_: Meaning) -> Sequence[str]:
    """Os campos em que o modelo leu outra coisa. Basta um para a aplicação perguntar."""
    names = ("operations", "metric", "top", "when", "base", "codes", "refers", "position", "horizon")
    found = []
    for name in names:
        one, other = getattr(proposed, name), getattr(read_, name)
        if name in ("operations", "codes"):
            one, other = frozenset(map(fold, one)), frozenset(map(fold, other))
        if name in ("when", "base"):
            one, other = _same_when(one), _same_when(other)
        if one != other:
            found.append(name)
    return found


def _same_when(one: When | None) -> tuple | None:
    return None if one is None or one.time is Time.NONE else (one.time, one.start, one.end, one.named)
