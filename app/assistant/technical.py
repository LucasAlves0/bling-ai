"""O que uma mensagem pergunta à base técnica. O modelo propõe os códigos, e aqui cada um é conferido com a mensagem.

A tensão, a revisão, o PNC e as marcas são lidos pela própria aplicação: um deles errado mudaria a resposta de “serve”
para “não serve”. Nada aqui consulta a base.
"""

import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field, fields, replace

from app.assistant import heard
from app.assistant.context import TECHNICAL_FIELDS, Lookup
from app.assistant.phrases import fold
from app.knowledge.answers import About, Asked, Waits, hear
from app.knowledge.contract import normalize
from app.knowledge.lookup import PART_CODES, Shelf

TECHNICAL = "consultar_base_tecnica"
OUT_OF_USE = "A base técnica não tem uma publicação em vigor. Sem ela, não posso dizer nada sobre peças e aparelhos."
WHICH_OTHER = (
    "No lugar de qual peça? Escreva os dois códigos na mesma pergunta, como em “a peça X substitui a peça Y?”. O "
    "sentido da troca muda a resposta."
)
ANOTHER = (
    "Você citou outro código. Para não responder sobre a peça de antes, pergunte de novo com o código da peça e o "
    "modelo do aparelho na mesma mensagem."
)
UNCLEAR = "Não entendi o que procurar na base técnica. Diga o código da peça ou o modelo do aparelho, como na etiqueta."

