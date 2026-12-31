"""O pedaço de uma página que trata da pergunta, como texto. Nada dela é executado nem interpretado."""

import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from html import unescape
from itertools import islice
from unicodedata import normalize

from app.assistant.heard import listed
from app.assistant.phrases import fold
from app.websearch.query import BRANDS, letter_codes

MOST_CHARS, MOST_TITLE = 320, 120
MOST_HTML, MOST_TAGS, MOST_BLOCKS, MOST_BLOCK = 600_000, 60_000, 4_000, 5_000
_SKIPPED = listed(
    """
    script style noscript template svg math iframe object embed canvas audio video button select textarea nav
    footer aside dialog
    """
)
_VOID = listed(
    """
    area base br col embed hr img input link meta source track wbr
    """
)
_BLOCKS = listed(
    """
    p div li ul ol h1 h2 h3 h4 h5 h6 td th tr table section article main header blockquote pre dd dt dl br hr
    figcaption summary details body
    """
)
# O HTML deixa omitir o fechamento destas: outra igual, ou o fim de quem as contém, já as encerra.
_OPTIONAL = listed("p li option td th tr dt dd")
_CONTAINERS = listed("ul ol dl table tbody tr select section article div main body")
_CELLS, _HEADINGS = listed("td th"), listed("h1 h2 h3 h4 h5 h6")
_BESIDE = " | "  # entre um título e o que vem embaixo dele, e entre as células de uma linha
_HIDDEN = re.compile(
    r"display\s*:\s*none|visibility\s*:\s*hidden|(?:font-size|opacity)\s*:\s*0(?:\.0+)?(?![.\d])", re.I
)

# Controles, espaços sem largura, marcas de direção e as etiquetas que escondem um texto dentro de outro.
_INVISIBLE = re.compile(
    "[\x00-\x08\x0b-\x1f\x7f-\x9f\xad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f\u202a-\u202e"
    "\u2060-\u206f\ufe00-\ufe0f\ufeff\ufff0-\ufffb\U000e0000-\U000e0fff]"
)


def clean(text: str, most: int) -> str:
    """Um texto de fora, em uma linha, do tamanho combinado e sem nada que não se veja."""
    found = " ".join(_INVISIBLE.sub("", text).split())
    return found if len(found) <= most else f"{found[: most - 1].rstrip()}…"


