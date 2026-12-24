"""O que uma conexão externa guarda e informa, sem depender de como é guardada.

São três coisas diferentes, e nenhuma se deduz da outra: a empresa no Teseu, o conector por onde se fala
com o Bling e a conta do Bling que está do outro lado.
"""

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Protocol

# Antes de vencer de fato: um acesso que vence no meio da consulta seria recusado.
_MARGIN = timedelta(seconds=30)


class Connector(StrEnum):
    """Cada conector tem a própria autorização. Uma nunca serve à outra."""

    BLING_MCP = "bling_mcp"
    BLING_REST = "bling_rest"  # aplicativo próprio e webhooks: previsto para a entrega 8, sem uso ainda


class ConnectionState(StrEnum):
    IDLE = "idle"  # sem autorização
    RUNNING = "running"  # alguém está conectando
    SUCCEEDED = "succeeded"  # há uma autorização em uso
    FAILED = "failed"  # a última tentativa não deu certo


@dataclass(frozen=True)
class Authorization:
    """Um acesso concedido pelo Bling a uma empresa. Os segredos ficam fora do repr."""

    access_token: str = field(repr=False)
    refresh_token: str | None = field(repr=False)
    client: str = field(repr=False)  # o registro do cliente, em JSON
    token_endpoint: str
    resource: str
    scopes: frozenset[str]
    expires_at: datetime | None
    # A conta do Bling, se o próprio conector a informar. None é "não provada", e nunca "a mesma de antes".
    account_id: str | None = None
    # Muda a cada autorização nova e nunca se repete na empresa: uma resposta de outra geração não serve.
    generation: int = 0
    # Muda a cada renovação, dentro da mesma geração.
    version: int = 0

    @property
    def expired(self) -> bool:
        return self.expires_at is not None and datetime.now(UTC) + _MARGIN >= self.expires_at


class Superseded(Exception):
    """A conexão mudou enquanto esta operação acontecia. Quem chegou depois não a desfaz."""


Renewal = Callable[[Authorization], Awaitable[Authorization]]


class AuthorizationStore(Protocol):
    """Onde ficam as autorizações. A empresa vem sempre da sessão conferida no servidor."""

    async def load(self, company_id: uuid.UUID) -> Authorization | None: ...

    async def replace(self, company_id: uuid.UUID, fresh: Authorization, over: Authorization | None) -> Authorization:
        """Guarda uma autorização nova no lugar de `over`. `Superseded` se a atual já for outra."""
        ...

    async def renew(self, company_id: uuid.UUID, used: Authorization, renewal: Renewal) -> Authorization:
        """Uma renovação por vez: quem espera recebe o resultado da que já estava em andamento."""
        ...

    async def drop(self, company_id: uuid.UUID, used: Authorization) -> None:
        """O Bling recusou esta autorização. Sem efeito se a atual já for outra."""
        ...
