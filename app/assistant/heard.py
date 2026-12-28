"""O que a pessoa escreveu, lido pela aplicação e sem o modelo.

O modelo propõe uma consulta. Antes de fazê-la, cada critério é procurado aqui, na mensagem e na consulta que ela
continua. O que não estiver escrito, ou puder ser lido de dois jeitos, volta como pergunta. Uma frase que esta leitura
não entende custa uma pergunta a mais; ela nunca vira um número do período errado.
"""

import calendar
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from enum import Enum, auto

from app.assistant.phrases import fold
from app.business_rules.policy import Relative
from app.sales_service import StatusGroup

_MONTHS = {
    name: number
    for number, names in enumerate(
        (
            ("janeiro", "jan"), ("fevereiro", "fev"), ("marco", "mar"), ("abril", "abr"), ("maio", "mai"),
            ("junho", "jun"), ("julho", "jul"), ("agosto", "ago"), ("setembro", "set"), ("outubro", "out"),
            ("novembro", "nov"), ("dezembro", "dez"),
        ),
        1,
    )
    for name in names
}  # fmt: skip
_FULL = "|".join(name for name in _MONTHS if len(name) > 3 or name == "maio")
_ANY = "|".join(sorted(_MONTHS, key=len, reverse=True))
_YEAR = r"(?:\s*(?:/|-|,|\bde\b|\bdo ano(?: de)?\b)?\s*(\d{4})(?!\d))"
_DAY = r"(\d{1,2}|primeiro)(?:\s?[oº°])?"
_NOT_IN_NUMBER = r"(?<![\w./-])"
_ENDS = r"(?![\w/-]|\.\d)"

# Cada forma vira uma marca numerada, para depois se ler só a ligação entre elas. A ordem importa.
_FORMS = (
    ("iso", re.compile(rf"{_NOT_IN_NUMBER}(\d{{4}})-(\d{{1,2}})-(\d{{1,2}}){_ENDS}")),
    ("br", re.compile(rf"{_NOT_IN_NUMBER}(\d{{1,2}})([/.-])(\d{{1,2}})\2(\d{{4}}|\d{{2}}){_ENDS}")),
    ("month_year", re.compile(rf"{_NOT_IN_NUMBER}(\d{{1,2}})/(\d{{4}}){_ENDS}")),
    ("short", re.compile(rf"{_NOT_IN_NUMBER}(\d{{1,2}})/(\d{{1,2}}){_ENDS}")),
    ("written", re.compile(rf"{_NOT_IN_NUMBER}{_DAY}\s*(?:de\s+|/|-|\s)({_ANY})\b\.?{_YEAR}?")),
    ("month", re.compile(rf"\b(?:mes de\s+)?({_FULL})\b{_YEAR}?")),
    ("month", re.compile(rf"\b({_ANY})\b\.?{_YEAR}")),
)
_TO = r"\s*(?:\ba\b|\bao\b|\baos\b|\bate\b|-|–|—)\s*(?:\bo\b\s*)?(?:\bao\b\s*)?(?:\bdias?\b\s*)?(?:\bde\b\s*)?"
_AND = r"\s*\be\b\s*(?:\bo\b\s*)?(?:\bdias?\b\s*)?(?:\bde\b\s*)?"
_MARK = r"⟦(\d+)⟧"
_BARE = re.compile(rf"{_NOT_IN_NUMBER}{_DAY}(?=(?:{_TO}|{_AND}){_MARK})")
_BARE_NAMED = re.compile(rf"\bdias?\s+{_DAY}(?:({_TO}|{_AND}){_DAY})?{_ENDS}")
_BARE_PAIR = re.compile(rf"\b(?:de|entre)\s+{_DAY}({_TO}|{_AND}){_DAY}{_ENDS}")
_RANGE = re.compile(rf"{_MARK}{_TO}{_MARK}")
_BETWEEN = re.compile(rf"\bentre\b\s*(?:\bo?s?\b\s*)?(?:\bdias?\b\s*)?{_MARK}{_AND}{_MARK}")
_NAMED = {
    Relative.TODAY: re.compile(r"\bhoje\b"),
    Relative.WEEK: re.compile(r"\b(?:n?esta|n?essa|desta|dessa) semana\b|\bsemana (?:atual|corrente)\b"),
    Relative.MONTH: re.compile(r"\b(?:n?este|n?esse|deste|desse) mes\b|\bmes (?:atual|corrente)\b"),
}
# --- o que sobra da frase depois de tirar o período ---
#
# Um período só vale se a frase não disser mais nada sobre tempo. Cada lista abaixo é um jeito de dizer, e basta um para
# a aplicação perguntar. Além delas, as palavras coladas em uma data precisam ser conhecidas (`_BEFORE` e `_AFTER`):
# o que ninguém previu também vira pergunta, e nunca some.

