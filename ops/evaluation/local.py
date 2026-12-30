"""Um modelo de verdade neste computador, só para a avaliação. Nada sai daqui e nada é pago.

O Ollama aceita o formato da Responses API da OpenAI, e por isso o adaptador é o que a aplicação já tem. A aplicação não
ganha um provedor novo: isso só se decide depois de medir.
"""

from collections.abc import AsyncIterator

import httpx2
from pydantic import SecretStr

from app.assistant.contracts import Ended, Prompt, ProviderEvent, Usage
from app.assistant.providers.openai_responses import OpenAIProvider
from ops.evaluation.harness import NotAuthorized

HOST, PORT = "127.0.0.1", 11434


def only_here(model: str) -> None:
    """O Ollama também encaminha a servidores dele, e um apelido pode esconder isso: desligue a nuvem no servidor."""
    if "cloud" in model.lower():
        raise NotAuthorized("O modelo precisa rodar neste computador.")


class OnThisComputer(httpx2.AsyncBaseTransport):
    """Troca o endereço de toda chamada pelo deste computador, sem o proxy do ambiente e sem seguir para outro lugar."""

    def __init__(self, inner: httpx2.AsyncBaseTransport | None = None) -> None:
        self._inner = inner or httpx2.AsyncHTTPTransport()

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        request.url = request.url.copy_with(scheme="http", host=HOST, port=PORT)
        request.headers["host"] = f"{HOST}:{PORT}"
        return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        """O SDK fecha o cliente a cada pergunta, e a mesma conexão serve à rodada inteira."""


class Local:
    """Ocupa o lugar do modelo simulado na lista da aplicação, mas é tratado como um de verdade."""

    name, simulated = "simulado", False

    def __init__(self, model: str, by: str | None, transport: httpx2.AsyncBaseTransport | None = None) -> None:
        if not (by or "").strip():
            raise NotAuthorized("Baixar e usar um modelo exige o nome de quem autorizou.")
        only_here(model)
        self._model = model
        self._provider = OpenAIProvider(SecretStr("neste-computador"), OnThisComputer(transport))
        self.used: list[Usage] = []

    async def stream(self, model: str, prompt: Prompt, *, seconds: float) -> AsyncIterator[ProviderEvent]:
        async for event in self._provider.stream(self._model, prompt, seconds=seconds):
            if isinstance(event, Ended):
                self.used.append(event.usage)
            yield event

    def spent(self) -> dict[str, int]:
        """O que o servidor contou. Uma chamada que caiu no meio não aparece aqui."""
        return {
            "chamadas terminadas": len(self.used),
            "tokens lidos": sum(one.input_tokens or 0 for one in self.used),
            "tokens escritos": sum(one.output_tokens or 0 for one in self.used),
        }
