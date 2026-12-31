"""O adaptador da OpenAI, pela Responses API e pelo SDK que a aplicação já usa."""

import base64
from collections.abc import AsyncGenerator, AsyncIterator
from typing import Any

import httpx2
import openai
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

_FAILED = {"rate_limit_exceeded": Fault.LIMITED, "server_error": Fault.UNREACHABLE}


def _content(message: Message) -> str | list[dict[str, Any]]:
    if not message.images:
        return message.text
    images = [
        {"type": "input_image", "image_url": f"data:{one.media_type};base64,{base64.b64encode(one.data).decode()}"}
        for one in message.images
    ]
    return [*images, {"type": "input_text", "text": message.text}]


def _usage(found: Any) -> Usage:
    if found is None:
        return Usage()
    details = getattr(found, "input_tokens_details", None)
    return Usage(found.input_tokens, found.output_tokens, getattr(details, "cached_tokens", None))


URL = "https://api.openai.com/v1"  # fixo: OPENAI_BASE_URL levaria a chave e a pergunta a outro lugar


class OpenAIProvider:
    name = "openai"
    simulated = False

    def __init__(self, key: SecretStr, transport: httpx2.AsyncBaseTransport | None = None) -> None:
        self._key, self._transport = key, transport  # `transport` serve aos testes; None usa a rede

    def stream(self, model: str, prompt: Prompt, *, seconds: float) -> AsyncIterator[ProviderEvent]:
        return within(seconds, self._events(model, prompt, seconds))

    async def _events(self, model: str, prompt: Prompt, seconds: float) -> AsyncGenerator[ProviderEvent, None]:
        client = openai.AsyncOpenAI(
            api_key=self._key.get_secret_value(),
            base_url=URL,
            timeout=seconds,
            max_retries=0,
            http_client=httpx2.AsyncClient(transport=self._transport) if self._transport else None,
        )
        proposed: list[ToolProposed] = []
        declined = False
        async with client:
            try:
                async with await client.responses.create(
                    model=model,
                    instructions=prompt.instructions,
                    input=[
                        {"role": "user" if one.speaker is Speaker.PERSON else "assistant", "content": _content(one)}
                        for one in prompt.messages
                    ],
                    tools=[
                        {
                            "type": "function",
                            "name": tool.name,
                            "description": tool.description,
                            "parameters": tool.parameters,
                            "strict": True,
                        }
                        for tool in prompt.tools
                    ],
                    max_output_tokens=prompt.max_output_tokens,
                    parallel_tool_calls=False,
                    store=False,
                    stream=True,
                ) as events:
                    async for event in events:
                        match event.type:
                            case "response.output_text.delta":
                                yield TextDelta(event.delta)
                            case "response.refusal.delta":
                                declined = True
                            case "response.output_item.done" if event.item.type == "function_call":
                                proposed.append(ToolProposed(event.item.name, arguments_of(event.item.arguments)))
                            case "response.completed":
                                for one in proposed:
                                    yield one
                                finish = Finish.TOOL if proposed else Finish.REFUSED if declined else Finish.COMPLETE
                                yield Ended(finish, _usage(event.response.usage))
                                return
                            case "response.incomplete":
                                yield Ended(_cut(event.response), _usage(event.response.usage))
                                return
                            case "response.failed":
                                code = event.response.error.code if event.response.error else None
                                raise ProviderFailed(_FAILED.get(code, Fault.REJECTED))
            except openai.APIStatusError as exc:
                raise refused(exc.status_code) from None
            except openai.APIConnectionError as exc:
                raise unreachable(exc.__cause__) from None
            except (openai.OpenAIError, httpx2.HTTPError) as exc:  # no meio da resposta: pode ter custado
                raise ProviderFailed(
                    Fault.TIMEOUT if isinstance(exc, httpx2.TimeoutException) else Fault.UNREACHABLE
                ) from None
        raise ProviderFailed(Fault.UNREACHABLE)


def _cut(response: Any) -> Finish:
    reason = response.incomplete_details.reason if response.incomplete_details else None
    if reason == "max_output_tokens":
        return Finish.LENGTH
    if reason == "content_filter":
        return Finish.REFUSED
    raise ProviderFailed(Fault.FORMAT)