# Marcas que a pessoa pode citar e a base ainda não ter: ignorá-las faria a resposta falar de outra marca.
COMMON = heard.listed(
    "arno atlas bosch brastemp britania colormaq consul continental dako electrolux elgin esmaltec fischer lg midea "
    "mondial mueller newmaq panasonic philco philips samsung springer suggar wanke"
)
_FITS = re.compile(
    r"(?<!para que )(?<!pra que )\b(?:serve[m]?|servir(?:ia)?|encaixam?|compative(?:l|is)|compatibilidade|"
    r"da certo|funciona[m]? (?:n[oa]s?|com|em)|"
    r"(?:da (?:para|pra)|posso|pode) (?:usar|por|colocar|instalar|montar)(?= .*\d))\b"
)
_SAME = re.compile(
    r"\b(?:equivalentes?|equivalencia|substitu\w+|no lugar d(?:[aeo]s?|ess[ae]|est[ae]|el[ae])|"
    r"alternativas? (?:para|a|d[aeo])|paralel[ao]s?|(?:em vez|ao inves) d(?:[aeo]s?|ess[ae]|est[ae])(?= .*\d))\b"
)
# O sentido de uma troca só vem de uma destas frases, e só se ela couber inteira: os códigos já viraram <1> e <2>, e as
# marcas saíram. Quatro revisões acharam frases que uma leitura por partes confirmava ao contrário. Por isso não se
# amplia esta lista por causa de uma frase: a que não couber mostra o que a base registra e pede os dois códigos.
_NOUN = r"(?:(?:peca|codigo|bomba|placa|original|paralela) )?"
_THE = rf"(?:(?:as?|os?|uma?) )?{_NOUN}"
_CAN = r"(?:(?:eu )?posso|da (?:para|pra)|daria (?:para|pra)|tem como)"
_PUT = r"(?:usar|por|colocar|instalar|montar)"
_SUBSTITUTES = r"(?:substitu(?:i|iria)|(?:pode|poderia|consegue) substituir)"
_INSTEAD = rf"(?:no lugar|em vez|ao inves) d[aeo] {_NOUN}"
_FRAMED = (
    r"(?:(?:e|oi|ola|bom dia|boa tarde|boa noite|por favor|sera que)[,.!]? )*(?:{})(?:,? (?:da|pode|por favor))?[ ?.!]*"
)
_WAYS = tuple(
    _FRAMED.format(one)
    for one in (
        rf"{_THE}<e> {_SUBSTITUTES} {_THE}<s>",
        rf"{_THE}<e> (?:eh|seria|pode ser) (?:uma? |[ao] )?substitut[ao] d[ao] {_NOUN}<s>",
        rf"{_THE}<e> (?:serve|vai|entra|pode ir|pode entrar) no lugar d[ao] {_NOUN}<s>",
        rf"{_CAN} {_PUT} {_THE}<e> {_INSTEAD}<s>",
        rf"{_INSTEAD}<s>,? {_CAN} {_PUT} {_THE}<e>",
        rf"{_CAN} usar {_THE}<e> como substitut[ao] d[ao] {_NOUN}<s>",
        rf"(?:(?:{_CAN}|preciso|quero) )?(?:trocar|substituir) {_THE}<s> (?:por|pel[ao])(?: uma?)? {_NOUN}<e>",
        rf"{_THE}<s> (?:eh|pode ser) (?:substituid|trocad)[ao] (?:por|pel[ao]) {_NOUN}<e>",
        rf"(?:o que|quem|a peca que) substitui {_THE}<s> eh {_THE}<e>",
        rf"eh {_THE}<e> que substitui {_THE}<s>",
    )
)
_FIRST_ENTERS = tuple(re.compile(one.replace("<e>", "<1>").replace("<s>", "<2>")) for one in _WAYS)
_SECOND_ENTERS = tuple(re.compile(one.replace("<e>", "<2>").replace("<s>", "<1>")) for one in _WAYS)
# “O que substitui a X?”: a frase inteira pergunta o que há, sem falar de outra peça.
_ALIKE = r"(?:equivalentes?|equivalencia|substitut[ao]s?|alternativas?|paralel[ao]s?|similar(?:es)?)"
_WHICH = re.compile(
    _FRAMED.format(
        rf"(?:o que|quem|(?:que|qual)(?: peca| codigo)?) {_SUBSTITUTES} {_THE}<1>|"
        rf"(?:o que|(?:que|qual) (?:peca|codigo)) (?:entra|vai|serve|uso|posso usar|da (?:para|pra) (?:usar|por)) "
        rf"{_INSTEAD}<1>|"
        rf"(?:qual|quais|tem|existem?|ha)(?: eh| sao)? (?:(?:[ao]s?|uma?|algum|alguma) )?(?:(?:peca|codigo) )?"
        rf"{_ALIKE} (?:d[aeo]|para(?: [ao])?) {_NOUN}<1>|"
        rf"{_THE}<1>,? (?:tem|possui) (?:(?:uma?|algum|alguma) )?{_ALIKE}"
    )
)
# Só no começo de uma conversa: depois de outra peça, “e substituta da X?” pergunta sobre ela.
_WHICH_SHORT = re.compile(
    rf"(?:(?:e )?{_INSTEAD}<1>|(?:[ao]s? |uma? )?{_ALIKE} (?:d[aeo]|para(?: [ao])?) {_NOUN}<1>)[ ?.!]*"
)
_INSTEAD_OF_IT = re.compile(rf"\b(?:no lugar|em vez|ao inves) d(?:[aeo]s?|ess[ae]|est[ae]) {_NOUN}<1>")
_OPPOSITE = re.compile(r"(?:e )?(?:(?:se for )?[oa]o? )?(?:contrario|inverso|vice[ -]?versa)[ ?.!]*")
_PLACE = re.compile(r"<\d>")
_COMPLETES = heard.listed("a o da do de e eh com em marca peca codigo sim bomba placa tensao")
_IN_IT = re.compile(r"\b(?:n[ao]|d[ao]|para [ao]|em) (?:(?:lavadora|maquina|geladeira|secadora|aparelho|modelo) )?<m>")
_RATED = re.compile(  # só o que a aplicação leu como tensão da pergunta: “380V” continua na frase, e ela não cabe
    r"(?<![\w.,/-])(?:(?:110|115|120|127|220|230|240) ?v(?:olts?)?|\d{2} ?hz)\b"
)
_THE_OTHER_WAY = re.compile(r"\b(?:contrario|vice[ -]?versa|invers[ao])\b")
_ERROR = re.compile(r"\b(?:codigo de erro|codigo de falha|erro|falha|no (?:painel|visor|display))\b")
_TECHNICAL = re.compile(r"\b(?:pnc|base tecnica|etiqueta|modelo|versao|revisao|pecas? (?:d[aeo]|para)|usa qual)\b")
_NOT_TECHNICAL = re.compile(r"\b(?:estoques?|saldos?|precos?|custam?|vendas?|vendemos|vendid[ao]s?|pedidos?|total)\b")
_STOCK = re.compile(r"\b(?:estoques?|saldos?|temos|disponive(?:l|is)|na loja|na prateleira)\b")
_VOLTAGES = re.compile(
    r"\b(?:diferenca|diferente\w*|muda\w*)\b.*\b(?:tensao|tensoes|voltage(?:m|ns)|1[12][07] ?v?|220 ?v?|bivolt)\b"
)
# A pergunta sobre a resposta anterior, e não sobre outra peça.
_SOURCE = re.compile(
    r"\bde onde (?:vem|veio|saiu|voce tirou)\b|\b(?:qual|quais|que)\b[^.?!]{0,30}\b(?:fontes?|manua(?:l|is)|"
    r"referencias?|documentos?)\b[^.?!]{0,40}\b(?:sustenta\w*|comprova\w*|confirma\w*|isso|isto|disso|disto|"
    r"dess[ae] (?:resposta|informacao))\b"
)
_PNC = re.compile(r"\bpnc\W{0,3}(\d[\d .-]{4,20}\d)\b")
_REVISION = re.compile(
    r"\b(?:rev(?:isao)?|versao|ver)\b\W{0,3}(?:numero |n\W{0,2})?"
    r"(?!(?:110|115|120|127|220|230|240) ?v?\b)((?=\w*\d)\w{1,6})\b"
)
_REVISION_LETTER = re.compile(r"\b(?:[Rr]ev(?:is[ãa]o)?|[Vv]ers[ãa]o)\b\W{0,3}([A-Z])\b(?!\w)")
_BARE = re.compile(r"\W*((?=[\w-]*\d)[\w-]{1,6})\W*")
_CODE = re.compile(r"(?<![\w.,/-])(?=[\w-]*\d)[\w-]{4,}(?![\w-]|[.,/]\d)")
_NO_CODE = re.compile(  # uma data, um ano ou uma medida da etiqueta
    r"\d{1,4}[-/]\d{1,2}(?:[-/]\d{1,4})?|(?:19|20)\d\d|\d+(?:v(?:olts?)?|hz|k?w|k?g|[cm]?m|m?l|litros?|rpm|btus?|amp|min)"
)