# Um tempo que ninguém definiu, ou uma parte do dia, que a consulta não separa.
_UNDEFINED = re.compile(
    r"\b(?:ontem|anteontem|amanha|dias?|semanas?|mes|meses|anos?|decadas?|seculos?|quinzenas?|bimestres?|trimestres?|"
    r"semestres?|feriad(?:os?|ao)|natal|natalin[oa]s?|reveillon|vesperas?|carnaval|pascoa|finados|corpus christi|"
    r"black ?friday|cyber monday|ferias|recesso|temporadas?|verao|outono|inverno|primavera|recentes?|recentemente|"
    r"sempre|antigamente|ultim[oa]s? (?:\d+ )?(?:dias?|horas?)|manha|tarde|noite|madrugada|cedo|horas?|horarios?|"
    r"expediente|dois mil|mil novecentos)\b|"
    rf"\b\d{{1,2}}(?:h(?:\d\d)?|:\d\d)\b|\b(?:{_ANY})\s?[/.' -]\s?'?\d{{2}}(?!\d)"
)
# Um dia da semana é tempo, por extenso ou não, sozinho ou junto de outro período: a consulta não separa os dias.
# "Ter" também é um verbo, e "dom", um nome. Esses dois só contam onde um dia caberia.
_WEEKDAY = re.compile(
    r"\b(?:(?:segunda|terca|quarta|quinta|sexta)s?(?:feiras?)?|segundonas?|sext(?:ona|inha|ou)|sabad(?:os?|ao|inho)|"
    r"doming(?:os?|ao)|seg|qua|qui|sex|sab|fds|(?:ter|dom)[ -]feira)\b|"
    r"(?<![\w./-])[2-6]\.?(?:af?\b|[ -]?feira\b)|"
    r"(?:\b(?:e|ou|ate|na|no|nesta|nessa|neste|nesse|so|toda|todo|cada)\s+|[,;/+&(]\s*)(?:ter|dom)\b"
    r"(?!\s+(?:os?|as?|uma?|que|sido|mais|certeza)\b)|"
    r"\b(?:ter|dom)\.?\s*(?:[,;/+&]|(?:e|ou|ate)\b)|\bde (?:ter|dom)(?=\s*(?:$|[.:?!)-]))"
)
# Uma parte de um mês ou de um ano: "a primeira quinzena de dezembro" não é dezembro.
_PART = re.compile(
    r"\b(?:semanas?|quinzenas?|metade|inicio|comeco|comecinho|meados?|fim|fins|final|finalzinho|dezena|bimestre|trimestre|semestre|"
    r"feriados?|primeir[oa]s?|ultim[oa]s?|uteis)\b"
)
_SOME_ORDERS = re.compile(r"\b(?:primeir|ultim)[oa]s? (?:pedid|vend)\w+")
# Só uma ponta: o período começa ou termina ali, e a outra ponta não foi dita. "Até 10 pedidos" é um limite.
_OPEN = re.compile(
    r"\b(?:desde|a ?partir|partir de|partindo|comecando|comecou|iniciando|iniciad[oa]s?|com inicio|a contar de|"
    r"em diante|por diante|adiante|(?:para|pra) (?:ca|frente|tras)|antes|depois|apos|pos|pre|"
    r"(?:anterior|posterior)(?:es|mente)?|seguintes?|proxim[oa]s?|passad[oa]s?|retrasad[oa]s?|que vem|"
    r"ate(?! \d+ (?:pedid|vend|registr|resultad|linhas|itens)))\b"
)
# Compara, ou separa por partes. Uma consulta traz um período só, somado: escolher um deles responderia outra pergunta.
_COMPARED = re.compile(
    r"\b(?:compar\w+|versus|vs|x|contra|frente a|em relacao a|(?:mais|menos|maior|menor|melhor|pior) (?:do )?que|"
    r"diferencas?|evolu\w+|variacao|variacoes|variou|variaram|tendencias?|super(?:ou|amos)|melhor(?:ou|amos)|"
    r"pior(?:ou|amos)|cresc\w+|aument\w+|diminui\w*|ca(?:iu|iram)|subi(?:u|ram)|cada|"
    r"mensa(?:l|is|lmente)|sema(?:nal|nais|nalmente)|diari\w+|anua(?:l|is|lmente)|bimestra(?:l|is)|trimestra(?:l|is)|"
    r"semestra(?:l|is)|quinzena(?:l|is))\b"
)
# Tira alguma coisa do período. Tirar uma situação, um desconto ou nada é outro assunto, que tem a própria leitura.
_NOT_TIME = (
    r"(?:(?:contar|conta|incluir|incluindo|os?|as?|d[eao]s?|foi|foram|estao|esteja\w*|sao|quero|ver|tem|ter)\s+){0,4}"
    r"(?:cancel|desfeit|abert|em aberto|pendent|atendid|finalizad|inclui|fatura|devol|em andamento|em digitacao|"
    r"verificad|pag[oa]s?\b|enviad|entreg|separ|despachad|descont|frete|filtr|demora|pressa|falta|problema)"
)
_EXCLUDED = re.compile(
    rf"\b(?:nao(?! (?:sei|entendi|lembro|me lembro|consigo|consegui|achei|encontrei|vi|apareceu)\b)|nem|menos|exceto|"
    rf"excet\w+|excecao|exclu\w+|fora|afora|tirante|tir(?:ando|ar|e|a)(?! (?:uma?|a|minha) duvida)|retir\w+|remov\w+|"
    rf"sem|alem|salvo|ressalv\w+|desconsider\w+|descontando|ignor\w+|pul(?:ando|ar|e|a)|subtra\w+)\b(?!\s+{_NOT_TIME})"
)
# "Bom dia" não é um dia, a página anterior não é um período, e "nesses dias" é o que já foi dito. "Segunda" e "sexta"
# são ordinais só com estas palavras: em "hoje e sexta página 2", é o dia.
_OTHER_SENSE = re.compile(
    r"\b(?:segunda|quarta|quinta|sexta|[2-6]a) "
    r"(?:pagina(?!\s*(?:n\w*\W*)?\d)|vez|via|mao|pergunta|tentativa|parcela|opcao)\b|"
    r"\b(?:bom dia|boa tarde|boa noite)\b|\b(?:proxima|anterior|seguinte|ultima|primeira) pagina\b|"
    r"\b(?:pagina|pergunta|consulta|resposta) (?:anterior|seguinte)\b|"
    r"\b[nd]?(?:ess[ea]s?|est[ea]s|aquel[ea]s?)(?: mesm[oa]s?)? (?:dias?|datas?)\b|"
    r"\b[nd]?[oa]s? mesm[oa]s? (?:dias?|datas?)\b"
)
# "No mês de 12/2026", "na semana de 1 a 7": a palavra só apresenta a data que vem depois.
_INTRODUCES = re.compile(
    rf"\b(?:dias?|semana|mes|periodo|intervalo|ano|data)\s+(?:de\s+|do\s+|entre\s+)?(?:os\s+)?(?:dias?\s+)?(?={_MARK})"
)


