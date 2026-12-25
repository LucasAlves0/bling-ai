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
class Model:
    key: str
    provider: str
    api_name: str  # como o provedor o chama
    label: str
    capabilities: frozenset[Capability]
    max_output_tokens: int
    status: Status = Status.ACTIVE
    simulated: bool = False

    def lacks(self, needs: Collection[Capability]) -> frozenset[Capability]:
        return frozenset(needs) - self.capabilities


_BOTH = frozenset(Capability)

# Os nomes dos modelos reais vêm da documentação de cada provedor, lida em 25/12/2026.
CATALOG: Mapping[str, Model] = {
    model.key: model
    for model in (
        Model("simulado", "simulado", "simulado", "Simulado", _BOTH, 4000, simulated=True),
        Model("simulado-reserva", "simulado-b", "simulado", "Simulado de reserva", _BOTH, 4000, simulated=True),
        Model(
            "simulado-sem-imagens",
            "simulado",
            "simulado",
            "Simulado sem imagens",
            frozenset({Capability.TOOLS}),
            4000,
            simulated=True,
        ),
        Model("openai-gpt-6-luna", "openai", "gpt-6-luna", "GPT-6 Luna", _BOTH, 16_000),
        Model("anthropic-haiku-5.5", "anthropic", "claude-haiku-5-5", "Claude Haiku 5.5", _BOTH, 16_000),
        Model("anthropic-sonnet-5.6", "anthropic", "claude-sonnet-5-6", "Claude Sonnet 5.6", _BOTH, 16_000),
    )
}
