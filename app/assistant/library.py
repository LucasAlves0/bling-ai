"""O que uma mensagem procura na biblioteca da loja. O modelo só escolhe a consulta e aponta as palavras.

Os códigos, a marca, o aparelho e o tipo de documento são lidos aqui, na mensagem. O trecho achado nunca volta para o
modelo: ele aparece como está escrito, com a referência, e quem escreve em volta é a aplicação.
"""

import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace

from app.assistant import heard
from app.assistant.context import Lookup
from app.assistant.phrases import fold
from app.assistant.technical import COMMON, TECHNICAL
from app.knowledge.answers import hear, said
from app.knowledge.index import category, named
from app.knowledge.library import KINDS, Hit, Kind, Only, Title
from app.knowledge.passages import Wanted, codes_in, excerpt, wanted

LIBRARY = "consultar_biblioteca"

_ASKS = re.compile(
    r"\b(?:manua(?:l|is)|procedimentos?|biblioteca|apostilas?|boleti(?:m|ns) tecnicos?|instruc(?:ao|oes)|"
    r"documentos? (?:intern\w+|tecnic\w+|da loja)|(?:politicas?|normas?|regras?) (?:intern\w+|da loja|de \w+)|"
    r"como a (?:loja|gente) (?:faz|trata|procede|atende))\b"
)
_MAY = re.compile(r"\b(?:documentos?|garantias?|devolu\w+|passo a passo|politicas?|normas?|orientac(?:ao|oes))\b")
_MANUAL = re.compile(r"\bmanua(?:l|is)\b")
_PROCEDURE = re.compile(
    r"\b(?:procedimentos? (?:intern\w+|da loja|da empresa)|(?:politicas?|normas?|regras?) (?:intern\w+|da loja)|"
    r"como a (?:loja|gente) (?:faz|trata|procede|atende))\b"
)
NOT_PROOF = (
    "Um trecho de documento não prova que uma peça serve. Para isso, diga o código da peça e o modelo do aparelho."
)
SIMILAR = "Um dos trechos foi achado por ter um sentido parecido, e pode tratar de outra coisa."
BOTH = "Há um procedimento da loja e um documento técnico: o primeiro diz como atender, e não muda o que o outro exige."
CONFIDENCE = "Texto de um documento da loja, mostrado como está escrito. Ele não foi verificado na base técnica"


def asks(message: str) -> bool:
    """Só um documento responde a isto."""
    return _ASKS.search(fold(message)) is not None


def may_ask(message: str) -> bool:
    return asks(message) or _MAY.search(fold(message)) is not None


@dataclass(frozen=True)
class Sought:
    asked: Wanted
    only: Only
    reused: tuple[str, ...] = ()

    @property
    def criteria(self) -> list[tuple[str, str]]:
        found = [("Procurado", self.asked.text)] if self.asked.groups or self.asked.codes else []
        found += [("Tipo", KINDS[self.only.kind])] if self.only.kind else []
        found += [("Marca", named(self.only.brand))] if self.only.brand else []
        return found + ([("Aparelho", category(self.only.category))] if self.only.category else [])


def _kind(message: str) -> Kind | None:
    text = fold(message)
    if _PROCEDURE.search(text):
        return None if _MANUAL.search(text) else Kind.PROCEDURE
    return Kind.MANUAL if _MANUAL.search(text) else None


def _before(earlier: Lookup | None) -> str:
    """Do que a conversa falava, só com o que a pessoa disse: “e tem algum procedimento para isso?”."""
    if earlier is None:
        return ""
    known = dict(earlier.technical)
    if earlier.tool == LIBRARY:
        return known.get("texto", "")
    if earlier.tool != TECHNICAL:
        return ""
    return " ".join(filter(None, (known.get("texto"), known.get("erro") and "erro", known.get("modelo"))))


def understood(message: str, proposed: str | None, earlier: Lookup | None, confirmed: Collection[str] = ()) -> Sought:
    """O que vale procurar. O que o modelo propôs só entra se estiver na mensagem; senão, vale a mensagem inteira."""
    spoken = hear(message, COMMON)
    brand = spoken.brands[0] if len(spoken.brands) == 1 else None
    only = Only(_kind(message), spoken.category, brand)
    skip = {word for one in spoken.brands for word in one.split("-")}
    if spoken.category:
        skip |= {fold(one) for one in re.split(r", | ou ", category(spoken.category))}
    text = message
    if proposed and heard.description_was_said(proposed, message, tuple(confirmed)):
        text = proposed
    found = wanted(text, skip)
    if text is not message:  # um código que o modelo deixou de fora mudaria de qual aparelho se fala
        found = replace(found, codes=tuple(codes_in(message)[:5]))
    if not found.groups and not found.codes and (known := _before(earlier)):
        return Sought(wanted(known, skip), only, ("assunto",))
    return Sought(found, only)


def kept(sought: Sought) -> tuple[tuple[str, str], ...]:
    """O assunto, para a próxima pergunta. Cortado entre duas palavras: aqui um pedaço só procura menos."""
    text = sought.asked.text
    if len(text) > 60:
        text = text[:60].rpartition(" ")[0]
    return (("texto", text),) if text and (sought.asked.groups or sought.asked.codes) else ()


def table(hits: Sequence[Hit], sought: Sought) -> dict[str, object]:
    """Os trechos, só para a tela. A conversa guarda a referência: retirar o documento não pode deixar o texto nela."""
    return {
        "titulo": "Trechos da biblioteca da loja",
        "colunas": ["Onde está", "O que está escrito"],
        "linhas": [[said(one.where, 400), said(excerpt(one.body, sought.asked).text, 600)] for one in hits],
        "nota": "O documento inteiro está em Base técnica, na biblioteca.",
    }


def described(hits: Sequence[Hit]) -> str:
    count = "um trecho" if len(hits) == 1 else f"{len(hits)} trechos"
    return f"Achei {count} na biblioteca da loja. {' '.join(f'{said(one.where, 400)}.' for one in hits)}"


def warnings(hits: Sequence[Hit]) -> list[str]:
    kinds = {one.kind for one in hits}
    found = [SIMILAR] if any(one.similar for one in hits) else []
    return found + ([BOTH] if Kind.PROCEDURE in kinds and len(kinds) > 1 else [])


def nothing(sought: Sought) -> str:
    what = f" que fale de “{said(sought.asked.text, 120)}”" if sought.asked.groups or sought.asked.codes else ""
    kind = KINDS[sought.only.kind].lower() if sought.only.kind else "documento"
    return (
        f"Não achei na biblioteca da loja nenhum {kind}{what}. Isso só diz que ele não está na biblioteca. Quem cuida "
        "da base técnica pode incluí-lo."
    )


def titles_table(found: Sequence[Title], count: int) -> dict[str, object]:
    return {
        "titulo": "Documentos da biblioteca da loja",
        "colunas": ["Documento", "Tipo", "Edição"],
        "linhas": [[said(one.title, 160), KINDS[one.kind], one.edition and said(one.edition, 60)] for one in found],
        "nota": f"Mais {count - len(found)}. Veja em Base técnica." if count > len(found) else None,
    }
