"""O adaptador da Anthropic, pela Messages API, direto por HTTP. Escrito pela documentação e nunca usado de verdade.

Sem o SDK dela: a aplicação usa um só pedido, e o HTTPX já está instalado. Uma dependência a mais só se pagaria com
o uso aprovado. A proposta de uma ferramenta só vale quando a mensagem termina com `tool_use`: antes disso, o último
bloco pode estar incompleto.
"""

import base64
import json
from collections.abc import AsyncGenerator, AsyncIterator
from dataclasses import dataclass
from typing import Any

import httpx2
from pydantic import SecretStr

from app.assistant.contracts import (
    Ended,
    Fault,
    Finish,
    Message,
    Prompt,
    ProviderEvent,
    ProviderFailed,
    Speaker,
    TextDelta,
    ToolProposed,
    Usage,
)
from app.assistant.providers.common import arguments_of, refused, unreachable, within

URL = "https://api.anthropic.com/v1/messages"
VERSION = "2026-10-21"
MAX_STREAM_CHARS = 1_000_000

_FINISHES = {
    "end_turn": Finish.COMPLETE,
    "tool_use": Finish.TOOL,
    "max_tokens": Finish.LENGTH,
    "model_context_window_exceeded": Finish.LENGTH,
    "refusal": Finish.REFUSED,
}
_ERRORS = {
    "rate_limit_error": Fault.LIMITED,
    "overloaded_error": Fault.OVERLOADED,
    "timeout_error": Fault.TIMEOUT,
    "api_error": Fault.UNREACHABLE,
}


def _content(message: Message) -> str | list[dict[str, Any]]:
    if not message.images:
        return message.text
    images = [
        {
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": one.media_type,
                "data": base64.b64encode(one.data).decode(),
            },
        }
        for one in message.images
    ]
    return [*images, {"type": "text", "text": message.text}]


def _body(model: str, prompt: Prompt) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": model,
        "max_tokens": prompt.max_output_tokens,
        "stream": True,
        "output_config": {"effort": "low"},  # o raciocínio conta no limite de saída
        "system": prompt.instructions,
        "messages": [
            {"role": "user" if one.speaker is Speaker.PERSON else "assistant", "content": _content(one)}
            for one in prompt.messages
        ],
    }
    if prompt.tools:
        body["tools"] = [
            {
                "name": tool.name,
                "description": tool.description,
                "input_schema": tool.parameters,
                "strict": True,
            }
            for tool in prompt.tools
        ]
        body["tool_choice"] = {"type": "auto", "disable_parallel_tool_use": True}
    return body


async def _messages(response: httpx2.Response) -> AsyncIterator[dict[str, Any]]:
    """O JSON de cada evento. O tipo vem dentro dele, então a linha `event:` não é necessária."""
    data: list[str] = []
    size = 0
    async for line in response.aiter_lines():
        size += len(line)
        if size > MAX_STREAM_CHARS:
            raise ProviderFailed(Fault.FORMAT)
        if line.startswith("data:"):
            data.append(line[5:].removeprefix(" "))
        elif not line and data:
            try:
                found = json.loads("\n".join(data))
            except ValueError:
                raise ProviderFailed(Fault.FORMAT) from None
            data = []
            if isinstance(found, dict):
                yield found


@dataclass
class _Reading:
    """O que já chegou de uma mensagem. Eventos e blocos desconhecidos são ignorados: a API pode ganhar outros."""

    reads: int | None = None
    cached: int | None = None
    written: int | None = None
    reason: str | None = None

    def __post_init__(self) -> None:
        self.tools: dict[int, tuple[str, list[str]]] = {}

    def usage(self) -> Usage:
        return Usage(self.reads, self.written, self.cached)

    def count(self, usage: dict[str, Any]) -> None:
        # Aqui a entrada vem separada do que veio do cache. O contrato soma tudo, como a OpenAI.
        if (fresh := usage.get("input_tokens")) is not None:
            self.cached = usage.get("cache_read_input_tokens") or 0
            self.reads = fresh + self.cached + (usage.get("cache_creation_input_tokens") or 0)
        self.written = usage.get("output_tokens", self.written)

    def take(self, event: dict[str, Any]) -> TextDelta | None:
        kind = event.get("type")
        if kind == "message_start":
            self.count(event["message"].get("usage") or {})
        elif kind == "content_block_start" and event["content_block"].get("type") == "tool_use":
            self.tools[event["index"]] = (event["content_block"]["name"], [])
        elif kind == "content_block_delta":
            delta = event["delta"]
            if delta.get("type") == "text_delta":
                return TextDelta(delta["text"])
            if delta.get("type") == "input_json_delta" and event["index"] in self.tools:
                self.tools[event["index"]][1].append(delta["partial_json"])
        elif kind == "message_delta":
            self.reason = event["delta"].get("stop_reason") or self.reason
            self.count({key: value for key, value in (event.get("usage") or {}).items() if key == "output_tokens"})
        elif kind == "error":
            raise ProviderFailed(_ERRORS.get((event.get("error") or {}).get("type"), Fault.REJECTED))
        return None

    def end(self) -> list[ProviderEvent]:
        finish = _FINISHES.get(self.reason or "")
        if finish is None:  # inclusive um motivo novo: não dá para saber se a resposta está inteira
            raise ProviderFailed(Fault.FORMAT)
        proposed = [ToolProposed(name, arguments_of("".join(text))) for name, text in self.tools.values()]
        return [*(proposed if finish is Finish.TOOL else []), Ended(finish, self.usage())]


class AnthropicProvider:
    name = "anthropic"
    simulated = False

    def __init__(self, key: SecretStr, transport: httpx2.AsyncBaseTransport | None = None) -> None:
        self._key, self._transport = key, transport  # `transport` serve aos testes; None usa a rede

    def stream(self, model: str, prompt: Prompt, *, seconds: float) -> AsyncIterator[ProviderEvent]:
        return within(seconds, self._events(model, prompt, seconds))

    async def _events(self, model: str, prompt: Prompt, seconds: float) -> AsyncGenerator[ProviderEvent, None]:
        headers = {"x-api-key": self._key.get_secret_value(), "anthropic-version": VERSION}
        reading = _Reading()
        started = False
        try:
            async with (
                httpx2.AsyncClient(transport=self._transport, timeout=seconds) as client,
                client.stream("POST", URL, headers=headers, json=_body(model, prompt)) as response,
            ):
                if response.status_code != 200:
                    raise refused(response.status_code)
                started = True
                async for event in _messages(response):
                    if event.get("type") == "message_stop":
                        for one in reading.end():
                            yield one
                        return
                    if text := reading.take(event):
                        yield text
        except httpx2.HTTPError as exc:
            if started:
                slow = isinstance(exc, httpx2.TimeoutException)
                raise ProviderFailed(Fault.TIMEOUT if slow else Fault.UNREACHABLE) from None
            raise unreachable(exc) from None
        except (KeyError, TypeError, AttributeError):  # um evento conhecido em outro formato
            raise ProviderFailed(Fault.FORMAT) from None
        raise ProviderFailed(Fault.UNREACHABLE)
