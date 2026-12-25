"""O que o assistente troca com um provedor de modelo, sem o vocabulário de nenhum deles.

Um adaptador traduz isto para a API de um provedor e de volta. O resto da aplicação não sabe qual está em uso, e nada
que um provedor escreva em um erro passa daqui: só um dos códigos de `Fault`.
"""

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol


class Speaker(StrEnum):
    PERSON = "person"
    ASSISTANT = "assistant"


class Capability(StrEnum):
    """O que um modelo sabe fazer. Faltando uma que a pergunta exige, ela não é enviada a ele."""

    TOOLS = "tools"
    IMAGES = "images"


@dataclass(frozen=True)
class Image:
    media_type: str
    data: bytes = field(repr=False)


@dataclass(frozen=True)
class Message:
    speaker: Speaker
    text: str
    images: tuple[Image, ...] = ()


@dataclass(frozen=True)
class ToolSpec:
    """Uma consulta que o modelo pode propor. `parameters` é um JSON Schema fechado, com todos os campos exigidos."""

    name: str
    description: str
    parameters: dict[str, Any]


@dataclass(frozen=True)
class Prompt:
    instructions: str
    messages: tuple[Message, ...]
    tools: tuple[ToolSpec, ...] = ()
    max_output_tokens: int = 1000

    @property
    def size(self) -> int:
        """Quantos caracteres saem daqui. Serve para limitar e estimar, e não para cobrar."""
        # Imagens não entram na conta: cada provedor as mede de um jeito.
        tools = sum(len(tool.name) + len(tool.description) + len(str(tool.parameters)) for tool in self.tools)
        return len(self.instructions) + sum(len(message.text) for message in self.messages) + tools

    @property
    def bytes(self) -> int:
        """O tamanho do que é enviado. Um token nunca é menor que um byte: serve de teto para o custo do texto."""
        tools = [f"{tool.name}{tool.description}{json.dumps(tool.parameters)}" for tool in self.tools]
        parts = (self.instructions, *(message.text for message in self.messages), *tools)
        return sum(len(part.encode()) for part in parts)

    @property
    def needs(self) -> frozenset[Capability]:
        images = any(message.images for message in self.messages)
        return frozenset(({Capability.TOOLS} if self.tools else set()) | ({Capability.IMAGES} if images else set()))


class Finish(StrEnum):
    COMPLETE = "complete"
    TOOL = "tool"
    LENGTH = "length"  # o limite de saída acabou no meio
    REFUSED = "refused"  # o provedor não quis responder


@dataclass(frozen=True)
class Usage:
    """O que o provedor disse que contou. None é desconhecido, e nunca zero.

    `input_tokens` é a entrada toda, e `cached_tokens` é a parte dela que veio do cache do provedor.
    """

    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_tokens: int | None = None


@dataclass(frozen=True)
class TextDelta:
    text: str


@dataclass(frozen=True)
class ToolProposed:
    """Uma proposta do modelo, ainda não conferida: nem o nome, nem os argumentos."""

    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class Ended:
    """Sempre o último, uma vez só. Uma transmissão que acaba sem ele foi cortada."""

    finish: Finish
    usage: Usage = field(default_factory=Usage)


ProviderEvent = TextDelta | ToolProposed | Ended


class Fault(StrEnum):
    TIMEOUT = "timeout"
    UNREACHABLE = "unreachable"
    CREDENTIALS = "credentials"
    MODEL = "model"  # não existe, ou não está liberado para a conta
    LIMITED = "limited"
    OVERLOADED = "overloaded"
    REJECTED = "rejected"  # o pedido não foi aceito como está
    FORMAT = "format"


class ProviderFailed(Exception):
    """`charged` é False só quando o provedor recusou antes de gerar. Na dúvida, None: pode ter custado."""

    def __init__(self, fault: Fault, *, charged: bool | None = None) -> None:
        self.fault, self.charged = fault, charged
        super().__init__(fault)


class Provider(Protocol):
    name: str
    simulated: bool

    def stream(self, model: str, prompt: Prompt, *, seconds: float) -> AsyncIterator[ProviderEvent]:
        """Uma tentativa, sem repetir sozinho. Fechar o iterador cancela a chamada."""
        ...