def _words(listed: str) -> str:
    return "|".join(listed.split())


# O que pode vir colado antes e depois de uma data. "Vendas tirante 2026" e "2026 afora" não estão aqui, e perguntam.
_BEFORE = re.compile(
    r"(?:^|[,.;:?!()\"'“”–—-]|\b(?:"
    r"(?:referentes?|relativ[oa]s?|respeito|correspondentes?|respectiv[oa]s?)\s+(?:ao?s?)|"
    r"(?<!cerca )(?<!perto )(?<!volta )(?<!torno )(?<!contar )(?<!diferente )(?<!diferentes )(?<!longe )(?:de|do)|"
    + _words(
        """
        em da dos das no na nos nas durante entre para pra pro por e tambem so somente apenas agora ok sim isso certo
        venda vendas pedido pedidos total totais resultado resultados faturamento valor quanto quantos quantas
        vendemos vendeu vendi venderam faturamos faturou foi foram tivemos teve houve seria sao era digo dizer
        quero queria preciso gostaria ver veja mostre mostra mostrar liste lista listar consulte consulta consultar
        busque buscar traga traz informe informar diga calcule calcula calcular some soma somar atendidos cancelados
        cancelamentos abertos aberto pendentes finalizados canceladas atendidas abertas finalizadas
        """
    )
    + r"))\s*(?:\b(?:tod[oa]s?\s+)?[oa]s?\s+|\btod[oa]\s+)?$"
)
_AFTER = re.compile(
    r"\s*(?:$|[,.;:?!()\"'“”–—-]|\b(?:"
    + _words(
        """
        a o as os um uma e eu nos no na nas em de do da dos das por para pra pro com que qual quais quanto quanta
        quantos quantas como ate foi foram teve tivemos houve vendemos vendeu vendi venderam faturamos faturou deu
        ficou somou somaram inteiro inteira todo toda todos todas completo completa tambem so somente apenas favor pfv
        pf obrigado obrigada valeu ok la aqui agora se ja pagina pag limite pedido pedidos venda vendas total totais
        faturamento resultado valor atendidos atendidas cancelados canceladas abertos abertas pendentes finalizados
        finalizadas loja lojas unidade empresa mostre mostra liste lista consulte veja quero nao sem
        """
    )
    + r")\b)"
)
# "Na Copa", "no balcão da feira", "durante o inventário": um recorte que a consulta não faz, de tempo ou não.
_WHERE = re.compile(
    r"\b(?:n[ao]s?|durante)\s+(?!(?:noss[ao]s?\s+|minhas?\s+|tod[ao]s?\s+(?:[ao]s?\s+)?|mesm[ao]s?\s+)?(?:⟦|(?:"
    + _words(
        """
        loja lojas unidade unidades filial filiais empresa bling caixa balcao sistema total geral pagina periodo caso
        vendemos vendeu vendi tivemos faturamos fizemos temos quero queremos
        """
    )
    + r")\b))"
)
# Um número solto ligado ao período pode ser outra data: "hoje e 25", "2026 e 25".
_LOOSE_NUMBER = re.compile(
    rf"{_MARK}\s*(?:,\s*)?(?:e|ou|a|ao|x|/)\s*(?:(?:em|de|do|no|o|os)\s+)*'?\d+\b"
    r"(?! (?:pedid|vend|registr|itens|por ))|"
    rf"(?<![\w./-])\d+\s*(?:,\s*)?(?:e|ou|x|/)\s*(?:(?:em|de|do|no|o|os)\s+)*{_MARK}"
)
_SYMBOL = re.compile(rf"[<>+=&*/~]\s*{_MARK}|{_MARK}\s*[<>+=&*/~]")
_FOUR_DIGITS = re.compile(r"(?<!\d)(?:19|20)\d{2}(?!\d)")