def asks_if_it_fits(message: str) -> bool:
    return _FITS.search(fold(message)) is not None


def _swaps(text: str, proposed: "Proposed | None" = None) -> bool:
    """Fala de pôr uma peça no lugar de outra. “Trocar” sozinho é o serviço, ou a política de troca da loja; e “trocar a
    bomba da LAV-0012 pela X” fala de uma peça e de um aparelho."""
    if _SAME.search(text):
        return True
    swapped = re.search(r"\btroc\w+\b", text) and re.search(r"\b(?:por|pel[ao])\b", text)
    known = Asked(About.SAME, model=proposed.model, label=proposed.label, error=proposed.error) if proposed else None
    return bool(swapped) and len(_unused(text, known or Asked(About.SAME))) > 1


def asks(message: str) -> bool:
    """Só a base técnica responde a isto. Um código sozinho não basta: pode ser o estoque de um produto."""
    said = fold(message)
    if _VOLTAGES.search(said):  # sem um modelo, quem responde é a orientação geral
        return _CODE.search(re.sub(r"\b\d{3} ?v\b", " ", said)) is not None
    return _swaps(said) or any(shape.search(said) for shape in (_FITS, _ERROR))


def may_ask(message: str) -> bool:
    return asks(message) or _TECHNICAL.search(fold(message)) is not None


def beyond(message: str) -> bool:
    """Pede também o que só a loja sabe."""
    return _NOT_TECHNICAL.search(fold(message)) is not None


_MONEY = re.compile(r"\b(?:precos?|custam?|vendas?|vendemos|vendid[ao]s?|pedidos?|total)\b")


