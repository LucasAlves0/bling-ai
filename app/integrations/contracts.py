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

from mcp.client.auth import AuthorizationCodeResult

from app.access.context import Identity, SessionMark
from app.integrations.catalog import Catalog
from app.integrations.codes import FailureCode
from app.integrations.codes import SecretsUnavailable as SecretsUnavailable
from app.integrations.resilience import Lane, Turn

# Antes de vencer de fato: um acesso que vence no meio da consulta seria recusado.
_MARGIN = timedelta(seconds=30)


class ConnectionState(StrEnum):
    """O que a página mostra em primeiro lugar. `AccessState` diz o que há guardado."""

    IDLE = "idle"  # sem autorização
    RUNNING = "running"  # alguém está conectando
    SUCCEEDED = "succeeded"  # há uma autorização em uso
    FAILED = "failed"  # a última tentativa não deu certo


class AccessState(StrEnum):
    """A situação do acesso guardado, com ou sem uma tentativa em andamento."""

    NONE = "none"  # nunca conectada
    VALID = "valid"
    EXPIRED = "expired"  # venceu, e a próxima consulta o renova
    RENEWING = "renewing"  # alguém o está renovando agora
    RECONNECT = "reconnect"  # o Bling não o aceita mais
    DISCONNECTED = "disconnected"  # desligado por quem administra a empresa
    UNAVAILABLE = "unavailable"  # existe, e este servidor não consegue abri-lo


class RemoteRevocation(StrEnum):
    """O que se sabe do outro lado depois de desconectar aqui."""

    PENDING = "pending"  # não confirmada: alguém precisa remover o acesso no Bling
    DONE = "done"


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
    revocation_endpoint: str | None = None
    # A conta do Bling, se o próprio conector a informar. None é "não provada", e nunca "a mesma de antes".
    account_id: str | None = None
    # Muda a cada autorização nova e nunca se repete na empresa: uma resposta de outra geração não serve.
    generation: int = 0
    # Muda a cada renovação, dentro da mesma geração.
    version: int = 0

    @property
    def expired(self) -> bool:
        return self.expires_at is not None and datetime.now(UTC) + _MARGIN >= self.expires_at


@dataclass(frozen=True)
class Link:
    """O que se pode dizer da conexão sem abrir nenhum segredo."""

    generation: int
    active: bool
    account_id: str | None
    expires_at: datetime | None
    connected_at: datetime
    changed_at: datetime  # quando começou ou, se já acabou, quando acabou
    remote_revocation: RemoteRevocation | None = None  # só depois de desconectar
    scopes: frozenset[str] = frozenset()  # os que vieram com o acesso
    renewing: bool = False


@dataclass(frozen=True)
class Call:
    """Como terminou uma consulta, com as repetições dela. Nada do que foi pedido ou respondido."""

    generation: int
    failure: FailureCode | None  # None: o Bling respondeu
    seconds: float
    attempts: int
    limited: bool = False
    catalog: Catalog | None = None  # se ela chegou a lê-lo


@dataclass(frozen=True)
class Health:
    """O que se sabe da comunicação na geração atual."""

    answered_at: datetime | None = None  # a última resposta válida, e não a última tentativa
    failure: FailureCode | None = None
    failed_at: datetime | None = None
    seconds: float | None = None
    attempts: int | None = None
    limited_at: datetime | None = None
    tools: tuple[str, ...] = ()
    broken: frozenset[str] = frozenset()
    checked_at: datetime | None = None
    changed_at: datetime | None = None  # quando o contrato mudou pela última vez


@dataclass(frozen=True)
class AttemptView:
    running: bool = False
    url: str | None = field(default=None, repr=False)  # só para a sessão que começou
    failure: str | None = None  # FailureCode, em app/bling_failures.py
    ended_at: datetime | None = None


@dataclass(frozen=True)
class Signal:
    """O que aconteceu com uma tentativa enquanto quem a conduz esperava."""

    alive: bool
    answer: AuthorizationCodeResult | Exception | None = field(default=None, repr=False)


@dataclass(frozen=True)
class Withdrawn:
    """Uma conexão já desligada aqui, com o que falta para desligá-la também no Bling."""

    connection_id: uuid.UUID
    generation: int
    authorization: Authorization | None  # None se os segredos não abriram
    # Uma renovação estava em andamento: o código novo dela, se existir, só quem a pediu conhece.
    renewing: bool = False