def _more_about_time(rest: str) -> bool:
    """A frase, já sem o período, fala de tempo: outro momento, uma ponta aberta, uma exclusão, uma comparação."""
    return any(shape.search(rest) for shape in (_UNDEFINED, _WEEKDAY, _OPEN, _COMPARED, _EXCLUDED))


def _alone(rest: str, dated: bool) -> bool:
    """O período, no lugar de cada marca, é tudo o que a frase diz sobre tempo.

    `dated`: uma data, um mês ou um ano. "Hoje" é solto na frase ("a loja hoje vendeu"), sem palavras certas ao lado.
    """
    if _more_about_time(rest) or any(one.search(rest) for one in (_WHERE, _SYMBOL, _LOOSE_NUMBER, _FOUR_DIGITS)):
        return False
    marks = re.finditer(_MARK, rest) if dated else ()
    return all(_BEFORE.search(rest[: one.start()]) and _AFTER.match(rest, one.end()) for one in marks)


_CORRECTED = re.compile(r"\b(?:quer dizer|alias|corrigindo|correcao|na verdade|ou melhor|digo|e sim|mas sim)\b")
_ONLY_YEAR = re.compile(r"(?<![\w./-])(?:19|20)\d{2}(?![\w/-]|\.\d)")


class Time(Enum):
    NONE = auto()  # a mensagem não fala de tempo
    UNCLEAR = auto()  # fala, e não dá para saber de qual com certeza
    NAMED = auto()
    DATES = auto()


@dataclass(frozen=True)
class When:
    time: Time
    start: date | None = None
    end: date | None = None  # pode vir antes do começo: quem pergunta o que fazer é a consulta
    named: Relative | None = None
    borrowed: str | None = None  # o que veio da consulta anterior


@dataclass(frozen=True)
class _Part:
    """Um pedaço de data como foi escrito. Sem dia, é o mês inteiro; sem mês e dia, o ano inteiro."""

    year: int | None = None
    month: int | None = None
    day: int | None = None

    def bound(self, last: bool) -> date:
        month = self.month or (12 if last else 1)
        day = self.day or (calendar.monthrange(self.year, month)[1] if last else 1)
        return date(self.year, month, day)