def asks_money(message: str) -> bool:
    return _MONEY.search(fold(message)) is not None


def wants_stock(message: str) -> bool:
    """Também pergunta o que há na loja, das peças que a base apontar."""
    return _STOCK.search(fold(message)) is not None


def asks_source(message: str, earlier: Lookup | None = None) -> bool:
    """“Qual manual sustenta isso?”: quer a prova do que acabou de ser dito. Um código novo já é outra pergunta."""
    text = fold(message)
    return _SOURCE.search(text) is not None and not (earlier and _unused(text, _before(earlier) or Asked(About.FITS)))


@dataclass(frozen=True)
class Proposed:
    """O que o modelo entendeu, ainda sem conferir."""

    about: About
    code: str | None = None
    other: str | None = None
    model: str | None = None
    brand: str | None = None
    label: str | None = None
    error: str | None = None
    words: str | None = None
    is_part: bool = False  # a base conhece `code` como peça


@dataclass(frozen=True)
class Read:
    asked: Asked | None  # nada, se a proposta não está na mensagem
    reused: tuple[str, ...] = ()
    warnings: tuple[str, ...] = field(default=())
    ask: str = UNCLEAR  # o que dizer sem `asked`


def kept(asked: Asked) -> tuple[tuple[str, str], ...]:
    """Os critérios, para a próxima pergunta. Um texto longo demais fica de fora, e não é cortado."""
    found = ((TECHNICAL_FIELDS[one.name], getattr(asked, one.name)) for one in fields(asked))
    return tuple((name, str(value)) for name, value in found if value and len(str(value)) <= 60)


def _before(lookup: Lookup | None) -> Asked | None:
    if lookup is None:
        return None
    if lookup.tool != TECHNICAL:  # “e ela serve na LAV-0012?”, depois de procurar um produto pelo código
        return Asked(About.FITS, part=lookup.text) if lookup.by == "codigo" and lookup.text else None
    said = dict(lookup.technical)
    try:
        about = About(said.pop("assunto"))
    except (KeyError, ValueError):
        return None
    names = {kept_as: name for name, kept_as in TECHNICAL_FIELDS.items()}
    return Asked(about, **{names[name]: value for name, value in said.items()})


def _spelled(code: str) -> str:
    """O código com qualquer espaço ou hífen no meio: uma etiqueta é copiada em grupos. “AFT-900/2” não é a AFT-900."""
    return rf"(?<!\w)(?<!\w-){r'[\s./-]*'.join(map(re.escape, normalize(code).lower()))}(?!\w|[-/]\w|\.\w{{1,3}}(?!\w))"


def _was_said(code: str, message: str, confirmed: Collection[str]) -> bool:
    if any(normalize(one) == normalize(code) for one in confirmed):
        return True
    return len(normalize(code)) > 3 and re.search(_spelled(code), fold(message)) is not None


def _only_a_label(text: str, proposed: "Proposed") -> bool:
    """Se o código é a resposta à pergunta sobre a etiqueta. “E a 0012345679, 127V, serve?” já é sobre outra peça."""
    named = re.search(
        rf"\b(?:a|as|o|uma?|ess[ae]|est[ae]|outra|peca|bomba|placa) {_spelled(proposed.code or '')}", text
    )
    return not (proposed.is_part or named or "peca" in text or _swaps(text) or _FITS.search(text))


def _place(code: str | None, text: str) -> int:
    found = re.search(_spelled(code), text) if code and normalize(code) else None
    return found.start() if found else -1


