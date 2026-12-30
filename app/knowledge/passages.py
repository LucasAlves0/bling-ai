"""De um documento da loja para os trechos em que ele é procurado, e de uma pergunta para o que procurar. Só regras.

Um trecho nunca vai para um modelo de IA: ele é achado, conferido e mostrado como está escrito, com a página ou a seção.
"""

import re
from collections import Counter
from collections.abc import Collection, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from itertools import pairwise

from app.assistant import heard
from app.assistant.phrases import fold
from app.knowledge.contract import normalize

MAX_TEXT = 400_000  # letras de um documento
MAX_PASSAGES = 1500
_FULL = 900  # a partir daqui, o próximo parágrafo começa outro trecho
_LONGEST = 1200
_SHOWN = 480
_TITLE = 120  # letras do nome de uma seção
_TEXT = object()
_PAGE_NUMBER = re.compile(
    r"\bp[áa]g(?:ina|\.)?\s*\d{1,3}(?:\s*(?:de|/)\s*\d{1,3})?|^\W*\d{1,3}(?:\s*(?:de|/)\s*\d{1,3})?\W*$", re.IGNORECASE
)

# O que some do texto guardado: um caractere invisível mudaria como o trecho é lido, ou esconderia algo de quem importa.
_INVISIBLE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]")
_MARKDOWN = re.compile(r"(#{1,6})\s+")
_NUMBERED = re.compile(r"(\d{1,2}(?:\.\d{1,2}){0,3})[.)]?\s+[A-ZÀ-Ú].{2,90}")
_CODE = re.compile(r"(?<![\w.,/-])(?=[\w-]*\d)(?=(?:[\w-]*[A-Za-z-])|\d{5,})[\w-]{4,40}(?![\w-])")
_MEASURE = re.compile(
    r"\d+(?:v|w|hz|kg|g|mm|cm|m|l|ml|a|min|h|x\d+)|\d{1,4}-\d{1,2}(?:-\d{1,4})?|\d+-\d+v", re.IGNORECASE
)


@dataclass(frozen=True)
class Passage:
    body: str
    page: int | None = None
    section: str | None = None

    @property
    def codes(self) -> list[str]:
        """Também os do título: em “Bomba W10-884”, o texto embaixo pode não repetir o código."""
        return codes_in(f"{self.section or ''}\n{self.body}")


def codes_in(text: str) -> list[str]:
    """O que parece um código de peça ou de modelo. Uma medida, uma tensão e uma data não são."""
    found = (one[0].strip("-") for one in _CODE.finditer(text) if not _MEASURE.fullmatch(one[0]))
    return list(dict.fromkeys(code for one in found if len(code := normalize(one)) > 3))[:200]


def clean(text: str) -> str:
    return _INVISIBLE.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))


@dataclass(frozen=True)
class _Title:
    text: str
    kind: int  # marcado com #, todo em maiúsculas ou numerado: um dos últimos costuma estar dentro dos primeiros
    level: int = 0
    number: tuple[int, ...] = ()

    def holds(self, other: "_Title") -> bool:
        return (self.kind, self.level) < (other.kind, other.level)

    def comes_before(self, other: "_Title") -> bool:
        """O item 2 depois do item 1, sem nada no meio: são passos de uma lista, e não duas seções."""
        mine, its = self.number, other.number
        return bool(mine and its) and mine[:-1] == its[:-1] and mine[-1] + 1 == its[-1]


def _title(line: str) -> _Title | None:
    if not line or len(line) > _TITLE + 10:  # antes de qualquer expressão: uma linha pode ter o tamanho do documento
        return None
    if found := _MARKDOWN.match(line):
        text = line[found.end() :].rstrip("# ")
        return _Title(text, 0, len(found[1])) if 0 < len(text) <= _TITLE else None
    if found := _NUMBERED.fullmatch(line):
        number = tuple(int(one) for one in found[1].split("."))
        return _Title(line, 2, len(number), number) if line[-1] not in ".;,:" else None
    letters = [char for char in line if char.isalpha()]
    loud = len(letters) > 3 and len(line) <= 80 and all(char.isupper() for char in letters)
    return _Title(line, 1) if loud and line[-1] not in ".;," else None