def _day(text: str) -> int:
    return 1 if text == "primeiro" else int(text)


def _year(text: str | None) -> int | None:
    return None if text is None else int(text) if len(text) == 4 else 2000 + int(text)


def _part(form: str, found: re.Match) -> _Part:
    one = found.groups()
    if form == "iso":
        return _Part(int(one[0]), int(one[1]), int(one[2]))
    if form == "br":
        return _Part(_year(one[3]), int(one[2]), int(one[0]))
    if form == "month_year":
        return _Part(int(one[1]), int(one[0]))
    if form == "short":
        return _Part(None, int(one[1]), int(one[0]))
    if form == "written":
        return _Part(_year(one[2]), _MONTHS[one[1]], _day(one[0]))
    return _Part(_year(one[1]), _MONTHS[one[0]])


def after_correction(folded: str) -> str:
    """“De 1 a 7, quer dizer, de 1 a 8 de dezembro”: vale o que veio depois, se veio alguma coisa."""
    found = None
    for found in _CORRECTED.finditer(folded):  # noqa: B007 (só o último interessa)
        pass
    left = folded[found.end() :] if found else folded
    return left if re.search(r"\w", left) else folded


def _marked(text: str) -> tuple[str, list[_Part]]:
    parts: list[_Part] = []

    def mark(part: _Part) -> str:
        parts.append(part)
        return f"⟦{len(parts) - 1}⟧"

    for form, shape in _FORMS:
        text = shape.sub(lambda found, form=form: mark(_part(form, found)), text)
    text = _BARE.sub(lambda found: mark(_Part(day=_day(found[1]))), text)

    def pair(found: re.Match) -> str:
        first = mark(_Part(day=_day(found[1])))
        joined = f"{first}{found[2]}{mark(_Part(day=_day(found[3])))}" if found[3] else first
        return f"entre {joined}" if found[0].startswith("entre") else joined

    for shape in (_BARE_PAIR, _BARE_NAMED):
        text = shape.sub(pair, text)
    return text, parts


def _known_as_part(known: tuple[date, date] | None) -> _Part:
    """O ano e o mês da consulta anterior, só quando ela inteira cabe neles."""
    if known is None or known[0].year != known[1].year:
        return _Part()
    return _Part(known[0].year, known[0].month if known[0].month == known[1].month else None)


def read_when(message: str, known: tuple[date, date] | None = None) -> When:
    """O período que a mensagem diz. `known` só completa um ano ou um mês que ela não trouxe."""
    said = _OTHER_SENSE.sub(" ", after_correction(fold(message)))
    text, parts = _marked(said)
    named = [one for one, shape in _NAMED.items() if shape.search(text)]
    years = _ONLY_YEAR.findall(text)
    if not (parts or named or years):
        return When(Time.UNCLEAR if _more_about_time(text) or _FOUR_DIGITS.search(text) else Time.NONE)
    if named:
        # Um nome e uma data, um ano ou outro nome: "hoje e em 2025" são dois períodos.
        one = named[0]
        rest = _INTRODUCES.sub("", _NAMED[one].sub("⟦0⟧", text))
        whole = one is not Relative.TODAY and _PART.search(_SOME_ORDERS.sub(" ", rest))
        alone = len(named) == 1 and not parts and not years and not whole and _alone(rest, dated=False)
        return When(Time.NAMED, named=one) if alone else When(Time.UNCLEAR)
    if not parts:
        return _whole_year(text)
    if any(part.day is None for part in parts) and _PART.search(text):
        return When(Time.UNCLEAR)
    spans = [(int(a), int(b)) for a, b in [*_BETWEEN.findall(text), *_RANGE.findall(text)]]
    in_spans = [number for span in spans for number in span]
    if len(set(in_spans)) != len(in_spans):  # "de 1 a 7 a 9" usa uma marca em duas ligações
        return When(Time.UNCLEAR)
    spans += [(number, number) for number in range(len(parts)) if number not in in_spans]
    lone = int(years[0]) if len(set(years)) == 1 else None
    found = {_resolve(parts[first], parts[last], lone, known) for first, last in spans}
    if len(found) != 1 or None in found or len(set(years)) > 1:
        return When(Time.UNCLEAR)
    rest = _RANGE.sub("⟦0⟧", _BETWEEN.sub("entre ⟦0⟧", text))
    if years:
        # O ano dito à parte completa uma data sem ano. Ligado por um "e", ou junto de uma data completa, é outro.
        if all(part.year for part in parts) or _AND_YEAR.search(rest):
            return When(Time.UNCLEAR)
        rest = _YEAR_APART.sub(" ", rest)
    # "Na semana de 07/12/2026" é a semana daquele dia, e não o dia.
    one_day = not in_spans and all(part.day for part in parts)
    if one_day and _AROUND_A_DAY.search(rest):
        return When(Time.UNCLEAR)
    return found.pop() if _alone(_INTRODUCES.sub("", rest), dated=True) else When(Time.UNCLEAR)


