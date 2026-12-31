"""O que uma busca devolve, sem depender de quem a faz."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol


class WebUnavailable(Exception):
    """Este mecanismo não respondeu. O próximo da lista pode tentar."""


class NothingHeard(WebUnavailable):
    """Voltou vazio porque quem ele consulta não respondeu. A pergunta também pode ser a causa: não conta contra ele."""


@dataclass(frozen=True)
class Hit:
    """O que o buscador disse de uma página. Nada disto foi conferido: é dado de fora, e nunca uma instrução."""

    url: str
    title: str
    snippet: str


class SearchEngine(Protocol):
    """Quem procura. Só entra na lista um mecanismo cujo contrato permita guardar o endereço do que foi mostrado."""

    @property
    def name(self) -> str: ...

    @property
    def simulated(self) -> bool: ...

    @property
    def price(self) -> int:
        """Quanto custa cada pesquisa, em bilionésimos de dólar. Zero para um buscador próprio."""
        ...

    async def search(self, query: str, limit: int) -> tuple[Hit, ...]:
        """No máximo `limit` resultados. WebUnavailable: não respondeu, ou respondeu algo que não dá para usar."""
        ...


class Seen(StrEnum):
    READ = "lida"  # a página foi aberta, e o trecho é dela
    LISTED = "não aberta"  # só o que o buscador mostrou