def _sections(lines: Sequence[str], *, begins: bool) -> tuple[dict[int, str], set[int], str | None]:
    """Em que linhas começa uma seção, com o nome dela; as que já estão em um nome; e o título solto no fim da página.

    Só é título o que tem um texto embaixo. O resto fica no texto: um passo ou um aviso não pode sumir por parecer um
    título. A exceção é o `# Título` que abre o documento, porque o título dele é informado à parte.
    """
    written = [place for place, line in enumerate(lines) if line]
    titles = {place: found for place in written if (found := _title(lines[place]))}
    steps = set()
    for one, other in pairwise(written):
        if one in titles and other in titles and titles[one].comes_before(titles[other]):
            steps |= {one, other}
    starts: dict[int, str] = {}
    used: set[int] = set()
    loose, below, inner = None, None, 0  # o que está embaixo: nada ainda, um texto ou uma seção, que começa em `inner`
    for place in reversed(written):
        title = titles.get(place) if place not in steps else None
        if title is None:
            below = _TEXT
        elif below is None:
            loose, below = title.text, _TEXT
        elif below is _TEXT:
            starts[place], below, inner = title.text, title, place
        elif begins and place == written[0] and title.kind == 0 and title.holds(below):
            used.add(place)
        elif title.holds(below) and len(whole := f"{title.text} › {starts[inner]}") <= _TITLE:
            starts[inner], below = whole, title
            used.add(place)
        else:
            below = _TEXT
    return starts, used, loose


def _pieces(text: str) -> Iterator[str]:
    """Um parágrafo maior que um trecho, cortado no fim de uma frase ou, sem uma, entre duas palavras."""
    while len(text) > _LONGEST:
        room = text[:_LONGEST]
        cut = max((room.rfind(end) + 1 for end in (". ", "; ", "! ", "? ")), default=0)
        cut = cut if cut > _LONGEST // 3 else room.rfind(" ")
        cut = cut if cut > 0 else _LONGEST
        yield text[:cut].strip()
        text = text[cut:].strip()
    if text:
        yield text


def _of_page(text: str, page: int | None, section: str | None, *, begins: bool) -> tuple[list[Passage], str | None]:
    found: list[Passage] = []
    waiting: list[str] = []
    paragraph: list[str] = []

    def close() -> None:
        if waiting:
            found.append(Passage("\n".join(waiting), page, section))
            waiting.clear()

    def end_paragraph() -> None:
        for piece in _pieces("\n".join(paragraph)):
            if waiting and sum(map(len, waiting)) + len(piece) > _FULL:
                close()
            waiting.append(piece)
        paragraph.clear()

    lines = [" ".join(line.split()) for line in text.split("\n")]
    starts, used, loose = _sections(lines, begins=begins)
    for place, line in enumerate(lines):
        if place in starts:
            end_paragraph()
            close()
            section = starts[place]
        elif not line:
            end_paragraph()
        elif place not in used:
            paragraph.append(line)
    end_paragraph()
    close()
    return found, loose or section


def _without_borders(pages: Sequence[str]) -> list[str]:
    """Sem o cabeçalho e o rodapé que se repetem: eles fariam toda página parecer falar do mesmo assunto."""
    if len(pages) < 4:
        return list(pages)

    def shape(line: str) -> str:  # só o número da página muda: em “Código: 326077439”, o número é o assunto
        return _PAGE_NUMBER.sub("#", " ".join(line.split()))

    texts = [page.split("\n") for page in pages]
    borders = []
    for lines in texts:
        written = [place for place, line in enumerate(lines) if line.strip()]
        borders.append({*written[:3], *written[-3:]})
    seen = Counter(one for lines, edge in zip(texts, borders, strict=True) for one in {shape(lines[at]) for at in edge})
    repeated = {line for line, times in seen.items() if times > len(pages) * 0.6 and len(line) < 120}
    kept, told = [], set()
    for lines, edge in zip(texts, borders, strict=True):
        left = []
        for place, line in enumerate(lines):
            same = shape(line)
            if place in edge and same in repeated and ("#" in same or same in told):
                continue
            if same in repeated:
                told.add(same)  # a primeira vez fica: um aviso repetido em toda página ainda é um aviso
            left.append(line)
        kept.append("\n".join(left))
    return kept