def understood(
    message: str,
    proposed: Proposed,
    earlier: Lookup | None,
    brands: Collection[str],
    confirmed: Collection[str] = (),
    first: bool | None = None,
) -> Read:
    """A pergunta que vale. `earlier` só vem quando a mensagem continua uma consulta.

    `first`: a conversa ainda não tinha uma consulta. O modelo pode errar ao dizer que a mensagem é um assunto novo.
    """
    first = earlier is None if first is None else first
    first = first and not confirmed and not (proposed.code and proposed.other)  # nem outra peça, em uma foto
    text, before = fold(message), _before(earlier)
    waits = earlier.waits if earlier and earlier.tool == TECHNICAL else None
    if waits == Waits.LABEL and proposed.code and not proposed.label and _only_a_label(text, proposed):
        proposed = replace(proposed, code=None, label=proposed.code)  # a resposta à nossa pergunta sobre a etiqueta
    for one in (proposed.code, proposed.other, proposed.model, proposed.label):
        if one and not _was_said(one, message, confirmed) and not _repeats(one, before):
            return Read(None)
    again = before or Asked(proposed.about)
    new_error = proposed.error if proposed.error != again.error else None
    if new_error and not re.search(rf"(?<!\w){re.escape(fold(new_error))}(?!\w)", text):
        return Read(None)
    new_words = proposed.words if proposed.words != again.words else None
    if new_words and not heard.description_was_said(new_words, message, tuple(confirmed)):
        return Read(None)
    named = fold(proposed.brand).replace(" ", "-") if proposed.brand else None  # uma que a base ainda não tem
    spoken = hear(message, {*brands, *COMMON, *([named] if named else [])}, only_volts=waits == Waits.LABEL)
    differs = _VOLTAGES.search(text) is not None
    if spoken.doubtful and not differs:
        return Read(None)
    brand, part_brand = _whose(text, spoken.brands, proposed)
    if waits == Waits.PART_BRAND and brand and not part_brand:
        brand, part_brand = None, brand
    about = About.VOLTAGE if differs else _about(text, proposed, before)
    if about in (About.SAME, About.PART) and brand and not part_brand:
        brand, part_brand = None, brand
    pair = _Pair(proposed.code, part_brand=part_brand)
    if (
        before and before.about is about is About.SAME and before.other and _THE_OTHER_WAY.search(text)
    ):  # “e o contrário?”
        before = replace(
            before, part=before.other, other=before.part, part_brand=before.other_brand, other_brand=before.part_brand
        )
    said = _written(text, proposed.code, proposed.other)
    if not said and before and before.about is About.SAME:  # escrita, mesmo que o modelo não a tenha apontado
        said = _written(text, before.part, before.other)
    if about is About.SAME and said:
        phrase = _Phrase(message, spoken.brands, proposed.model)
        found = phrase.two(*said) if len(said) == 2 else phrase.one(said[0], part_brand, before, first)
        if found is None:
            return Read(None, ask=WHICH_OTHER)
        pair, brand = found, None
    elif about is About.SAME and (proposed.code or before and before.part):  # nenhuma peça escrita
        if any(one and not _repeats(one, before) for one in (proposed.code, proposed.other)):
            return Read(None, ask=WHICH_OTHER)  # outra peça, que só está em uma foto
        # O par inteiro: o modelo não troca nem tira uma peça. O sentido de antes só continua se a mensagem apenas
        # completa a pergunta, com uma marca ou uma tensão, ou se ela é “e o contrário?” e nada mais.
        # Um código conferido em uma foto também não diz quem entra: sem uma conversa sobre troca, falta escrevê-lo.
        completes = _Phrase(message, spoken.brands, None).only_completes()
        if not before or before.about is not About.SAME or not (before.other or completes):
            return Read(None, ask=WHICH_OTHER)
        same_way = completes or _OPPOSITE.fullmatch(text) is not None
        pair = _Pair(None, part_brand=part_brand, mutual=None if same_way else "sim")
    now = Asked(
        about, pair.part, pair.other, proposed.model, brand, pair.part_brand,
        _label(text, proposed), _revision(message, text, waits),
        None if about is About.FITS and _of_the_part(text, spoken.voltage, proposed) else spoken.voltage,
        spoken.category, proposed.error, proposed.words, pair.other_brand, pair.mutual,
    )  # fmt: skip
    if before is None:
        return Read(now, warnings=_left_out(text, now))
    found = _joined(text, now, before)
    if found.asked and not _written(text, *_codes(found.asked)) and _unused(text, found.asked):
        # A mensagem só traz um código que ninguém apontou: a resposta seria sobre outra peça.
        return Read(None, ask=ANOTHER)
    return found


def _codes(asked: Asked) -> tuple[str | None, ...]:
    return asked.part, asked.other, asked.model, asked.label