_AROUND_A_DAY = re.compile(rf"\b(?:semana|mes|ano)\s+(?:de\s+|do\s+)?(?:dia\s+)?{_MARK}")
_YEAR_APART = re.compile(rf"(?:\b(?:em|de|do|no|ano)\s+)*{_ONLY_YEAR.pattern}")
_COORDINATES = r"\s*,?\s*(?:\be\b|\bou\b|\bmais\b|\bcom\b)\s*(?:\b(?:em|de|do|no|o|ano|tambem|mes)\b\s*)*"
_AND_YEAR = re.compile(rf"{_MARK}{_COORDINATES}{_ONLY_YEAR.pattern}|{_ONLY_YEAR.pattern}{_COORDINATES}{_MARK}")
_IN_A_YEAR = re.compile(r"\b(?:em|ano(?: de)?|durante) ((?:19|20)\d{2})(?![\w/-])")


def _whole_year(text: str) -> When:
    """“Em 2026” é o ano inteiro. Um número de quatro algarismos em outro lugar pode ser um pedido."""
    found = _IN_A_YEAR.findall(text)
    if len(set(found)) != 1 or _PART.search(text) or len(_ONLY_YEAR.findall(text)) != len(found):
        return When(Time.UNCLEAR)
    rest = _INTRODUCES.sub("", _ONLY_YEAR.sub("⟦0⟧", text))
    if not _alone(rest, dated=True):
        return When(Time.UNCLEAR)
    year = int(found[0])
    return When(Time.DATES, date(year, 1, 1), date(year, 12, 31))


def _resolve(first: _Part, last: _Part, lone: int | None, known: tuple[date, date] | None) -> When | None:
    earlier, borrowed = _known_as_part(known), []
    year = {one for one in (first.year, last.year) if one is not None}
    if not year:
        year = {lone or earlier.year}
        if not lone:
            borrowed.append("ano")
    month = {one for one in (first.month, last.month) if one is not None}
    if not month:
        month = {earlier.month}
        borrowed.insert(0, "mês")
    if None in year | month:
        return None
    ends = []
    for one, its_last in ((first, False), (last, True)):
        # Só o dia pode ficar sem mês, e então o mês é o da outra ponta.
        part = _Part(one.year or max(year), one.month or max(month), one.day)
        try:
            ends.append(part.bound(its_last))
        except ValueError:  # 30 de fevereiro, mês 13: nenhuma data é corrigida
            return None
    if first.year is None and last.year is not None and ends[0] > ends[1]:
        return None  # "28 de dezembro a 3 de janeiro de 2027": falta dizer o primeiro ano
    if last.year is None and first.year is not None and ends[0] > ends[1]:
        return None
    return When(Time.DATES, ends[0], ends[1], borrowed=" e ".join(borrowed) or None)


# --- situações, página e intenção --------------------------------------------------------------

_GROUPS = {
    StatusGroup.OPEN: re.compile(r"\b(?:em aberto|abert[oa]s?|pendentes?)\b"),
    StatusGroup.CANCELLED: re.compile(r"\b(?:cancelad[oa]s?|desfeit[oa]s?|cancelamentos?)\b"),
    StatusGroup.COUNTED: re.compile(r"\b(?:atendid[oa]s?|finalizad[oa]s?|que contam|contam no total|incluid[oa]s?)\b"),
}
# Situações que a consulta não sabe separar. Listar tudo no lugar delas responderia outra pergunta.
_OTHER_STATUS = re.compile(
    r"\b(?:faturad[oa]s?|devolvid[oa]s?|devoluc(?:ao|oes)|em andamento|em digitacao|verificad[oa]s?|"
    r"(?:nao )?pag[oa]s|enviad[oa]s?|entregues?|separad[oa]s?|despachad[oa]s?)\b"
)
_WITHOUT = r"\b(?:sem|nao|menos|exceto|fora|tirando|excluindo|alem d[aeo]s?)\s+(?:contar\s+)?(?:[ao]s?\s+)?"
_ALL = re.compile(r"\btod[ao]s?\b|\bqualquer situacao\b|\bsem separar\b|\bindependente\b")


