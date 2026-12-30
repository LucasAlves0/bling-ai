"""O pedaço de uma página que trata da pergunta, como texto. Nada dela é executado nem interpretado."""

import re
from collections.abc import Sequence
from html import unescape

from app.assistant.heard import listed
from app.assistant.phrases import fold

MOST_CHARS, MOST_TITLE = 320, 120
MOST_HTML, MOST_BLOCKS = 600_000, 4_000
_SKIPPED = listed(
    """
    script style noscript template svg math iframe object embed canvas audio video button select textarea nav
    footer aside head dialog
    """
)
_VOID = listed(
    """
    area base br col embed hr img input link meta source track wbr
    """
)
_BLOCKS = listed(
    """
    p div li ul ol h1 h2 h3 h4 h5 h6 td th tr table section article main header blockquote pre dd dt br hr
    figcaption summary details
    """
)
_HIDDEN = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0|opacity\s*:\s*0(?![.\d])", re.I)

# Controles, espaços sem largura, marcas de direção e as etiquetas que escondem um texto dentro de outro.
_INVISIBLE = re.compile(
    "[\x00-\x08\x0b-\x1f\x7f-\x9f\xad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f\u202a-\u202e"
    "\u2060-\u206f\ufe00-\ufe0f\ufeff\ufff0-\ufffb\U000e0000-\U000e0fff]"
)


def clean(text: str, most: int) -> str:
    """Um texto de fora, em uma linha, do tamanho combinado e sem nada que não se veja."""
    found = " ".join(_INVISIBLE.sub("", text).split())
    return found if len(found) <= most else f"{found[: most - 1].rstrip()}…"


_TAG = re.compile(r"""</?+([a-zA-Z][\w:-]*+)((?:[^>"']++|"[^"]*+"|'[^']*+')*+)>""")
_ATTRIBUTE = re.compile(r"""([^\s"'=/]++)(?:\s*+=\s*+("[^"]*+"|'[^']*+'|[^\s"']++))?+""")
MOST_DEPTH, MOST_ATTRIBUTES = 200, 5_000
_RAW = ("script", "style", "title", "textarea", "noscript", "iframe", "template")  # até o fim delas, nada é marcação
_LOWER = {ord(one): one.lower() for one in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"}  # `lower()` mudaria o tamanho do texto


def _hidden(given: str) -> bool:
    if len(given) > MOST_ATTRIBUTES:
        return True
    found = {one[1].lower(): (one[2] or "").strip("\"'") for one in _ATTRIBUTE.finditer(given)}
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
    at = 0

    def close() -> None:
        if parts and (text := " ".join(unescape("".join(parts)).split())):
            found.append(text)
        parts.clear()

    while len(found) < MOST_BLOCKS:
        start = page.find("<", at)
        if not inside:
            parts.append(page[at : start if start >= 0 else None])
        if start < 0:
            break
        if page.startswith(("<!", "<?"), start):
            ends = "-->" if page.startswith("<!--", start) else ">"
            at = page.find(ends, start + 2) + len(ends)
            if at < len(ends):
                break
            continue
        if not re.match(r"</?[a-zA-Z]", page[start : start + 3]):  # “a < b”
            if not inside:
                parts.append("<")
            at = start + 1
            continue
        tag = _TAG.match(page, start)
        if tag is None:
            break
        at, name, opens = tag.end(), tag[1].lower(), page[start + 1] != "/"
        if name in _BLOCKS:
            close()
        if opens and name in _RAW:
            ends = low.find(f"</{name}", at)
            if ends < 0:
                break
            if name == "title" and not title:
                title = " ".join(unescape(page[at : min(ends, at + 1000)]).split())
            at = ends
        elif opens and name not in _VOID and (inside or name in _SKIPPED or _hidden(tag[2])):
            if len(inside) == MOST_DEPTH:
                break
            inside.append(name)
        elif not opens and name in inside:
            while inside.pop() != name:
                pass
    close()
    return title, found


def blocks(text: str, html: bool) -> tuple[str, list[str]]:
    if not html:
        return "", [" ".join(one.split()) for one in text[:MOST_HTML].splitlines() if one.strip()][:MOST_BLOCKS]
    title, found = _visible(text[:MOST_HTML])
    return clean(title, MOST_TITLE), found


def words(text: str) -> list[str]:
    return re.findall(r"\w[\w./-]*\w|\w", fold(text))


def best(found: Sequence[str], query: str) -> str | None:
    """O trecho com mais palavras da busca, ou nada. Um código da busca precisa estar nele, inteiro."""
    sought = list(dict.fromkeys(words(query)))
    codes = {one for one in sought if any(char.isdigit() for char in one)}
    enough = max(1, (len(sought) + 1) // 2)
    chosen, most = None, 0
    for place, block in enumerate(found):
        if len(block) < 25:
            continue
        has = set(words(block))
        score = sum(one in has for one in sought)
        if score > most and score >= enough and codes <= has:
            chosen, most = place, score
    return None if chosen is None else _around(found[chosen], sought)


def _around(block: str, sought: Sequence[str]) -> str:
    """Um bloco grande é cortado perto da primeira palavra procurada, sem partir uma palavra."""
    if len(block) <= MOST_CHARS:
        return clean(block, MOST_CHARS)
    folded = fold(block)
    # Sem os acentos o texto pode mudar de tamanho: então o começo do bloco serve.
    at = min((folded.find(one) for one in sought if one in folded), default=0) if len(folded) == len(block) else 0
    start = 0 if at < MOST_CHARS // 2 else block.rfind(" ", 0, at - MOST_CHARS // 4) + 1
    cut = block[start : start + MOST_CHARS]
    cut = cut if start + MOST_CHARS >= len(block) else cut.rsplit(" ", 1)[0]
    return clean(f"{'… ' if start else ''}{cut}{' …' if start + len(cut) < len(block) else ''}", MOST_CHARS + 4)
