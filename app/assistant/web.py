"""A pesquisa na internet pelo chat: quando ela é feita, o que se diz do que voltou e o que fica guardado.

O modelo só aponta que a pergunta pede a internet. As palavras que saem são tiradas da mensagem por
`app/websearch/query.py`, e a pessoa as vê. O texto das páginas aparece em uma tabela e não é guardado: a conversa fica
com os endereços. Nada disto volta para o modelo, vira memória ou entra na base técnica.
"""

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from app.access.context import Identity
from app.access.permissions import Role
from app.assistant.phrases import fold
from app.database.engine import Database
from app.websearch import settings
from app.websearch.contracts import Seen, WebUnavailable
from app.websearch.query import EMPTY, MOST_CHARS, MOST_WORDS, UNKNOWN, Refused, chosen, names_something
from app.websearch.service import Found, Reference, WebSearch
from app.websearch.settings import NotNow, Origin, WebPolicy

WEB = "pesquisar_na_internet"
SOURCE = "Internet"
NOT_CHECKED = (
    "Ninguém da loja conferiu o que estas páginas dizem, e isso não faz parte da base técnica. Uma página também não "
    "prova que uma peça serve: abra, leia e confira os códigos antes de usar."
)
FAILED = "A pesquisa na internet não respondeu agora. Tente de novo em alguns minutos."
WITHOUT = "Esta instalação ainda não pesquisa na internet."
CUT = "A busca leva poucas palavras: confira, em “Enviado à busca”, se o principal da pergunta está lá."
STAYED = (
    "Só envio palavras que reconheço como públicas: aparelho, peça, marca, modelo, código e defeito. O resto da "
    "mensagem ficou aqui."
)
OFF = "A pesquisa na internet está desligada nesta empresa. Quem a liga é o proprietário."
REFUSED = {
    NotNow.OFF: OFF,
    NotNow.ROLE: "O seu perfil não pesquisa na internet. Quem decide isso é o proprietário.",
    NotNow.PRIVATE: "Não pesquisei: a mensagem parece ter o nome da empresa, de uma unidade ou de alguém da equipe, e "
    "isso não sai daqui. Escreva a pergunta sem o nome.",
    NotNow.PERSON_DAY: "Você já usou as suas pesquisas na internet das últimas 24 horas.",
    NotNow.COMPANY_DAY: "A empresa já usou as pesquisas na internet das últimas 24 horas.",
    NotNow.CHANGED: "A pesquisa na internet foi reconfigurada enquanto eu pesquisava. Pergunte de novo.",
}


class Withdrawn(Exception):
    """O proprietário mudou a pesquisa, ou a pessoa perdeu o perfil, enquanto ela era feita."""

    def __init__(self, why: NotNow) -> None:
        super().__init__(why)
        self.why = why


@dataclass(frozen=True)
class Search:
    """Uma pesquisa decidida e ainda não feita."""

    words: str  # já são só as públicas: é exatamente o que sai
    origin: Origin
    stayed: bool = False  # se algo da mensagem não saiu


def wanted(message: str, continues: bool = False) -> Search | str:
    """A pesquisa que a pessoa pediu, ou a frase que diz por que nada foi enviado."""
    found, stayed = (Refused(EMPTY), False) if continues and not names_something(message) else chosen(message)
    if isinstance(found, Refused):
        if found.why == EMPTY:
            return "O que devo pesquisar na internet? Escreva o assunto na mesma mensagem."
        if found.why == UNKNOWN:
            return f"Não pesquisei: {found.why}. Escreva de novo com o aparelho, a peça, a marca, o modelo ou o código."
        return f"Não pesquisei: {found.why}. Escreva a pergunta sem isso."
    return Search(found, Origin.MANUAL, stayed)


def unasked(message: str) -> Search | None:
    """Ninguém pediu para isto sair: só as palavras técnicas, as marcas e os códigos escritos nesta mensagem."""
    found, stayed = chosen(message, unasked=True)
    return None if isinstance(found, Refused) else Search(found, Origin.AUTOMATIC, stayed)


