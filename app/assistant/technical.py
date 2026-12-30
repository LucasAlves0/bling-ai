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
# O sentido de uma troca só vem de uma destas construções, e só se o resto da frase não disser mais nada: as palavras
# que sobram precisam estar em `_PLAIN`. Os códigos já viraram <1> e <2>, e as marcas saíram. O que não couber fica sem
# sentido, e a resposta só confirma o que valer nos dois. Três revisões acharam frases que uma lista de exceções deixava
# passar para a troca contrária: aqui, a frase desconhecida é a que não confirma.
_NOUN = (  # o nome da peça, entre o artigo e o código. Uma palavra qualquer não serve: “no lugar dessa uso <2>”
    r"(?:(?:pecas?|codigos?|referencia|ref|modelo|bombas?|eletrobombas?|placas?|modulos?|borrachas?|gaxetas?|resistencias?|"
    r"termostatos?|sensor(?:es)?|correias?|mangueiras?|filtros?|motor(?:es)?|compressor(?:es)?|capacitor(?:es)?|valvulas?|"
    r"atuador(?:es)?|tampas?|reles?|interruptor(?:es)?|pressostatos?|rolamentos?|timer|original|paralela|nova|velha|"
    r"antiga)(?: d[aeo] [a-z]+)? )*"
)
_THE = rf"(?:(?:as?|os?|uma?|ess[ae]|est[ae]|minha|meu|sua|seu) )?{_NOUN}"
_INSTEAD_OF = rf"\b(?:no lugar|em vez|ao inves) d(?:[aeo]s?|ess[ae]|est[ae]) {_NOUN}"
_SWAP = (  # o verbo: “veio na troca pela X” não diz quem entra
    r"\b(?:tro(?:car|caria|cou|co|cam|camos|caram|cando|cad[ao]s?|que[im]?)|substitu(?!t|ic)\w+|"
    r"(?<!> )(?<!\ba )(?<!\b[nd]a )(?<!\buma )troca)\b"
)
_BY = r"(?:por|pel[ao]s?) "
_WHO = r"\b(?:que|quem|qual)(?: (?:peca|codigo|outra))? substitu(?:i|em|iria) "
_THIS = r"\bd?(?:ess|est)[ae] "  # “precisa da X. No lugar dessa Y pode?”: “dessa” é a X ou a Y?
_IS = r"(?:eh|seria|sera|pode ser) "  # `_marked` escreve “é” como “eh”: “substitui a X e a Y” pede as duas
_SUBSTITUTES = r"(?:substitu(?:i|em|iria)|(?:pode|poderia|consegue) substituir)(?: (?:bem|mesmo|sim))?"
# O que pode sobrar da frase, em volta de cada construção. Uma negação, um “ou”, outro verbo ou outro código não estão
# em nenhuma. As que dizem sozinhas o sentido (“no lugar da X”, “trocar a X pela Y”) aceitam mais. Em “trocar pela Y”, a
# frase não diz o que sai: “uso a X e troco pela Y” e “vou de X e troco pela Y” são o contrário de “a X, troco pela Y?”.
_COURTESY = heard.listed(
    """
    a as o os um uma da daria que se eu a gente nos voce voces me ele ela essa esse esta este e eh oi ola bom boa dia
    tarde noite sera acho entao ai aqui la agora hoje ja tambem bem mesmo sim certo ne ta ok beleza amigo moca moco
    pessoal alguem sabe diz diga posso pode podem podemos poderia ser peca codigo bomba placa original paralela volts
    """
)
_USING = _COURTESY | heard.listed(
    """
    de do dos das em no na para pra por usar uso usa use ponho poe colocar coloco coloca instalar instalo montar monto
    entra entrar serve servir serviria resolve funciona funcionaria encaixa encaixar equivalente compativel igual seria
    foi rola problema risco pro lavadora maquina geladeira secadora fogao aparelho
    """
)
_TALK = _USING | heard.listed(
    """
    minha meu sua seu uns umas saber queria quero preciso precisa precisava gostaria so deu tem como vou vai vamos
    vender vendo pega loja balcao cliente compra comprar pecas gentileza favor
    """
)
# “A original é a X, posso pôr no lugar dela?”: a X é a que já está no aparelho. Aqui, só um verbo, e um de pôr.
_PUTTING = _USING - heard.listed("eh foi seria ser original uso usa")
_VERB = _SWAP.replace(r"|(?<!> )(?<!\ba )(?<!\b[nd]a )(?<!\buma )troca)\b", r")\b")  # “vai a X em troca pela Y”
_FOR_IT = rf"\bno lugar (?:del[ae]|(?:dess[ae]|dest[ae])\b(?! {_NOUN}<1>))"