# Uma aspa só abre um valor depois do “=”. Fora dali ela é um erro de digitação, e os navegadores a ignoram.
_TAG = re.compile(r"""</?+([a-zA-Z][\w:-]*+)((?:[^>"'=]++|=\s*+(?:"[^"]*+"|'[^']*+')?+|["'])*+)>""")
_MARK = re.compile(r"<(?=[!?]|/?[a-zA-Z])")  # em “a < b”, o sinal é texto
_ATTRIBUTE = re.compile(r"""([^\s"'=/]++)(?:\s*+=\s*+("[^"]*+"|'[^']*+'|[^\s"']++))?+""")
MOST_DEPTH, MOST_ATTRIBUTES = 200, 5_000
_RAW = ("script", "style", "title", "textarea", "noscript", "iframe", "template")  # até o fim delas, nada é marcação
_LOWER = {ord(one): one.lower() for one in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"}  # `lower()` mudaria o tamanho do texto


def _hidden(given: str) -> bool:
    if not given:
        return False
    found = {one[1].lower(): (one[2] or "").strip("\"'") for one in _ATTRIBUTE.finditer(given[:MOST_ATTRIBUTES])}
    return (
        "hidden" in found
        or found.get("aria-hidden", "").lower() == "true"
        or _HIDDEN.search(unescape(found.get("style", ""))) is not None
    )


def _visible(page: str) -> tuple[str, list[str]]:
    """O título e os blocos de texto que uma pessoa veria. O que a página esconde não vira prova de nada.

    Uma passada só: `html.parser` relê o resto a cada marca que não fecha, e uma página assim o prenderia por minutos.
    O que não fecha encerra a leitura, e o que veio antes continua valendo.
    """
    low, found, title = page.translate(_LOWER), [], ""
    parts: list[str] = []
    inside: list[str] = []  # o que está sendo pulado, de fora para dentro
    at, row = 0, False
    waiting = False  # um título espera o que vem embaixo dele

    def say(text: str) -> None:
        nonlocal waiting
        if text.strip():
            parts.append(text)
            waiting = False
        elif parts and parts[-1] != " ":
            parts.append(" ")

    def beside() -> None:
        if parts and parts[-1] != _BESIDE:
            parts.append(_BESIDE)

    def close(even_waiting: bool = False) -> None:
        nonlocal waiting
        if not parts or (waiting and not even_waiting):
            return
        waiting = False
        text = " ".join(unescape("".join(parts)).split())
        text = re.sub(r"(?:\| ){2,}", "| ", text).strip("| ")
        parts.clear()
        while text:  # um bloco enorme é dividido: ninguém o leria, e compará-lo inteiro ocuparia o processador
            end = len(text) if len(text) <= MOST_BLOCK else text.rfind(" ", 1, MOST_BLOCK) + 1 or MOST_BLOCK
            found.append(text[:end].strip())
            text = text[end:]

    for _ in range(MOST_TAGS):
        mark = _MARK.search(page, at) if len(found) < MOST_BLOCKS else None
        start = mark.start() if mark else -1
        if not inside:
            say(page[at : start if start >= 0 else None])
        if start < 0:
            break
        if page.startswith(("<!", "<?"), start):
            ends = "-->" if page.startswith("<!--", start) else ">"
            at = page.find(ends, start + 2) + len(ends)
            if at < len(ends):
                break
            continue
        tag = _TAG.match(page, start)
        if tag is None:
            break
        at, name, opens = tag.end(), tag[1].lower(), page[start + 1] != "/"
        if inside and opens and name in _OPTIONAL and inside[-1] == name:
            inside.pop()
        elif inside and inside[0] in _OPTIONAL and name not in inside and not opens and name in _CONTAINERS:
            inside.clear()
        if inside or name not in _BLOCKS:
            pass
        elif name in _CELLS and row:
            beside()
        elif name in _HEADINGS and not opens or name == "dt" and not opens:
            beside()
            waiting = bool(parts)
        elif name == "dd" and opens:
            pass
        elif name in ("tr", "table"):
            close(even_waiting=not opens)
            row = name == "tr" and opens
        elif row:
            say(" ")
        else:
            close()
        if opens and name in _RAW:
            ends = low.find(f"</{name}", at)
            if ends < 0:
                break
            if name == "title" and not title:
                title = " ".join(unescape(page[at : min(ends, at + 1000)]).split())
            at = ends
        elif inside and tag[2].endswith("/") and not {"svg", "math"}.isdisjoint(inside):
            continue
        elif opens and name not in _VOID and (inside or name in _SKIPPED or _hidden(tag[2])):
            if len(inside) == MOST_DEPTH:
                break
            inside.append(name)
        elif not opens and name in inside:
            while inside.pop() != name:
                pass
    close(even_waiting=True)
    return title, found[:MOST_BLOCKS]


def blocks(text: str, html: bool) -> tuple[str, list[str]]:
    if not html:
        lines = (" ".join(one.split()) for one in text[:MOST_HTML].splitlines())
        return "", [one[at : at + MOST_BLOCK] for one in lines for at in range(0, len(one), MOST_BLOCK)][:MOST_BLOCKS]
    title, found = _visible(text[:MOST_HTML])
    return clean(title, MOST_TITLE), found


_WORD = re.compile(r"\w[\w./-]*\w|\w")


def words(text: str) -> list[str]:
    # Um só caractere pode virar dezoito: o corte vem antes da parte demorada.
    return _WORD.findall(fold(normalize("NFKD", text[: 2 * MOST_BLOCK])[: 2 * MOST_BLOCK]))


def _said(found: Collection[str]) -> set[str]:
    """“LTD09/LTD11” cita os dois modelos, e também vale por inteiro."""
    return {*found, *(part for one in found if "/" in one for part in one.split("/") if part)}


# As marcas que uma página pode citar no lugar da pedida, mesmo sem serem vendidas aqui.
_MAKERS = BRANDS | listed("ariston hotpoint indesit haier hisense tcl beko miele siemens aeg zanussi komeco daikin")
_NEVER_STOPS = re.compile(r"\bnao para de \w+")
_DENIED = re.compile(r"\b(?:nao|sem|parou de) (\w+)")
_DENIES = re.compile(r"\b(?:nao|sem|nunca|nem|parou|deixou|falta|(?:para|deixa) de)\b")
_ENDING = r"(?:ando|endo|indo|ar|er|ir|am|em|ou|a|e)"  # “gela”, “gelar”, “gelando”


def _forms(word: str) -> re.Pattern[str]:
    return re.compile(rf"\b{re.escape(re.sub(_ENDING + '$', '', word))}{_ENDING}\b")


def _written(code: str, text: str) -> bool:
    """“OE” ou “dE”, como um visor mostra. O “De” que abre uma frase não é um código."""
    for one in re.finditer(rf"(?<!\w){re.escape(code)}(?!\w)(?:\W+(\w{{3,}}))?", text, re.IGNORECASE):
        shouting = one[1] is not None and one[1].isupper() and one[1].isalpha()  # “CÓDIGO DE ERRO 4E”
        if one[0][len(code) - 1].isupper() and not (shouting and code in ("de", "se", "te")):
            return True
    return False


@dataclass(frozen=True)
class _Wanted:
    """O que o trecho mostrado precisa ter, e não só o bloco de onde ele vem."""

    codes: frozenset[str]
    letters: frozenset[str]
    brands: frozenset[str]
    never: str | None  # “nao para de gelar”
    denied: tuple[re.Pattern[str], ...]  # “nao gela”

    def fits(self, text: str) -> bool:
        has, said = _said(words(text)), " ".join(words(text))
        if not self.codes <= has or not all(_written(one, text) for one in self.letters):
            return False
        if self.brands and self.brands.isdisjoint(has) and not _MAKERS.isdisjoint(has):  # o mesmo código, de outra
            return False
        if self.never is not None:
            return self.never in said
        # “Não gela” não se responde com “gela demais”, nem com “não para de gelar”.
        # “Falha na drenagem” explica o “não drena”, e fica.
        plain = _NEVER_STOPS.sub(" sempre ", said) if self.denied else ""
        return not any(one.search(said) for one in self.denied) or _DENIES.search(plain) is not None


def best(found: Sequence[str], query: str) -> str | None:
    """O trecho com mais palavras da busca, ou nada. Um código da busca precisa estar nele, inteiro."""
    said = words(query)
    sought = list(dict.fromkeys(said))
    never = _NEVER_STOPS.search(" ".join(said))  # “parou de gelar” tem as mesmas palavras, e diz o contrário
    wanted = _Wanted(
        frozenset(one for one in sought if any(char.isdigit() for char in one)),
        frozenset(letter_codes(query)),
        BRANDS & set(sought),
        never[0] if never else None,
        () if never else tuple(map(_forms, _DENIED.findall(" ".join(said)))),
    )
    near = {*wanted.letters, *wanted.codes} or ({never[0].split()[-1]} if never else set(sought))
    enough = max(1, (len(sought) + 1) // 2)
    able = []
    for place, block in enumerate(found):
        if len(block) < 25:
            continue
        has = _said(words(block))
        score = sum(one in has for one in sought)
        if score >= enough and wanted.codes <= has:
            able.append((-score, place))
    for _, place in sorted(able)[:20]:  # em um bloco grande, os códigos podem estar longe um do outro
        if (excerpt := _around(found[place], near, wanted)) is not None:
            return excerpt
    return None


def _around(block: str, near: set[str], wanted: _Wanted) -> str | None:
    """Um bloco grande é cortado perto do que se procura, sem partir uma palavra. A conferência vale para o corte."""
    if len(block) <= MOST_CHARS:
        return clean(block, MOST_CHARS) if wanted.fits(block) else None
    places = (one.start() for one in _WORD.finditer(block) if not near.isdisjoint(_said(words(one[0]))))
    for at in islice(places, 50):
        start = 0 if at < MOST_CHARS // 2 else block.rfind(" ", 0, at - MOST_CHARS // 4) + 1
        cut = block[start : start + MOST_CHARS]
        cut = cut if start + MOST_CHARS >= len(block) else cut.rsplit(" ", 1)[0]
        if wanted.fits(cut):
            ends = " …" if start + len(cut) < len(block) else ""
            return clean(f"{'… ' if start else ''}{cut}{ends}", MOST_CHARS + 4)
    return None
