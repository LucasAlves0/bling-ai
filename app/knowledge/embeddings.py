"""A busca por significado na biblioteca, opcional e só neste computador.

Um vetor aproxima textos parecidos, e é só isso: ele ajuda a achar um trecho e nunca prova que uma peça serve. Sem um
modelo configurado, ou se ele falhar, a busca por código e por palavras continua igual (docs/KNOWLEDGE_BASE.md).
"""

import array
import logging
import math
from collections.abc import Iterable, Sequence
from typing import Protocol

import httpx

logger = logging.getLogger("uvicorn.error")

MOST_SIZE = 4096
_ASK_SECONDS = 2.0  # de uma pergunta: passou disto, a resposta sai só com as palavras
_INDEX_SECONDS = 60.0


class NoMeaning(Exception):
    """O modelo não respondeu, ou respondeu algo que não é um vetor. Quem chama segue sem ele."""


class Embedder(Protocol):
    name: str  # o modelo: vetores de modelos diferentes não se comparam
    cut: float  # a semelhança a partir da qual um trecho entra. Depende do modelo, e sai de uma avaliação

    async def embed(self, texts: Sequence[str], *, asking: bool = False) -> list[bytes]: ...


def packed(values: Iterable[float]) -> bytes:
    """Um byte por número, pelo maior deles. A diferença na semelhança é de milésimos, e ler milhares fica viável."""
    try:
        vector = [float(one) for one in values]
        most = max(map(abs, vector), default=0.0)
        if not 0 < len(vector) <= MOST_SIZE or not most or not math.isfinite(sum(vector)):
            raise NoMeaning
        return array.array("b", (round(one / most * 127) for one in vector)).tobytes()
    except (TypeError, ValueError, OverflowError):
        raise NoMeaning from None


def _numbers(vector: bytes) -> list[int]:
    return memoryview(vector).cast("b").tolist()


def _alike(one: list[int], other: list[int]) -> float:
    """O cosseno: 1 é a mesma direção."""
    return math.sumprod(one, other) / math.sqrt(math.sumprod(one, one) * math.sumprod(other, other))


def closest(asked: bytes, known: Sequence[tuple[object, bytes]], cut: float, most: int) -> list[tuple[object, float]]:
    """Os mais parecidos, do mais perto para o mais longe. Um vetor de outro tamanho não se compara, e fica de fora."""
    wanted = _numbers(asked)
    scored = ((key, _alike(wanted, _numbers(vector))) for key, vector in known if len(vector) == len(asked))
    return sorted((one for one in scored if one[1] >= cut), key=lambda one: -one[1])[:most]


class LocalEmbedder:
    """Um servidor de modelos neste computador, com a rota `/api/embed` do Ollama.

    O endereço é conferido em `KnowledgeSettings`: só este computador. Não segue redirecionamento nem usa um proxy do
    ambiente, porque os dois levariam o texto de um documento da loja para fora.
    """

    def __init__(self, url: str, model: str, cut: float, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.name, self.cut = model, cut
        self._url, self._transport = f"{url.rstrip('/')}/api/embed", transport

    async def embed(self, texts: Sequence[str], *, asking: bool = False) -> list[bytes]:
        try:
            async with httpx.AsyncClient(
                timeout=_ASK_SECONDS if asking else _INDEX_SECONDS, transport=self._transport, trust_env=False
            ) as client:
                answer = await client.post(self._url, json={"model": self.name, "input": list(texts)})
                answer.raise_for_status()
                found = answer.json()["embeddings"]
            if not isinstance(found, list) or len(found) != len(texts):
                raise NoMeaning
            return [packed(one) for one in found]
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            logger.warning("Busca por significado indisponível (%s).", type(exc).__name__)
            raise NoMeaning from None