def split(pages: Sequence[str], *, numbered: bool) -> list[Passage]:
    """Os trechos, na ordem. `numbered`: cada texto é uma página de verdade, e a referência pode citá-la."""
    found: list[Passage] = []
    section = None
    texts = _without_borders([clean(one) for one in pages]) if numbered else [clean(one) for one in pages]
    for number, text in enumerate(texts, 1):
        some, section = _of_page(text, number if numbered else None, section, begins=number == 1)
        found += some
    return found


# --- o que procurar ---------------------------------------------------------------------------------

_SMALL = heard.listed(
    """
    a o as os um uma uns umas de do da dos das e ou em no na nos nas para pra por pelo pela com sem ao aos que se eu ele
    ela me mim meu minha seu sua isso isto esse essa este esta aquele aquela ha tem temos existe existem algum alguma
    alguns algumas qual quais quando quanto quanta quantos quantas como onde quem porque ser sao foi estao fica ter pode
    posso podemos podem devo deve devemos preciso precisa precisam fazer faz faco fazemos feito quero queria saber ver
    mostrar mostre diga dizer diz fala falar explica explique sobre aqui ai la agora ainda ja tambem so mais menos muito
    favor oi ola bom boa dia tarde noite obrigado obrigada voce voces gente nossa nosso nossas nossos qualquer caso sera
    antes depois entao nao sim vai vou ir dar dado cliente clientes loja lojas empresa chega chegou quer
    peca pecas produto produtos item itens aparelho aparelhos entre disso disto nisso nisto dele dela deste desta
    desse dessa neste nesta nesse nessa
    """
)
# Dizem onde procurar, e não o quê.
_PLACES = heard.listed(
    """
    manual manuais procedimento procedimentos documento documentos biblioteca material apostila interno interna internos
    internas pagina paginas secao trecho referencia referencias fonte fontes orientacao orientacoes instrucao instrucoes
    passo passos norma normas politica politicas regra regras arquivo arquivos fabricante sustenta consta escrito
    informacao resposta afirmacao confirma comprova trata atende procede
    """
)
# O mesmo assunto, dito de outro jeito no balcão e no papel. Só ajuda a achar um trecho: nenhuma linha daqui diz que
# duas peças são iguais, nem que uma serve no lugar da outra.
SYNONYMS: tuple[tuple[str, ...], ...] = (
    ("borracha", "gaxeta", "guarnicao", "vedacao"),
    ("bomba de drenagem", "eletrobomba", "bomba de agua", "bomba"),
    ("placa eletronica", "placa", "modulo", "placa de controle", "placa de potencia"),
    ("lavadora", "maquina de lavar", "lava roupas"),
    ("geladeira", "refrigerador"),
    ("fogao", "cooktop"),
    ("micro-ondas", "microondas", "forno de micro-ondas"),
    ("secadora", "secar"),
    ("resistencia", "aquecimento", "aquecedor"),
    ("termostato", "sensor de temperatura", "controle de temperatura"),
    ("rolamento", "mancal"),
    ("correia", "polia"),
    ("mangueira", "tubo"),
    ("trocar", "troca", "substituir", "substituicao", "trocando"),
    ("devolver", "devolucao", "devolvida", "arrependimento", "reembolso", "estorno"),
    ("garantia", "cobertura"),
    ("defeito", "queimada", "queimado", "queimou", "avaria", "defeituosa", "quebrada", "estragada"),
    ("vazamento", "vazando", "vaza", "vazar"),
    ("barulho", "ruido", "vibracao"),
    ("ligar", "liga", "ligando", "energizar"),
    ("limpar", "limpeza", "higienizar", "higienizacao"),
    ("instalar", "instalacao", "montagem", "montar", "colocar"),
    ("desmontar", "desmontagem", "retirar", "remover", "remocao"),
    ("tensao", "voltagem", "127 v", "220 v", "volts"),
    ("etiqueta", "plaqueta", "identificacao"),
    ("nota fiscal", "nf", "cupom", "comprovante"),
    ("prazo", "tempo", "dias"),
    ("orcamento", "cotacao"),
    ("entrega", "envio", "frete"),
    ("encomenda", "sob encomenda", "pedido especial"),
    ("choque", "seguranca", "desligar da tomada"),
    ("erro", "falha", "codigo de erro"),
)
_PHRASES = {one: group for group in SYNONYMS for one in group}
_LONGEST_PHRASE = max(len(one.split()) for one in _PHRASES)