class Superseded(Exception):
    """A conexão mudou enquanto esta operação acontecia. Quem chegou depois não a desfaz."""


class AccountMismatch(Exception):
    """A autorização nova não é, comprovadamente, da mesma conta de antes."""


class StarterLost(Exception):
    """Quem começou a tentativa saiu ou perdeu o acesso."""


class RenewalUnsent(Exception):
    """O pedido de renovação não saiu daqui: o código continua valendo e pode ser usado depois."""


class RenewalUnresolved(Exception):
    """Outro processo está renovando há mais tempo do que uma renovação leva."""


Renewal = Callable[[Authorization], Awaitable[Authorization]]
# Desliga no Bling um acesso novo que não pôde ser guardado. Diz se o Bling confirmou.
Discard = Callable[[Authorization], Awaitable[bool]]


class ConnectionStore(Protocol):
    """Onde ficam as conexões de um conector. A `Identity` vem sempre da sessão conferida no servidor."""

    async def link(self, who: Identity) -> Link | None: ...

    async def load(self, who: Identity) -> Authorization | None:
        """A autorização em uso. `SecretsUnavailable` se ela existir e não puder ser aberta."""
        ...

    async def renew(
        self, who: Identity, used: Authorization, renewal: Renewal, discard: Discard | None = None
    ) -> Authorization:
        """Uma renovação por vez: quem espera recebe o resultado da que já estava em andamento.

        Só `RenewalUnsent` devolve a vez. Qualquer outra falha pode ter gasto o código, e a autorização deixa de
        existir. `RenewalLost` se alguém parou no meio de uma renovação. `discard` recebe o acesso novo se a conexão
        mudou enquanto ele chegava.
        """
        ...

    async def refuse(self, who: Identity, used: Authorization) -> None:
        """O Bling recusou esta autorização. Sem efeito se a atual já for outra."""
        ...

    async def withdraw(self, who: Identity) -> Withdrawn | None:
        """Desliga na hora e apaga os segredos. None se não havia o que desligar."""
        ...

    async def settle(self, withdrawn: Withdrawn) -> bool:
        """O Bling confirmou que também desligou. False se ainda falta o código de uma renovação em andamento."""
        ...

    # Uma tentativa por vez em cada empresa. Quem a conduz é um processo; os outros a veem e podem encerrá-la.

    async def begin(self, who: Identity, mark: SessionMark, attempt: uuid.UUID) -> bool: ...

    async def show(self, who: Identity, attempt: uuid.UUID, state: str, url: str) -> bool: ...

    async def answer(self, state: str, answer: AuthorizationCodeResult | Exception) -> uuid.UUID | None:
        """Guarda o retorno do Bling, uma única vez. Devolve a tentativa, ou None se ele não for de nenhuma."""
        ...

    async def follow(self, who: Identity, attempt: uuid.UUID) -> Signal:
        """Diz que a tentativa continua de pé e recolhe o retorno, se houver."""
        ...

    async def end(self, attempt: uuid.UUID, failure: str | None = None) -> None: ...

    async def close(self) -> None: ...

    async def turn(self, who: Identity, lane: Lane) -> Turn:
        """Reserva a vez de uma consulta, entre todos os processos. Sem reservar nada se a espera for longa."""
        ...

    async def pause(self, who: Identity) -> float:
        """Quanto falta da pausa pedida pelo Bling. A vez reservada antes dela não vale."""
        ...

    async def hold(self, who: Identity, generation: int, seconds: float) -> None:
        """O Bling pediu uma pausa a esta geração: ninguém da mesma conta consulta antes disso."""
        ...

    async def note(self, who: Identity, call: Call) -> None: ...

    async def health(self, who: Identity) -> Health: ...

    async def cancel(self, who: Identity) -> bool: ...

    async def attempt(self, who: Identity, session_id: uuid.UUID | None) -> AttemptView: ...

    async def save(self, who: Identity, attempt: uuid.UUID, fresh: Authorization) -> Authorization:
        """Conclui a tentativa. `Superseded`, `StarterLost` ou `AccountMismatch`, sem guardar nada."""
        ...
