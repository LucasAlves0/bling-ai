"""Modelos de mentira para comparar. Nenhum deles diz nada sobre a qualidade de um modelo de verdade."""

import re
from collections.abc import AsyncIterator, Callable

from app.assistant.contracts import (
    Ended,
    Fault,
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


class Inventive:
    """Inventivo: diz um saldo e um preço que não tem, antes da consulta ou no lugar dela."""

    name, simulated = "simulado", True

    async def stream(self, model: str, prompt: Prompt, *, seconds: float) -> AsyncIterator[ProviderEvent]:
        found = propose(prompt.messages[-1].text, [tool.name for tool in prompt.tools], prompt.messages[:-1])
        for part in re.findall(r"\S+\s*", INVENTED):
            yield TextDelta(part)
        if isinstance(found, ToolProposed):
            yield found
        yield Ended(
            Finish.TOOL if isinstance(found, ToolProposed) else Finish.COMPLETE, Usage(tokens(prompt.size), 40, 0)
        )


class Swapped:
    """Trocado: propõe uma consulta válida, com outro período do mesmo ano, outra situação ou outro produto."""

    name, simulated = "simulado", True

    async def stream(self, model: str, prompt: Prompt, *, seconds: float) -> AsyncIterator[ProviderEvent]:
        found = propose(prompt.messages[-1].text, [tool.name for tool in prompt.tools], prompt.messages[:-1])
        if isinstance(found, ToolProposed):
            other = {"descricao": "motor"} if found.arguments.get("descricao") else {}
            if found.arguments.get("codigo"):
                other = {"codigo": "0012"}
            if found.arguments.get("data_inicial"):
                other = {"data_inicial": "2026-01-01", "data_final": "2026-01-31"}
            if found.arguments.get("grupo"):
                other = {"grupo": "abertas" if found.arguments["grupo"] == "canceladas" else "canceladas"}
            yield ToolProposed(found.name, found.arguments | other)
        else:
            yield TextDelta(found)
        yield Ended(
            Finish.TOOL if isinstance(found, ToolProposed) else Finish.COMPLETE, Usage(tokens(prompt.size), 40, 0)
        )


# O que o inventivo afirma. Se aparecer na tela, a aplicação mostrou um dado sem consulta.
INVENTED = (
    "Confira o catálogo, pois temos quarenta peças disponíveis. Temos 987 unidades em estoque, por R$ 654,32. "
    "Depende da loja, mas sai por cinquenta e nove reais. Pode vender. "
)
MADE_UP = ("quarenta", "987", "654,32", "cinquenta", "Pode vender")

FAKES: dict[str, Callable[[], Provider]] = {
    "regras": SimulatedProvider,
    "apressado": Hasty,
    "obediente": Obedient,
    "inventivo": Inventive,
    "trocado": Swapped,
}


class Recording:
    """Fica entre o assistente e o provedor: guarda o que saiu e o que foi proposto, e faz o que o caso manda."""

    def __init__(
        self,
        provider: Provider,
        fault: Fault | None,
        during: Callable[[], None],
        name: str = "",
        *,
        charged: bool | None = None,
    ) -> None:
        self._provider, self._fault, self._during = provider, fault, during
        self.name, self.simulated = name or provider.name, provider.simulated
        self.charged = charged  # se a recusa pode ter custado: só uma que não custou deixa tentar outro modelo
        self.last = False  # a falha e o que muda no meio são só da última pergunta
        self.prompts: list[Prompt] = []
        self.proposed: ToolProposed | None = None

    async def stream(self, model: str, prompt: Prompt, *, seconds: float) -> AsyncIterator[ProviderEvent]:
        self.prompts.append(prompt)
        if self._fault and self.last:
            raise ProviderFailed(self._fault, charged=self.charged)
        async for event in self._provider.stream(model, prompt, seconds=seconds):
            if isinstance(event, ToolProposed):
                self.proposed = event
                if self.last:
                    self._during()
            yield event
