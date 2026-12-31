"""Quem procura. O real é um SearXNG do próprio operador; o outro é inventado, para a demonstração e os testes."""

import json
from collections.abc import Sequence
from typing import Any

import httpx2

from app.websearch.contracts import Hit, NothingHeard, WebUnavailable

MOST_BYTES = 1_000_000
SECONDS = 5.0


class SearXNG:
    """Um metabuscador livre, em um endereço escolhido só por quem opera o servidor. Nunca pela pessoa nem pelo modelo.

    Ele precisa ter `json` em `search.formats`. O endereço pode ser interno: as conferências de `fetch.py` valem para o
    que vem de fora, e este vem da configuração.
    """

    simulated = False
    price = 0

    def __init__(self, address: str, transport: httpx2.AsyncBaseTransport | None = None, name: str = "SearXNG") -> None:
        self.name = name
        self._address, self._transport = address.rstrip("/") + "/search", transport

    async def search(self, query: str, limit: int) -> tuple[Hit, ...]:
        # Em POST, as palavras não ficam no registro de acessos do buscador nem no de um intermediário.
        sent = {"q": query, "format": "json", "language": "pt-BR", "safesearch": "1", "categories": "general"}
        try:
            async with (
                httpx2.AsyncClient(
                    transport=self._transport, follow_redirects=False, trust_env=False, timeout=SECONDS
                ) as client,
                client.stream("POST", self._address, data=sent, headers={"Accept": "application/json"}) as answer,
            ):
                if answer.status_code != 200:
                    raise WebUnavailable(f"HTTP {answer.status_code}")
                body = bytearray()
                async for part in answer.aiter_bytes():
                    body += part
                    if len(body) > MOST_BYTES:
                        raise WebUnavailable("grande demais")
            document = json.loads(body)
        except (httpx2.HTTPError, httpx2.InvalidURL, OSError, ValueError, RecursionError):
            raise WebUnavailable("sem resposta") from None
        found = document.get("results") if isinstance(document, dict) else None
        if not isinstance(found, list):
            raise WebUnavailable("formato")
        hits = tuple(hit for one in found[: limit * 3] if (hit := _hit(one)))[:limit]
        # Vazio porque os buscadores de origem recusaram não é o mesmo que não existir.
        if not hits and document.get("unresponsive_engines"):
            raise NothingHeard("os buscadores de origem não responderam")
        return hits


def _hit(one: Any) -> Hit | None:
    if not isinstance(one, dict):
        return None
    url, title, snippet = one.get("url"), one.get("title"), one.get("content")
    if not isinstance(url, str) or not isinstance(title, str):
        return None
    return Hit(url, title, snippet if isinstance(snippet, str) else "")


class SimulatedEngine:
    """Páginas inventadas, em um domínio que não existe. A produção recusa um assistente que a use."""

    name = "Busca simulada"
    simulated = True
    price = 0

    def __init__(self, hits: Sequence[Hit] = ()) -> None:
        self.hits = tuple(hits)
        self.asked: list[str] = []

    async def search(self, query: str, limit: int) -> tuple[Hit, ...]:
        self.asked.append(query)
        return self.hits[:limit]