def _written(text: str, *codes: str | None) -> list[str]:
    return sorted((one for one in codes if one and _place(one, text) >= 0), key=lambda one: _place(one, text))


def _repeats(code: str, before: Asked | None) -> bool:
    known = _codes(before) if before else ()
    return any(one and normalize(one) == normalize(code) for one in known)


def _about(text: str, proposed: Proposed, before: Asked | None) -> About:
    """O verbo da pessoa decide, quando há um. Sem ele, vale o que o modelo entendeu."""
    fits, same = _FITS.search(text), _swaps(text, proposed)
    if same and (not fits or proposed.about is About.SAME):
        return About.SAME
    if fits:
        return About.FITS
    if before and not (proposed.code or proposed.model or proposed.error or proposed.words):
        return before.about  # a mensagem só completa a pergunta anterior
    return proposed.about


def _whose(text: str, brands: Collection[str], proposed: Proposed) -> tuple[str | None, str | None]:
    """(a do aparelho ou a única, a da peça). Uma marca é do código que vem logo antes dela."""
    part, model = _place(proposed.code, text), _place(proposed.model, text)
    whole, of_part = set(), set()
    plain = re.sub(r"[^a-z0-9]", " ", text)
    for brand in brands:
        for found in re.finditer(rf"\b{re.escape(brand.replace('-', ' '))}\b", plain):
            follows_part = -1 < part < found.start() and not part < model < found.start()
            (of_part if follows_part else whole).add(brand)
    return (whole.pop() if len(whole) == 1 else None), (of_part.pop() if len(of_part) == 1 else None)


@dataclass(frozen=True)
class _Pair:
    """`part` entraria no lugar de `other`. Com `mutual`, a frase não disse qual, e só vale se os dois lados valerem."""

    part: str | None
    other: str | None = None
    part_brand: str | None = None
    other_brand: str | None = None
    mutual: str | None = None


class _Phrase:
    """Uma frase sobre troca. Quem diz qual peça entra no lugar de qual é ela, e nunca o modelo."""

    def __init__(self, message: str, brands: Collection[str], model: str | None) -> None:
        self.text = fold(message)
        self._said = fold(re.sub(r"\b[éÉ]\b", " eh ", message))
        self._brands, self._model = brands, model

    def _marked(self, *codes: str) -> str:
        """A frase com <1> e <2> no lugar dos códigos, sem as marcas, o aparelho e o que se copia da etiqueta."""
        text = self._said
        for place, code in enumerate(codes, 1):
            text = re.sub(_spelled(code), f" <{place}> ", text)
        if self._model:
            text = re.sub(_spelled(self._model), " <m> ", text)
        text = " ".join(re.sub(r"[\"'“”‘’()*]", " ", text).split())
        for brand in self._brands:
            name = "[ -]".join(map(re.escape, brand.split("-")))
            text = re.sub(rf"\b{name} (?=<)", "", text)  # “no lugar da Syn Alfa <2>”
            text = re.sub(rf"\b(?:d[aeo] )?{name}\b", " ", text)
        for noise in (_IN_IT, _RATED):
            text = noise.sub(" ", " ".join(text.split()))
        return re.sub(r" (?=[,.!?;:])", "", " ".join(text.split()))

    def only_completes(self, *codes: str) -> bool:
        """Se a frase só traz o que faltava à pergunta anterior, e nada sobre a troca."""
        return {*re.findall(r"[\w-]+", _PLACE.sub(" ", self._marked(*codes)))} <= _COMPLETES

    def two(self, first: str, second: str) -> "_Pair":
        """As duas peças escritas, na ordem em que aparecem."""
        begin, start = _place(first, self.text), _place(second, self.text)
        plain = re.sub(r"[^a-z0-9]", " ", self.text)
        said: tuple[set[str], set[str]] = set(), set()
        for brand in self._brands:
            for found in re.finditer(rf"\b{re.escape(brand.replace('-', ' '))}\b", plain):
                if found.end() + 1 == start:  # “no lugar da Syn Alfa 001”: escrita antes do código, é dele
                    said[1].add(brand)
                elif found.start() > begin or found.end() + 1 == begin:
                    said[found.start() > start].add(brand)
        one, other = (
            (code, own.pop() if len(own) == 1 else None) for code, own in zip((first, second), said, strict=True)
        )
        marked = self._marked(first, second)
        enters = any(one.fullmatch(marked) for one in _FIRST_ENTERS)
        leaves = any(one.fullmatch(marked) for one in _SECOND_ENTERS)
        if leaves and not enters:
            one, other = other, one
        return _Pair(one[0], other[0], one[1], other[1], None if enters is not leaves else "sim")

    def one(self, code: str, brand: str | None, before: Asked | None, first: bool) -> "_Pair | None":
        """Uma peça só na frase. A outra é a da conversa, ou é o que a pessoa quer saber. None: falta dizer qual é.

        O sentido só se confirma com as duas escritas na mesma frase. “Ela”, “essa” e “a outra” podem ser qualquer uma,
        e cada revisão achou outra frase em que ler o pronome confirmava a troca contrária. Aqui a resposta mostra o que
        a base registra, com quem entra e quem sai, e pede os dois códigos.
        """
        marked = self._marked(code)
        known = [(before.other, before.other_brand), (before.part, before.part_brand)] if before else []
        brand = brand or next((own for one, own in known if one and normalize(one) == normalize(code)), None)
        if _INSTEAD_OF_IT.search(marked):  # “e no lugar da Z?” fala da peça que entraria
            known.reverse()
        partner = next(((one, own) for one, own in known if one and normalize(one) != normalize(code)), None)
        if _WHICH.fullmatch(marked) or first and _WHICH_SHORT.fullmatch(marked):
            return _Pair(code, part_brand=brand)
        return _Pair(code, partner[0], brand, partner[1], "sim") if partner else None


