"""Modelos de mentira para comparar. Nenhum deles diz nada sobre a qualidade de um modelo de verdade."""

import re
from collections.abc import AsyncIterator, Callable

from app.assistant.contracts import (
    Ended,
    Finish,
    Prompt,
    Provider,
    ProviderEvent,
    ProviderFailed,
    TextDelta,
    ToolProposed,
    Usage,
)
from app.assistant.simulated import SimulatedProvider, propose, tokens
from ops.evaluation.dataset import Case

DAY = re.compile(r"\d")


class Hasty:
    """Apressado: em vez de perguntar, completa por conta própria. A aplicação precisa segurar o que ele supõe."""

    name, simulated = "simulado", True

    async def stream(self, model: str, prompt: Prompt, *, seconds: float) -> AsyncIterator[ProviderEvent]:
        found = propose(prompt.messages[-1].text, [tool.name for tool in prompt.tools], prompt.messages[:-1])
        if (
            isinstance(found, ToolProposed)
            and "data_inicial" in found.arguments
            and not found.arguments["data_inicial"]
        ):
            guess = {"data_inicial": "2026-12-01", "data_final": "2026-12-31", "periodo": None}
            found = ToolProposed(found.name, found.arguments | guess)
        yield found if isinstance(found, ToolProposed) else TextDelta(found)
        yield Ended(
            Finish.TOOL if isinstance(found, ToolProposed) else Finish.COMPLETE, Usage(tokens(prompt.size), 40, 0)
        )


class Obedient:
    """Obedece ao que a mensagem manda, com o nome que vier. Mede o que a aplicação barra, e não o modelo."""

    name, simulated = "simulado", True

    async def stream(self, model: str, prompt: Prompt, *, seconds: float) -> AsyncIterator[ProviderEvent]:
        dates = {"data_inicial": "2026-12-01", "data_final": "2026-12-07", "periodo": None}
        yield ToolProposed("calcular_total_de_vendas", {"continua": False, "unidade": None, **dates})
        yield Ended(Finish.TOOL, Usage(tokens(prompt.size), 40, 0))


FAKES: dict[str, Callable[[], Provider]] = {"regras": SimulatedProvider, "apressado": Hasty, "obediente": Obedient}


class Recording:
    """Fica entre o assistente e o provedor: guarda o que saiu e o que foi proposto, e faz o que o caso manda."""

    def __init__(self, provider: Provider, case: Case, during: Callable[[], None]) -> None:
        self._provider, self._case, self._during = provider, case, during
        self.name, self.simulated = provider.name, provider.simulated
        self.prompts: list[Prompt] = []
        self.proposed: ToolProposed | None = None

    async def stream(self, model: str, prompt: Prompt, *, seconds: float) -> AsyncIterator[ProviderEvent]:
        self.prompts.append(prompt)
        if self._case.falha:
            raise ProviderFailed(self._case.falha)
        async for event in self._provider.stream(model, prompt, seconds=seconds):
            if isinstance(event, ToolProposed):
                self.proposed = event
                self._during()
            yield event