class Status(Enum):
    NONE = auto()
    UNCLEAR = auto()
    ALL = auto()


def read_status(message: str) -> StatusGroup | Status:
    said = after_correction(fold(message))
    found = [group for group, shape in _GROUPS.items() if shape.search(said)]
    if _OTHER_STATUS.search(said) or len(found) > 1:
        return Status.UNCLEAR
    if found:
        negated = re.search(_WITHOUT + _GROUPS[found[0]].pattern, said)
        return Status.UNCLEAR if negated else found[0]
    return Status.ALL if _ALL.search(said) else Status.NONE


_ORDINALS = ("primeira", "segunda", "terceira", "quarta", "quinta", "sexta", "setima", "oitava", "nona", "decima")
_PAGE = re.compile(rf"\bpag(?:ina|\.)?\s*(?:n(?:umero|[oº.])?\s*)?(\d{{1,5}})\b|\b({'|'.join(_ORDINALS)}) pagina\b")
_ANOTHER_PAGE = re.compile(r"\b(?:proxima|outra|ultima|anterior) pagina\b|\bpagina (?:seguinte|anterior)\b")


def page_agrees(message: str, page: int | None) -> bool:
    """A página proposta é a que foi escrita. Sem nenhuma escrita, é a primeira."""
    said = fold(message)
    if _ANOTHER_PAGE.search(said):  # a conversa não guarda em que página estava
        return False
    found = {int(one) if one else _ORDINALS.index(name) + 1 for one, name in _PAGE.findall(said)}
    return (page or 1) in found if found else page in (None, 1)


def limit_agrees(message: str, limit: int | None) -> bool:
    if limit is None:
        return True
    text, _ = _marked(fold(message))
    return re.search(rf"(?<![\w.,/-]){limit}(?![\w/-]|[.,]\d)", _PAGE.sub("", text)) is not None


_SALES = re.compile(r"\b(?:pedidos?|vend\w+|cancelad[oa]s?|cancelamentos?|em aberto)\b")
_TOTAL = re.compile(
    r"\b(?:tota(?:l|is)|quant[oa]s?|som[ae]\w*|valor(?:es)?|fatur\w+|receitas?|vendemos|vendeu|vendi|resultado)\b"
)


def asks_for_orders(message: str) -> bool:
    return _SALES.search(fold(message)) is not None


def asks_for_a_total(message: str) -> bool:
    return _TOTAL.search(fold(message)) is not None


# --- unidade ---------------------------------------------------------------------------------

_EVERYWHERE = re.compile(
    r"\btod[ao]s (?:as |os )?(?:unidades|lojas|filiais|depositos)\b|\b(?:empresa|loja) (?:toda|inteira)\b|"
    r"\b(?:nas|as) duas\b|\bem tudo\b"
)
_ANOTHER_UNIT = re.compile(
    r"\boutr[ao] (?:unidade|loja|filial|deposito)\b|\b(?:na|da|pra|para a) outra\b(?! \w{4})|\boutra\W*$"
)
_SOME_UNIT = re.compile(r"\b(?:[Uu]nidade|[Ff]ilial|[Ll]oja|[Dd]ep[oó]sito)\s+(?:d[aeo]\s+)?[A-ZÀ-Ú0-9]")


def everywhere(message: str) -> bool:
    return _EVERYWHERE.search(fold(message)) is not None


def another_unit(message: str) -> bool:
    return _ANOTHER_UNIT.search(fold(message)) is not None


def names_a_unit(message: str, names: Sequence[str]) -> bool:
    """A pessoa falou de uma unidade, mesmo que o modelo não tenha notado. Só os nomes que ela alcança."""
    said = fold(message)
    if another_unit(message) or _SOME_UNIT.search(message):
        return True
    where = r"\b(?:n[ao]s?|d[ao]s?|em|de|pr[ao]|para(?: [ao])?|unidade|loja|filial|deposito)\s+"
    return any(re.search(rf"{where}{re.escape(fold(name))}(?!\w)", said) for name in names)


# --- produto ---------------------------------------------------------------------------------