@dataclass(frozen=True)
class Wanted:
    """`groups`: cada assunto, com os outros nomes dele. `codes`: se há algum, só um trecho que o traga responde."""

    groups: tuple[tuple[str, ...], ...] = ()
    codes: tuple[str, ...] = ()
    text: str = ""  # como a pessoa escreveu, para a resposta e para a busca por significado

    @property
    def needed(self) -> int:
        """Quantos assuntos um trecho precisa trazer. Com um só de cinco, ele falaria de outra coisa."""
        return len(self.groups) if len(self.groups) < 3 else -(-len(self.groups) * 3 // 5)


def wanted(text: str, skip: Collection[str] = ()) -> Wanted:
    """`skip`: palavras que já viraram um filtro, como a marca."""
    codes = codes_in(text)
    plain = re.sub(r"[^\w\s-]", " ", fold(_CODE.sub(lambda one: " " if normalize(one[0]) in codes else one[0], text)))
    words = [word.strip("-_") for word in plain.split()]
    groups: dict[tuple[str, ...], None] = {}
    at = 0
    while at < len(words):
        for size in range(min(_LONGEST_PHRASE, len(words) - at), 0, -1):
            phrase = " ".join(words[at : at + size])
            if group := _PHRASES.get(phrase) or _PHRASES.get(phrase.removesuffix("s")):
                if not {*group} & {*skip}:
                    groups[group] = None
                at += size
                break
        else:
            word = words[at]
            if len(word) > 1 and word not in _SMALL | _PLACES and word not in skip:
                groups[(word,)] = None
            at += 1
    return Wanted(tuple(groups)[:12], tuple(codes[:5]), " ".join(text.split())[:300])


def query(group: Sequence[str]) -> str:
    """Um assunto, na forma de `websearch_to_tsquery`. As aspas mantêm juntas as palavras de uma expressão."""
    return " or ".join(f'"{one}"' for one in group)


# --- o que mostrar ----------------------------------------------------------------------------------


def _stems(group: Iterable[str]) -> set[str]:
    """O começo de cada palavra, para achar a frase dentro de um trecho que o banco já escolheu."""
    return {word[: max(4, len(word) - 2)] for one in group for word in one.split() if len(word) > 2}


@dataclass(frozen=True)
class Excerpt:
    text: str
    whole: bool = field(default=True)  # se o trecho coube inteiro


def excerpt(body: str, asked: Wanted, most: int = _SHOWN) -> Excerpt:
    """As frases seguidas do trecho que mais falam do assunto. Nenhuma palavra é trocada, resumida nem reescrita."""
    whole = " ".join(body.split())
    if len(whole) <= most:
        return Excerpt(whole)
    sentences = [one for one in re.split(r"(?<=[.!?;])\s+", whole) if one]
    stems = [_stems(group) for group in asked.groups]

    def worth(text: str) -> int:
        said, codes = fold(text), codes_in(text)
        return sum(any(stem in said for stem in some) for some in stems) + 3 * len({*codes} & {*asked.codes})

    best, chosen = -1, (0, 1)
    for start in range(len(sentences)):
        end = start + 1
        while end < len(sentences) and len(" ".join(sentences[start : end + 1])) <= most:
            end += 1
        if (value := worth(" ".join(sentences[start:end]))) > best:
            best, chosen = value, (start, end)
    text = " ".join(sentences[slice(*chosen)])
    text = text if len(text) <= most else f"{text[:most].rsplit(' ', 1)[0]}…"
    return Excerpt(f"{'… ' if chosen[0] else ''}{text}{' …' if chosen[1] < len(sentences) else ''}", False)
