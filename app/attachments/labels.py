"""O que uma etiqueta ou um manual diz sobre a peça: marca, código, modelo, revisão e tensão.

São regras fixas sobre o texto lido, sem IA. Cada dado leva o trecho e a página de onde saiu, e o quanto se pode confiar
nele. Nada é completado, corrigido nem deduzido: um zero à esquerda fica, e um dado que não está escrito fica ausente.
Quem confirma é a pessoa.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

MAX_VALUE = 60
MAX_SNIPPET = 160
MAX_CANDIDATES = 5


class Field(StrEnum):
    BRAND = "marca"
    CODE = "codigo"
    MODEL = "modelo"
    REVISION = "revisao"
    VOLTAGE = "tensao"


class Certainty(StrEnum):
    READ = "lido"  # escrito com o nome do campo, em texto de um PDF
    UNSURE = "incerto"  # veio de uma imagem, sem o nome do campo ou com mais texto logo depois
    CONFLICT = "conflito"  # o arquivo traz valores diferentes
    MISSING = "ausente"


@dataclass(frozen=True)
class Found:
    field: Field
    certainty: Certainty
    value: str | None = None
    snippet: str | None = None
    page: int | None = None
    candidates: tuple[str, ...] = ()


_NAMES = {
    Field.BRAND: r"marca|fabricante",
    Field.CODE: r"c[oó]d(?:igo)?|p/n|part number|ref(?:er[eê]ncia)?|sku",
    Field.MODEL: r"mod(?:elo)?",
    Field.REVISION: r"rev(?:is[aã]o)?",
    Field.VOLTAGE: r"tens[aã]o|voltagem",
}
_LABEL = re.compile(
    r"(?<![\w/])(?:" + "|".join(f"(?P<{field.name}>{names})" for field, names in _NAMES.items()) + r")(?![\w/])"
    r"[ .]{0,3}(?:n[º°o]\.? ?)?(?P<mark>:)? ?",
    re.IGNORECASE,
)
_VOLTS = re.compile(
    r"(?<![\w.,])(?:\d{2,3} ?[/~-] ?)?\d{2,3} ?V(?:AC|CA|olts?)?(?!\w)|(?<!\w)bivolt(?!\w)", re.IGNORECASE
)
# Um código ou modelo: letras, números e ligações, com ao menos um número. Outra palavra só entra se também tiver.
_PART = r"[^\W_][\w./+-]{0,39}"
_CODED = re.compile(rf"(?:[A-Z]{{1,5}} )?(?=\S*\d){_PART}(?: (?=\S*\d){_PART}){{0,2}}")
_BRAND = re.compile(r"[^\W\d_][\w&.'-]{1,29}(?: [\w&.'-]{1,20}){0,2}")
_REVISION = re.compile(r"(?=\S*\d)[\w.-]{1,10}(?!\w)|[A-Z](?!\w)")


def _value(field: Field, text: str, marked: bool) -> tuple[str, bool] | None:
    """O valor, e se ele é tudo o que havia ali. "LX 12 A" lido como "LX 12" seria outra peça."""
    pattern = {Field.BRAND: _BRAND, Field.REVISION: _REVISION, Field.VOLTAGE: _VOLTS}.get(field, _CODED)
    if field is Field.BRAND and not marked:
        return None  # "a marca da máquina" não é uma etiqueta
    found = pattern.match(text)
    return (found[0].rstrip(" .-/+"), not text[found.end() :].strip(" .,;|-/")) if found else None


def _in_line(line: str) -> list[tuple[Field, str, bool]]:
    """Cada valor vai até o próximo nome de campo. O terceiro item diz se dá para confiar no recorte."""
    labels = list(_LABEL.finditer(line))
    found, used = [], []
    for number, label in enumerate(labels):
        end = labels[number + 1].start() if number + 1 < len(labels) else len(line)
        field = Field[label.lastgroup] if label.lastgroup != "mark" else _named(label)
        if value := _value(field, line[label.end() : end], bool(label["mark"])):
            found.append((field, *value))
            used.append(range(label.end(), end))
    for loose in _VOLTS.finditer(line):
        if not any(loose.start() in place for place in used):
            found.append((Field.VOLTAGE, loose[0], False))
    return found


def _named(label: re.Match[str]) -> Field:
    return next(field for field in Field if label[field.name] is not None)


def _same(value: str) -> str:
    return re.sub(r"\s", "", value).casefold()


def read(pages: Sequence[str], *, from_image: bool = False) -> tuple[Found, ...]:
    """Um resultado para cada campo, na ordem deles. Um dado tirado de uma imagem nunca passa de incerto."""
    seen: dict[Field, dict[str, tuple[str, str, int, bool]]] = {field: {} for field in Field}
    for number, page in enumerate(pages, 1):
        for raw in page.splitlines():
            line = " ".join(raw.split())
            for field, value, whole in _in_line(line):
                known = seen[field].get(_same(value))
                if known is None or (whole and not known[3]):
                    seen[field][_same(value)] = value, line[:MAX_SNIPPET], number, whole
    return tuple(_decide(field, list(values.values()), from_image) for field, values in seen.items())


def _decide(field: Field, values: list[tuple[str, str, int, bool]], from_image: bool) -> Found:
    if not values:
        return Found(field, Certainty.MISSING)
    value, snippet, page, whole = values[0]
    if len(values) > 1:
        return Found(field, Certainty.CONFLICT, None, snippet, page, tuple(one[0] for one in values[:MAX_CANDIDATES]))
    return Found(field, Certainty.READ if whole and not from_image else Certainty.UNSURE, value, snippet, page)