def _shapes(*known: tuple[str, frozenset[str]]) -> tuple[tuple[re.Pattern[str], frozenset[str]], ...]:
    return tuple((re.compile(shape), around) for shape, around in known)


_FIRST_ENTERS = _shapes(
    (rf"{_INSTEAD_OF}<2>", _TALK),
    (rf"<1>(?: el[ae])? (?:(?:eh )?que )?(?:(?:nao|tambem|ja|bem) )?{_SUBSTITUTES} {_THE}<2>(?! {_BY})", _USING),
    (rf"<1>,? (?:(?:{_IS}|e )|(?:serve )?(?:como|de) )(?:(?:a|uma|boa) )*substitut[ao] d[aeo]s? {_NOUN}<2>", _USING),
)
_SECOND_ENTERS = _shapes(
    (rf"{_INSTEAD_OF}<1>", _TALK),
    (rf"{_WHO}{_THE}<1>[,?:]? (?:{_IS})?{_THE}<2>", _COURTESY),
    (rf"{_SWAP} {_THE}<1>,? {_BY}{_THE}<2>", _TALK),
    (rf"<1>(?P<gap>(?:(?!\beh?\b)[^.!?;<])*) {_VERB} {_BY}{_THE}<2>", _COURTESY),
    (rf"\bsubstitut[ao] d[aeo]s? {_NOUN}<1>,? {_IS}{_THE}<2>", _COURTESY),
    # “Acabou a X. A Y substitui?”
    (
        rf"<1>[.!?;,] (?:(?:e|sera que) )*{_THE}<2> substitu(?:i|iria)(?: (?:el[ae]|ess[ae]|bem|mesmo))?\W*$",
        _COURTESY,
    ),
)
# Com uma peça só na frase: ela entra, ela sai, ou a pessoa quer saber qual é a outra.
_IT_ENTERS = _shapes(
    (rf"{_VERB}(?: (?:el[ae]|ess[ae]|est[ae]))? {_BY}{_THE}<1>", _COURTESY),
    (rf"^\W*(?:(?:e|entao|sera que) )*{_THE}<1> substitu(?:i|iria)(?: (?:el[ae]|ess[ae]|bem|mesmo))*\W*$", _COURTESY),
    # O código é quem entra, na mesma oração: em “precisa da X, ela entra no lugar dela?”, “ela” pode ser qualquer uma.
    (rf"<1>(?P<alone>[^.,!?;:]*) {_FOR_IT}", _PUTTING),
    (rf"{_FOR_IT}(?P<alone>[^.!?;:]*)<1>", _PUTTING),
)
_IT_LEAVES = _shapes(
    (rf"{_INSTEAD_OF}<1>", _TALK),
    (rf"{_SWAP} {_THE}<1> {_BY}(?:el[ae]|ess[ae]|est[ae])\b", _TALK),
    (rf"\bel[ae] (?:(?:nao|tambem|ja|bem) )?{_SUBSTITUTES} {_THE}<1>(?! {_BY})", _USING),
)
_ALIKE = r"(?:equivalentes?|equivalencia|substitut[ao]s?|alternativas?|paralel[ao]s?|similar(?:es)?)"
_WHICH = re.compile(
    rf"{_WHO}{_THE}<1>|\b(?:que|quem|quais|qual)(?: [a-z]+){{0,4}} {_INSTEAD_OF}<1>|"
    rf"\b{_ALIKE} (?:d[aeo]s?|para) {_THE}<1>|"
    rf"\b(?:qual|quais|tem|existem?|ha)\b(?:(?! (?:como|de|por)\b)[^.!?;<]){{0,20}} {_ALIKE} a {_NOUN}<1>|"
    rf"^\W*{_ALIKE} {_THE}<1>\W*$|<1>,? (?:tem|existem?|ha|possui)(?: (?!como|de|por)[a-z]+){{0,2}} {_ALIKE}\b|"
    rf"\b(?:trocar|troco|substituir|substituo) {_THE}<1>(?! {_BY})"
)
_ABOUT_IT = re.compile(r"\b(?:d?el[ae]|isso|(?:ess|est)[ae](?!(?: [a-z]+){0,2} <1>))\b")  # a peça de que se falava
_POLITE = re.compile(
    r"\b(?:d(?:a|aria|eu) (?:para|pra)|por (?:favor|gentileza)|tem (?:como|problema|risco)(?: (?:em|se))?|"
    r"(?:queria|quero|gostaria de) saber)\b"
)
_PRONOUN = re.compile(r"\b(?:el[ae]|(?:ess|est)[ae](?! <1>))\b")
_ACTS = re.compile(
    r"\b(?:us(?:ar|e)|p(?:or|onho|oe)|coloc(?:o|a|ar)|instal(?:o|ar)|mont(?:o|ar)|entr(?:a|ar)|serv(?:e|ir|iria)|"
    r"resolve|funciona(?:ria)?|encaixa(?:r)?)\b"
)
_PLACE = re.compile(r"<\d>")
_COMPLETES = heard.listed("a o da do de e eh marca peca codigo essa esse esta sim bomba placa")
_IN_IT = re.compile(r"\b(?:n[ao]|d[ao]|para [ao]|em) (?:(?:lavadora|maquina|geladeira|secadora|aparelho|modelo) )?<m>")
_RATED = re.compile(r"\b\d{2,3} ?(?:v|volts|hz)\b")
_ASIDE = re.compile(r"\b(?:em vez|ao inves) de comprar (?:uma? )?(?:outr[ao]|nov[ao])\b")
# A peça que falta é a que sai: “acabou a X, substitui a Y?” não pergunta se a X entra.
_GONE = re.compile(
    rf"\b(?:acab(?:ou|aram)|(?:na |em )?falt(?:a|ou|ando)(?: d[aeo])?|queimou|quebrou|(?:estou |to )?sem|"
    rf"nao (?:tenho|temos|tem|achei|acho|tinha)(?: mais)?) {_THE}(?=<(?P<before>\d)>)|"
    r"<(?P<after>\d)> (?:que )?(?:queimou|quebrou|acabou|faltou|parou|(?:esta|ta) em falta)\b"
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
) -> Read:
    """A pergunta que vale. `earlier` só vem quando a mensagem continua uma consulta."""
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
        found = phrase.two(*said) if len(said) == 2 else phrase.one(said[0], part_brand, before)
        if found is None:
            return Read(None, ask=WHICH_OTHER)
        pair, brand = found, None
    elif about is About.SAME and before and before.about is About.SAME and before.part:
        pair = _Pair(None, part_brand=part_brand)  # o par da conversa, inteiro: o modelo não troca nem tira uma peça
    now = Asked(
        about, pair.part, pair.other, proposed.model, brand, pair.part_brand,
        _label(text, proposed), _revision(message, text, waits),
        None if _of_the_part(text, spoken.voltage, proposed) else spoken.voltage,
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

    def _marked(self, *codes: str) -> tuple[str, set[str]]:
        """A frase com <1> e <2> no lugar dos códigos, <m> no do aparelho e sem as marcas; e as peças em falta."""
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
        text = " ".join(text.split())
        gone = {found["before"] or found["after"] for found in _GONE.finditer(text)}
        text = _GONE.sub(lambda one: f"<{one['after']}>" if one["after"] else "", text)
        return re.sub(r" (?=[,.!?;:])", "", " ".join(text.split())), gone

    @staticmethod
    def _reads(marked: str, shapes: Collection[tuple[re.Pattern[str], frozenset[str]]], unclear: bool = False) -> bool:
        """`unclear`: um “dessa” pode não ser a peça escrita ao lado, e a frase precisa ser ainda mais simples."""
        for shape, around in shapes:
            if found := shape.search(marked):
                named = found.groupdict()
                between = named.get("gap") or named.get("alone") or ""
                rest = f"{marked[: found.start()]} {between} {marked[found.end() :]}"
                if "alone" in named and (
                    _PRONOUN.search(marked.replace(found[0], f"<1>{between}"))
                    or len(_ACTS.findall(_POLITE.sub(" ", marked))) > 1
                ):
                    continue
                if _is_plain(_POLITE.sub(" ", rest), around & _USING if unclear else around):
                    return True
        return False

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
        marked, gone = self._marked(first, second)
        once = marked.count("<1>") == marked.count("<2>") == 1
        this = re.search(rf"{_INSTEAD_OF}<1>", marked) and re.search(rf"\bd(?:ess|est)[ae] {_NOUN}<1>", marked)
        broken = re.search(r"<1>.*[.!?;].*<2>", marked)
        if re.search(rf"\bd(?:ess|est)[ae] {_NOUN}<2>", marked) or this and broken:
            once = False
        enters = once and "1" not in gone and self._reads(marked, _FIRST_ENTERS)
        leaves = once and "2" not in gone and self._reads(marked, _SECOND_ENTERS, unclear=bool(this))
        if leaves and not enters:
            one, other = other, one
        return _Pair(one[0], other[0], one[1], other[1], None if enters is not leaves else "sim")

    def one(self, code: str, brand: str | None, before: Asked | None) -> "_Pair | None":
        """Uma peça só na frase. A outra é a da conversa, ou é o que a pessoa quer saber. None: falta dizer qual é."""
        marked, gone = self._marked(code)
        if before and before.about is About.SAME and before.other and _is_plain(marked, _COMPLETES):
            pair = {normalize(before.part or ""), normalize(before.other)}
            if normalize(code) in pair:  # só completa a pergunta, com a marca de uma das duas
                mine = normalize(code) == normalize(before.part or "")
                return _Pair(
                    before.part, before.other, brand if mine and brand else before.part_brand,
                    before.other_brand if mine or not brand else brand, before.mutual,
                )  # fmt: skip
        known = [(before.other, before.other_brand), (before.part, before.part_brand)] if before else []
        brand = brand or next((own for one, own in known if one and normalize(one) == normalize(code)), None)
        once = marked.count("<1>") == 1
        enters = once and not gone and self._reads(marked, _IT_ENTERS)
        leaves = once and self._reads(marked, _IT_LEAVES)
        if leaves:  # “e no lugar da Z?” fala da peça que entraria
            known.reverse()
        partner = next(((one, own) for one, own in known if one and normalize(one) != normalize(code)), None)
        alone = _Pair(code, part_brand=brand)
        unclear = partner is not None and re.search(rf"{_THIS}{_NOUN}<1>", marked) is not None
        if unclear and not (
            enters and re.search(rf"{_FOR_IT}|{_BY}{_THE}<1>", marked)
        ):  # “essa X entra no lugar dela?”
            return _Pair(code, partner[0], brand, partner[1], "sim")
        if _WHICH.search(marked) and not (enters or leaves or partner and _ABOUT_IT.search(marked)):
            return alone
        if partner is None:
            return alone if any(shape.search(marked) for shape, _ in _IT_LEAVES) and not enters else None
        if leaves and not enters:
            return _Pair(partner[0], code, partner[1], brand)
        return _Pair(code, partner[0], brand, partner[1], None if enters and not leaves else "sim")


def _is_plain(text: str, words: Collection[str]) -> bool:
    """Se o que sobrou da frase não diz mais nada sobre a troca."""
    for noise in (_ASIDE, _IN_IT, _RATED, _PLACE):
        text = noise.sub(" ", text)
    return "<" not in text and {*re.findall(r"[\w-]+", text)} <= {*words}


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
    shown: Mapping[str, str] = _NAMES | {"other": "no lugar da peça", "other_brand": "marca dela", "words": "texto"}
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
