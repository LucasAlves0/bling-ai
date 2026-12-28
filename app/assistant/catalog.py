"""Os modelos que a aplicação conhece. Estar aqui não liga nenhum: falta a chave no servidor e a aprovação da empresa.

O nome interno (`key`) é o que fica guardado, e nunca muda de significado. Um modelo que saiu de uso continua na lista
como aposentado, para as respostas antigas ainda dizerem quem as escreveu.
"""

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from enum import StrEnum

from app.assistant.contracts import Capability


class Status(StrEnum):
    ACTIVE = "active"
    RETIRED = "retired"


@dataclass(frozen=True)
class Price:
    """Em bilionésimos de dólar por token. `version` fica gravada em cada chamada: um preço novo é outra versão."""

    input: int
    output: int
    cached: int
    version: str
    source: str


@dataclass(frozen=True)
class Model:
    key: str
    provider: str
    api_name: str  # como o provedor o chama
    label: str
    capabilities: frozenset[Capability]
    max_input_tokens: int  # até onde este preço vale
    max_output_tokens: int
    price: Price | None  # sem um preço conferido, o modelo não é usado
    status: Status = Status.ACTIVE
    simulated: bool = False

    def lacks(self, needs: Collection[Capability]) -> frozenset[Capability]:
        return frozenset(needs) - self.capabilities


_BOTH = frozenset(Capability)
_INVENTED = Price(1000, 5000, 100, "simulado-1", "Inventado, para testes")

# Os nomes e os preços dos modelos reais vêm da documentação de cada provedor, lida em 25/12/2026.
_OPENAI = "https://developers.openai.com/api/docs/pricing"
_ANTHROPIC = "https://platform.claude.com/docs/en/about-claude/pricing"
_LUNA = Price(125, 500, 10, "2026-12-25", _OPENAI)  # a entrada pelo preço de gravar no cache, que é o maior
_HAIKU = Price(100, 500, 10, "2026-12-25", _ANTHROPIC)
_SONNET = Price(2000, 10_000, 2000, "2026-12-25", _ANTHROPIC)  # o preço do cache não foi conferido: vale o cheio
_GOOGLE = "https://aistudio.google.com/docs/pricing"
_HELIUM = Price(1875, 7500, 75, "2026-12-28", _GOOGLE)  # gravar no cache custa 1,25 da entrada a partir de 12/01/2027
_FLASH_LITE = Price(300, 2500, 30, "2026-12-28", _GOOGLE)
CATALOG: Mapping[str, Model] = {
    model.key: model
    for model in (
        Model("simulado", "simulado", "simulado", "Simulado", _BOTH, 100_000, 4000, _INVENTED, simulated=True),
        Model(
            "simulado-reserva",
            "simulado-b",
            "simulado",
            "Simulado de reserva",
            _BOTH,
            100_000,
            4000,
            _INVENTED,
            simulated=True,
        ),
        Model(
            "simulado-sem-imagens",
            "simulado",
            "simulado",
            "Simulado sem imagens",
            frozenset({Capability.TOOLS}),
            100_000,
            4000,
            _INVENTED,
            simulated=True,
        ),
        Model("openai-gpt-6-luna", "openai", "gpt-6-luna", "GPT-6 Luna", _BOTH, 272_000, 16_000, _LUNA),
        Model(
            "anthropic-haiku-5.5", "anthropic", "claude-haiku-5-5", "Claude Haiku 5.5", _BOTH, 100_000, 16_000, _HAIKU
        ),
        Model(
            "anthropic-sonnet-5.6",
            "anthropic",
            "claude-sonnet-5-6",
            "Claude Sonnet 5.6",
            _BOTH,
            100_000,
            16_000,
            _SONNET,
        ),
        Model("google-helium", "google", "gemini-helium", "Gemini Helium", _BOTH, 100_000, 16_000, _HELIUM),
        Model(
            "google-3.5-flash-lite",
            "google",
            "gemini-3.5-flash-lite",
            "Gemini 3.5 Flash-Lite",
            _BOTH,
            100_000,
            16_000,
            _FLASH_LITE,
        ),
    )
}
