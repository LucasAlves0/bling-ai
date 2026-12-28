"""O adaptador do Google Gemini, pela `streamGenerateContent`, direto por HTTP. Escrito pela documentação pública, lida
em 28/12/2026, e nunca usado de verdade (docs/decisions/0005-gemini-e-modelos-locais.md).

O fim é o fecho da conexão depois de um `finishReason`: não há uma marca final documentada. O que a documentação não diz
vira falha ou consumo desconhecido, e nunca uma suposição.
"""

import base64
from collections.abc import AsyncGenerator, AsyncIterator
from dataclasses import dataclass, field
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
from app.assistant.providers.common import events_of, refused, unreachable, within

URL = "https://generativelanguage.googleapis.com/v1beta/models/{}:streamGenerateContent?alt=sse"

_REFUSALS = {"SAFETY", "RECITATION", "LANGUAGE", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII"}
_SAME = {"description", "enum", "minimum", "maximum", "minItems", "maxItems", "minLength", "maxLength", "pattern"}


def schema_of(found: dict[str, Any]) -> dict[str, Any]:
    """O JSON Schema no subconjunto documentado para `parameters`.

    Ele não tem listas de tipos nem `additionalProperties`. Perder o esquema fechado não abre nada: quem recusa um campo
    a mais é a aplicação, ao conferir a proposta. Um termo que não se conhece é um erro aqui, e não some em silêncio.
    """
    made: dict[str, Any] = {}
    for name, value in found.items():
        if name == "type":
            kinds = [value] if isinstance(value, str) else [one for one in value if one != "null"]
            if len(kinds) != 1:
                raise ValueError("um campo com mais de um tipo não tem tradução")
            made["type"] = kinds[0].upper()
            if not isinstance(value, str) and "null" in value:
                made["nullable"] = True
        elif name == "properties":
            made[name] = {key: schema_of(one) for key, one in value.items()}
        elif name == "items":
            made[name] = schema_of(value)
        elif name == "required":
            made[name] = list(value)
        elif name == "enum":
            made[name] = [one for one in value if one is not None]
        elif name in _SAME:
            made[name] = value
        elif name != "additionalProperties":
            raise ValueError(f"“{name}” não tem tradução")
    return made


def _content(message: Message) -> dict[str, Any]:
    images = [
        {"inlineData": {"mimeType": one.media_type, "data": base64.b64encode(one.data).decode()}}
        for one in message.images
    ]
    role = "user" if message.speaker is Speaker.PERSON else "model"
    return {"role": role, "parts": [*images, {"text": message.text}]}


def _body(prompt: Prompt) -> dict[str, Any]:
    body: dict[str, Any] = {
        "systemInstruction": {"parts": [{"text": prompt.instructions}]},
        "contents": [_content(one) for one in prompt.messages],
        "generationConfig": {
            "maxOutputTokens": prompt.max_output_tokens,
            "thinkingConfig": {"thinkingLevel": "LOW", "includeThoughts": False},
        },
        "store": False,  # vale mais que a configuração do projeto, que pode registrar os pedidos
    }
    if prompt.tools:
        listed = [
            {"name": one.name, "description": one.description, "parameters": schema_of(one.parameters)}
            for one in prompt.tools
        ]
        body["tools"] = [{"functionDeclarations": listed}]
        body["toolConfig"] = {"functionCallingConfig": {"mode": "AUTO"}}
    return body


@dataclass
class _Reading:
    reason: str | None = None
    blocked: bool = False
    counted: dict[str, Any] = field(default_factory=dict)
    proposed: list[ToolProposed] = field(default_factory=list)

    def take(self, event: dict[str, Any]) -> str:
        """O texto deste pedaço. Um campo desconhecido é ignorado; um conhecido em outro formato é uma falha."""
        if error := event.get("error"):
            # No meio da resposta: o pedido pode ter custado, seja qual for o motivo.
            code = error.get("code")
            raise ProviderFailed(refused(code).fault if isinstance(code, int) else Fault.UNREACHABLE)
        self.counted = event.get("usageMetadata") or self.counted
        self.blocked = self.blocked or bool((event.get("promptFeedback") or {}).get("blockReason"))
        text = ""
        for candidate in (event.get("candidates") or [])[:1]:
            for part in (candidate.get("content") or {}).get("parts") or []:
                if part.get("thought"):  # o raciocínio não é a resposta
                    continue
                if call := part.get("functionCall"):
                    arguments = call.get("args") or {}
                    if not isinstance(arguments, dict):
                        raise ProviderFailed(Fault.FORMAT)
                    self.proposed.append(ToolProposed(call["name"], arguments))
                elif said := part.get("text"):
                    if not isinstance(said, str):
                        raise ProviderFailed(Fault.FORMAT)
                    text += said
            self.reason = candidate.get("finishReason") or self.reason
        return text

    def usage(self) -> Usage:
        """A saída é o total menos a entrada: assim o raciocínio, que é cobrado, entra mesmo sem vir separado."""
        read, total = self.counted.get("promptTokenCount"), self.counted.get("totalTokenCount")
        if not all(isinstance(one, int) and one >= 0 for one in (read, total)) or total < read:
            return Usage()
        apart = sum(self.counted.get(one) or 0 for one in ("candidatesTokenCount", "thoughtsTokenCount"))
        return Usage(read, max(total - read, apart), self.counted.get("cachedContentTokenCount") or 0)

    def end(self) -> list[ProviderEvent]:
        if self.blocked or self.reason in _REFUSALS:
            return [Ended(Finish.REFUSED, self.usage())]
        if self.reason == "MAX_TOKENS":
            return [Ended(Finish.LENGTH, self.usage())]  # uma proposta cortada não vale
        if self.reason == "STOP":
            return [*self.proposed, Ended(Finish.TOOL if self.proposed else Finish.COMPLETE, self.usage())]
        # Sem um motivo, foi cortada. Com um que não se conhece, não se sabe o que ela é.
        raise ProviderFailed(Fault.UNREACHABLE if self.reason is None else Fault.FORMAT)


class GeminiProvider:
    name = "google"
    simulated = False

    def __init__(self, key: SecretStr, transport: httpx2.AsyncBaseTransport | None = None) -> None:
        self._key, self._transport = key, transport  # `transport` serve aos testes; None usa a rede

    def stream(self, model: str, prompt: Prompt, *, seconds: float) -> AsyncIterator[ProviderEvent]:
        return within(seconds, self._events(model, prompt, seconds))

    async def _events(self, model: str, prompt: Prompt, seconds: float) -> AsyncGenerator[ProviderEvent, None]:
        # A chave vai no cabeçalho. No endereço, que a documentação também aceita, ela apareceria em registros.
        headers = {"x-goog-api-key": self._key.get_secret_value()}
        reading, started = _Reading(), False
        try:
            async with (
                httpx2.AsyncClient(transport=self._transport, timeout=seconds) as client,
                client.stream("POST", URL.format(model), headers=headers, json=_body(prompt)) as response,
            ):
                if response.status_code != 200:
                    raise refused(response.status_code)
                started = True
                async for event in events_of(response):
                    if text := reading.take(event):
                        yield TextDelta(text)
        except httpx2.HTTPError as exc:
            if started:
                slow = isinstance(exc, httpx2.TimeoutException)
                raise ProviderFailed(Fault.TIMEOUT if slow else Fault.UNREACHABLE) from None
            raise unreachable(exc) from None
        except (KeyError, TypeError, AttributeError):  # um campo conhecido em outro formato
            raise ProviderFailed(Fault.FORMAT) from None
        for one in reading.end():
            yield one
