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
from app.knowledge.index import category, named
from app.websearch import settings
from app.websearch.contracts import Seen, WebUnavailable
from app.websearch.query import EMPTY, Refused, public
from app.websearch.service import Found, Reference, WebSearch
from app.websearch.settings import NotNow, Origin, WebPolicy

WEB = "pesquisar_na_internet"
SOURCE = "Internet"
NOT_CHECKED = (
    "Isto é o que páginas públicas dizem. Ninguém da loja conferiu, e não faz parte da base técnica: abra a página "
    "antes de usar."
)
NOT_PROOF = "Uma página da internet não prova que uma peça serve. Confira o código da peça e o modelo do aparelho."
SIMULATED = "Páginas inventadas, para demonstração."
FAILED = "A pesquisa na internet não respondeu agora. Tente de novo em alguns minutos."
WITHOUT = "Esta instalação ainda não pesquisa na internet."
OFF = "A pesquisa na internet está desligada nesta empresa. Quem a liga é o proprietário."
REFUSED = {
    NotNow.OFF: OFF,
    NotNow.ROLE: "O seu perfil não pesquisa na internet. Quem decide isso é o proprietário.",
    NotNow.PRIVATE: "Não pesquisei: a mensagem parece ter o nome da empresa, de uma unidade ou de alguém da equipe, e "
    "isso não sai daqui. Escreva a pergunta sem o nome.",
    NotNow.PERSON_DAY: "Você já usou as suas pesquisas na internet das últimas 24 horas.",
    NotNow.COMPANY_DAY: "A empresa já usou as pesquisas na internet das últimas 24 horas.",
}


class Withdrawn(Exception):
    """O proprietário desligou a pesquisa, ou tirou o perfil, enquanto ela era feita."""


@dataclass(frozen=True)
class Search:
    """Uma pesquisa decidida e ainda não feita."""

    words: str  # já são só as públicas: é exatamente o que sai
    origin: Origin


def wanted(message: str) -> Search | str:
    """A pesquisa que a pessoa pediu, ou a frase que diz por que nada foi enviado."""
    found = public(message)
    if isinstance(found, Refused):
        if found.why == EMPTY:
            return "O que devo pesquisar na internet? Escreva o assunto na mesma mensagem."
        return f"Não pesquisei: {found.why}. Escreva a pergunta sem isso."
    return Search(found, Origin.MANUAL)


def unasked(message: str) -> Search | None:
    """A mesma leitura, mais severa: ninguém pediu para isto sair."""
    found = public(message, unasked=True)
    return None if isinstance(found, Refused) else Search(found, Origin.AUTOMATIC)


def about(asked: Any, message: str) -> Search | None:
    """De uma pergunta técnica sem prova, só os dados do aparelho e da peça, já lidos. O resto da frase não sai.

    A etiqueta fica de fora: nela, um número de série se confunde com o código do modelo.
    """
    words = asked.words if asked.words and not isinstance(public(message, unasked=True), Refused) else None
    parts = [
        *(("erro", asked.error) if asked.error else ()), words, asked.category and category(asked.category),
        asked.part, asked.other, asked.brand and named(asked.brand), asked.model,
    ]  # fmt: skip
    if not (asked.error or asked.part or asked.model):
        return None
    return unasked(" ".join(one for one in parts if one).lower())


async def look(
    web: WebSearch, database: Database, who: Identity, search: Search, still: Callable[[], Awaitable[None]] | None
) -> Found | NotNow | None:
    """None: nenhum mecanismo respondeu. A vez é contada antes de qualquer palavra sair."""
    turn = await settings.reserve(database, who, search.origin, re.findall(r"[a-z0-9]+", fold(search.words)))
    if isinstance(turn, NotNow):
        return turn

    async def allowed() -> None:
        if still is not None:
            await still()
        if not (await settings.read(database, who)).searches(search.origin):
            raise Withdrawn()

    try:
        found = await web.look(who.company_id, search.words, allowed)
    except WebUnavailable:
        found = None
    except Withdrawn:
        await settings.settle(database, who, turn, None)
        return NotNow.OFF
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


def detail(found: Found, fits: bool) -> dict[str, Any]:
    criteria = [["Enviado à busca", found.query], ["Buscador", found.engine]]
    if found.cached:
        criteria.append(["Resultado", "O mesmo de uma pesquisa igual, feita há menos de uma hora"])
    warnings = [NOT_PROOF] if fits and found.references else []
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