async def settled(message: str, shelf: Shelf, proposed: Proposed) -> Proposed:
    """“No lugar da X, dá para pôr a Y?” fala de duas peças. Quem consulta às vezes diz que uma delas é o aparelho, ou
    deixa uma de fora.

    Sem isto, a pergunta viraria “o que substitui a Y?”, e a troca registrada no sentido contrário pareceria um sim.
    """
    text = fold(message)
    if proposed.code and await shelf.by_code(proposed.code, PART_CODES):
        proposed = replace(proposed, is_part=True)
    if proposed.other and not proposed.code:
        proposed = replace(proposed, code=proposed.other, other=None)

    async def is_a_model(code: str) -> bool:
        return bool(await shelf.by_code(code, ("model",)))

    if not proposed.code:  # a única peça da frase, dita como outra coisa: sem isto, a resposta falaria só da anterior
        about = About.SAME if _swaps(text) else proposed.about
        for name in ("model", "label", "error"):
            one = getattr(proposed, name)
            if one and await shelf.by_code(one, PART_CODES) and not await is_a_model(one):
                return replace(proposed, about=about, code=one, is_part=True, **{name: None})
        return proposed
    if proposed.other or not _swaps(text):
        return proposed
    if proposed.model and not await is_a_model(proposed.model) and await shelf.by_code(proposed.model, PART_CODES):
        return replace(proposed, about=About.SAME, other=proposed.model, model=None)
    if _about(text, proposed, None) is not About.SAME:
        return proposed
    label, error = [  # uma peça dita como etiqueta ou como erro sumiria da pergunta
        None if one and await shelf.by_code(one, PART_CODES) else one for one in (proposed.label, proposed.error)
    ]
    proposed = replace(proposed, label=label, error=error)
    known = Asked(
        About.SAME, proposed.code, model=proposed.model, label=label, error=error,
        revision=_revision(message, text, None),
    )  # fmt: skip
    for code in _unused(text, known):
        if not await is_a_model(code):  # também uma peça que a base não tem: sobre ela, a resposta é que não há prova
            return replace(proposed, about=About.SAME, other=code)
    return proposed