_IS_CODE = (
    r"\b(?:cod(?:igo)?s?|pecas?|ref(?:erencia)?s?|produtos?|itens|item|sku)\b"
    r"[\s.:nº°o“\"']*(?:e |da |do |numero )?[“\"']?"
)


def _listed(words: str) -> frozenset[str]:
    return frozenset(words.split())


_SMALL_WORDS = _listed(
    """
    a o as os um uma uns umas de do da dos das e ou em no na nos nas para pra por com sem ao
    """
)
# O resto de uma pergunta sobre o mesmo produto. Qualquer outra palavra pode ser outro produto.
_ABOUT_THE_SAME = _listed(
    """
    agora ai ainda aqui algum alguma bom boa dia tarde noite ola oi obrigado obrigada valeu certo ok sim nao voce
    voces me mim eu ele ela dele dela deles delas esse essa esses essas este esta isso isto mesmo mesma mesmos que
    qual quais quanto quanta quantos quantas onde como la outra outro outras outros unidade unidades loja lojas
    filial deposito depositos estoque estoques saldo saldos disponivel disponiveis disponibilidade tem temos ha
    existe existem sobrou restam resta falta peca pecas produto produtos item itens codigo descricao preco valor
    custa vender venda consulta consultar consulte ver veja mostra mostre mostrar confere confira conferir
    verifica verifique diga diz informe saber quero preciso queria gostaria pode poderia favor so somente tambem
    toda todas todo todos inteira empresa duas hoje atual atualizado novo nova novamente vez repete repita foi era
    ser sao estao ta seria e pergunta anterior
    """
)


def _words(text: str) -> list[str]:
    return re.findall(r"\w+(?:[.,/-]\w+)*", fold(text))


def _stem(word: str) -> str:
    """Só o plural mais comum: “motores” e “motor”, “borrachas” e “borracha”."""
    if len(word) > 4 and re.search(r"[rzs]es$", word):
        return word[:-2]
    return word[:-1] if len(word) > 3 and word.endswith("s") else word


def code_was_said(code: str, message: str) -> bool:
    """O código como a pessoa escreveu, com os mesmos zeros e hifens. Um número curto pode ser uma quantidade."""
    said = after_correction(fold(message))
    exact = rf"(?<![\w-])(?<!\w[./]){re.escape(fold(code))}(?![\w-]|[./]\w)"
    if re.fullmatch(r"\d{4,}|(?=\D*\d).*[^\d].*", code):
        return re.search(exact, said) is not None
    return re.search(_IS_CODE + exact, said) is not None


_SOME_CODE = re.compile(r"(?<![\w-])(?=[\w-]*\d)(?=[\w-]*[a-z-])[a-z0-9]{2,}(?:-[a-z0-9]+)*(?![\w-])")
_MEASURE = re.compile(r"\d+(?:v|w|kg|g|mm|cm|m|l|a|hz|btus?|x\d+\w*|h|min|o|a?s?)")


def has_a_code(message: str) -> bool:
    """Há algo com cara de código: letras ou hifens com números, e que não é uma medida."""
    text, _ = _marked(fold(message))
    text = re.sub(_MARK, " ", text)
    return any(not _MEASURE.fullmatch(one[0]) for one in _SOME_CODE.finditer(text))


def description_was_said(description: str, message: str, confirmed: Sequence[str] = ()) -> bool:
    """Cada palavra da descrição foi escrita pela pessoa, ou conferida por ela em um arquivo."""
    said = after_correction(fold(message))
    wanted = [_stem(one) for one in _words(description) if one not in _SMALL_WORDS]
    if not any(len(one) > 2 for one in wanted):
        return False
    denied = rf"\bnao (?:e|era|quero|seria|preciso d[aeo]|e [ao])\s+(?:[ao]s? |uma? )?{re.escape(wanted[0])}"
    known = {_stem(one) for text in (said, *confirmed) for one in _words(text)}
    return all(one in known for one in wanted) and re.search(denied, said) is None


def only_the_same_product(message: str, text: str, names: Sequence[str] = ()) -> bool:
    """A mensagem não traz nenhuma palavra que possa ser outro produto, além do anterior e das unidades da pessoa."""
    allowed = {_stem(one) for known in (text, *names) for one in _words(known)}
    left = [one for one in _words(message) if one not in _SMALL_WORDS and one not in _ABOUT_THE_SAME]
    return all(_stem(one) in allowed for one in left)