async def look(
    web: WebSearch,
    database: Database,
    who: Identity,
    search: Search,
    version: int,
    still: Callable[[], Awaitable[None]] | None = None,
) -> Found | NotNow | None:
    """None: nenhum mecanismo respondeu. A vez é contada antes de qualquer palavra sair."""
    turn = await settings.reserve(database, who, search.origin, re.findall(r"[a-z0-9]+", fold(search.words)))
    if isinstance(turn, NotNow):
        return turn

    async def allowed() -> None:
        if still is not None:
            await still()
        if (why := await settings.standing(database, who, version)) is not None:
            raise Withdrawn(why)

    try:
        found = await web.look(who.company_id, search.words, allowed)
    except WebUnavailable:
        found = None
    except Withdrawn as exc:
        await settings.settle(database, who, turn, None)
        return exc.why
    await settings.settle(database, who, turn, found)
    return found


def text(found: Found) -> str:
    """Sem o que as páginas dizem: esta frase fica guardada."""
    if not found.references:
        return f"Pesquisei “{found.query}” na internet e não achei uma página que fale disso com clareza."
    count = len(found.references)
    pages = "uma página que fala" if count == 1 else f"{count} páginas que falam"
    opened = {0: "Não consegui abrir nenhuma", 1: "Abri uma delas" if count > 1 else "Eu a abri"}
    read = opened.get(found.read, f"Abri {found.read} delas")
    more = "; das outras, o trecho é o que o buscador mostrou" if 0 < found.read < count else ""
    more = more or ("; o trecho é o que o buscador mostrou" if not found.read else "")
    return f"Pesquisei “{found.query}” na internet e achei {pages} disso. {read}{more}. {NOT_CHECKED}"


def table(found: Found) -> dict[str, Any] | None:
    if not found.references:
        return None
    return {
        "titulo": "O que as páginas dizem",
        "colunas": ["Página", "Site", "Trecho", "Página aberta"],
        "linhas": [
            [one.title or None, one.site, one.excerpt, "Sim" if one.seen is Seen.READ else "Não"]
            for one in found.references
        ],
        "nota": "Os trechos não ficam guardados na conversa. Os endereços ficam.",
    }


def kept(one: Reference) -> dict[str, Any]:
    return {
        "titulo": one.title or one.site, "site": one.site, "url": one.url, "acessada_em": one.at.isoformat(),
        "lida": one.seen is Seen.READ,
    }  # fmt: skip


def detail(found: Found, stayed: bool = False) -> dict[str, Any]:
    criteria = [["Enviado à busca", found.query], ["Buscador", found.engine]]
    if found.cached:
        criteria.append(["Resultado", "O mesmo de uma pesquisa igual, feita há menos de uma hora"])
    warnings = [CUT] if len(found.query.split()) >= MOST_WORDS or len(found.query) > MOST_CHARS - 20 else []
    warnings += [STAYED] if stayed else []
    return {
        "criterios": criteria,
        "avisos": warnings,
        "referencias": [kept(one) for one in found.references],
        "simulada": found.simulated,
    }


def beside(first: dict[str, Any], more: dict[str, Any], at: str) -> dict[str, Any]:
    """O que veio de casa e o que veio de fora, na mesma resposta, sem misturar de quem é cada coisa."""
    source = f"{first['fonte']} e {SOURCE.lower()}" if first.get("fonte") else SOURCE
    joined = {
        "fonte": source,
        "em": first.get("em") or at,
        "criterios": [*first.get("criterios", []), *more["criterios"]],
        "avisos": [*first.get("avisos", []), *more["avisos"]],
        "referencias": more["referencias"],
        "simulada": first.get("simulada") or more["simulada"],
    }
    return first | {name: value for name, value in joined.items() if value}


def automatic(policy: WebPolicy | None, role: Role) -> bool:
    return policy is not None and policy.lets(role) and policy.searches(Origin.AUTOMATIC)