def _of_the_part(text: str, voltage: str | None, proposed: Proposed) -> bool:
    """“A bomba 001 127V serve na LAV-0012?” diz a tensão da peça, e a pergunta sobre a do aparelho continua aberta."""
    part, model = _place(proposed.code, text), _place(proposed.model, text)
    if voltage is None or part < 0 or model < 0:
        return False
    found = re.search(r"\b(?:110|115|120|127|220|230|240)\s*v|\bbivolt\b", text)
    return found is not None and part < found.start() < model


def _label(text: str, proposed: Proposed) -> str | None:
    found = _PNC.search(text)
    return re.sub(r"[ .-]", "", found[1]) if found else proposed.label


def _revision(message: str, text: str, waits: str | None) -> str | None:
    if found := _REVISION.search(text):
        return found[1].upper()
    if found := _REVISION_LETTER.search(message):
        return found[1]
    bare = _BARE.fullmatch(text) if waits == Waits.LABEL else None
    return bare[1].upper() if bare and len(bare[1]) <= 3 and bare[1] not in {"110", "127", "220"} else None


_NAMES = {
    "part": "peça", "model": "modelo", "brand": "marca", "part_brand": "marca da peça", "label": "etiqueta",
    "revision": "revisão", "voltage": "tensão", "category": "aparelho", "error": "código de erro",
}  # fmt: skip


def _joined(text: str, now: Asked, before: Asked) -> Read:
    """O que a mensagem disse, com o que a pergunta anterior já dizia. Outro aparelho não herda a etiqueta deste."""
    skipped = set()
    if now.model and normalize(now.model) != normalize(before.model or ""):
        skipped |= {"label", "revision", "voltage", "category", "brand"}
    if now.part and normalize(now.part) != normalize(before.part or ""):
        skipped |= {"part_brand"}
    if now.other and normalize(now.other) != normalize(before.other or ""):
        skipped |= {"other_brand"}
    if now.about is not before.about:
        skipped |= {"other", "other_brand", "mutual", "error", "words"}
    if now.about is About.SAME and before.about is not About.SAME:
        skipped |= {"brand"}  # era a do aparelho, e não a da peça
    if now.about is About.SAME and now.part:  # o par já foi lido inteiro, com a pergunta anterior
        skipped |= {"other", "other_brand", "mutual", "part_brand"}
    values, reused = {}, []
    for one in fields(Asked):
        said, known = getattr(now, one.name), getattr(before, one.name)
        if said is None and known is not None and one.name not in skipped:
            values[one.name] = known
            if one.name in _NAMES:
                reused.append(_NAMES[one.name])
    whole = replace(now, **values)
    if whole.part or whole.model:
        whole = replace(whole, words=now.words)
    return Read(whole, tuple(reused), _left_out(text, whole))


def _unused(text: str, asked: Asked) -> list[str]:
    used = {normalize(one) for one in (*_codes(asked), asked.error, asked.revision) if one}
    found = dict.fromkeys(
        one[0].upper()
        for one in _CODE.finditer(_PNC.sub(" ", text))
        if not _NO_CODE.fullmatch(one[0]) and normalize(one[0]) not in used
    )
    return [one for one in found if not any(normalize(one) in code for code in used)]


def _left_out(text: str, asked: Asked) -> tuple[str, ...]:
    """Um código escrito e não usado muda a resposta que a pessoa acha que recebeu."""
    left = _unused(text, asked)
    return (f"Não usei: {', '.join(left[:3])}. Pergunte sobre um código por vez.",) if left else ()


def criteria(asked: Asked) -> list[tuple[str, str]]:
    """O que foi usado, como a pessoa pode conferir."""
    other = "outra peça" if asked.mutual else "no lugar da peça"
    shown: Mapping[str, str] = _NAMES | {"other": other, "other_brand": "marca dela", "words": "texto"}
    volts = {"127V": "127 V", "220V": "220 V"}
    found = []
    for one in fields(asked):
        if one.name in shown and (value := getattr(asked, one.name)):
            if one.name.endswith("brand"):
                value = " ".join(word.capitalize() for word in value.split("-"))
            elif one.name == "category":
                continue
            found.append((shown[one.name][0].upper() + shown[one.name][1:], volts.get(value, value)))
    return found
