"""Quando repetir uma leitura que falhou, e em que ritmo falar com o Bling.

Só vale para consultas, que não mudam nada. A troca do código e a renovação do acesso nunca se repetem: um pedido
cuja resposta se perdeu pode já ter gasto o código.
"""

import asyncio
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from enum import StrEnum

import httpx2
from mcp.shared.exceptions import MCPError
from mcp_types import REQUEST_TIMEOUT

# O experimento da entrega 2 observou 3 consultas por segundo na conta. É a referência mais prudente que existe, e
# não uma promessa do Bling: nunca foi medida pelo MCP.
PER_SECOND = 3
# Quantas dessas ficam só para os avisos do caixa. Nenhuma ainda: não há avisos. A entrega 8 decide com medições.
RESERVED_FOR_URGENT = 0
# Quanto uma pessoa espera a vez antes de ouvir que o Bling está ocupado.
PATIENCE_SECONDS = 10.0

ATTEMPTS = 3
RETRIES_PER_OPERATION = 6  # um total de muitas páginas não insiste em cada uma
FIRST_WAIT_SECONDS = 0.5
LONGEST_WAIT_SECONDS = 8.0


class Lane(StrEnum):
    COMMON = "common"  # quem está usando a página
    URGENT = "urgent"  # avisos do caixa, a partir da entrega 8


def interval(lane: Lane, reserved: int = RESERVED_FOR_URGENT) -> tuple[Lane, float]:
    """A via e o espaço entre duas consultas dela. As vias somadas nunca passam do limite da conta."""
    if lane is Lane.URGENT and reserved:
        return lane, 1 / reserved
    return Lane.COMMON, 1 / (PER_SECOND - reserved)


@dataclass(frozen=True)
class Turn:
    granted: bool
    seconds: float  # quanto falta para a vez


class BlingLimited(Exception):
    """O Bling pediu uma pausa, ou há consultas demais na fila."""

    def __init__(self, seconds: float | None = None) -> None:
        self.seconds = seconds
        super().__init__("O limite de consultas do Bling foi atingido.")


class BlingUnavailable(Exception):
    """O Bling respondeu com um erro dele."""

    def __init__(self, status: int) -> None:
        self.status = status
        super().__init__("O Bling respondeu com um erro.")


class BlingForbidden(Exception):
    """O acesso é válido, mas não permite esta consulta."""


@dataclass(frozen=True)
class Refused:
    """O que o SDK não conta: o status HTTP e a pausa pedida."""

    status: int
    retry_after: float | None

    @classmethod
    def read(cls, response: httpx2.Response) -> "Refused":
        return cls(response.status_code, _seconds(response.headers.get("retry-after")))

    def error(self) -> Exception | None:
        if self.status == 429:
            return BlingLimited(self.retry_after)
        if self.status == 403:
            return BlingForbidden()
        if self.status >= 500:
            return BlingUnavailable(self.status)
        return None


def _seconds(value: str | None) -> float | None:
    """Retry-After vem em segundos ou como uma data."""
    if value is None:
        return None
    if value.strip().isdecimal():
        return float(value)
    try:
        moment = parsedate_to_datetime(value)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return max(0.0, (moment - datetime.now(UTC)).total_seconds())


def leaves(exc: BaseException) -> list[BaseException]:
    """As falhas de verdade: o SDK as entrega dentro de grupos."""
    if isinstance(exc, BaseExceptionGroup):
        return [leaf for inner in exc.exceptions for leaf in leaves(inner)]
    return [exc]


def is_transient(exc: BaseException) -> bool:
    """Se repetir pode dar certo. Na dúvida, não: um erro de contrato ou de permissão só se repetiria."""
    return any(
        isinstance(leaf, BlingLimited | BlingUnavailable | httpx2.TransportError | TimeoutError)
        or (isinstance(leaf, MCPError) and leaf.code == REQUEST_TIMEOUT)
        for leaf in leaves(exc)
    )


@dataclass
class Pace:
    """O relógio, a espera e o acaso, trocáveis nos testes."""

    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    clock: Callable[[], float] = time.monotonic
    chance: Callable[[], float] = random.random


@dataclass
class Patience:
    """O quanto uma operação ainda pode insistir. Uma por operação, mesmo que ela leia muitas páginas."""

    pace: Pace
    retries: int = field(default=RETRIES_PER_OPERATION)

    def wait(self, exc: BaseException, attempt: int, remaining: float) -> float | None:
        """Quanto esperar antes de repetir, ou None para desistir."""
        if attempt >= ATTEMPTS or self.retries <= 0 or not is_transient(exc):
            return None
        # Entre metade e o valor cheio: consultas que falharam juntas não voltam juntas.
        seconds = min(LONGEST_WAIT_SECONDS, FIRST_WAIT_SECONDS * 2 ** (attempt - 1)) * (0.5 + self.pace.chance() / 2)
        if isinstance(exc, BlingLimited) and exc.seconds is not None:
            if exc.seconds > LONGEST_WAIT_SECONDS:
                return None  # a pessoa ouve quanto falta, em vez de esperar olhando para a tela
            seconds = max(seconds, exc.seconds)
        if seconds >= remaining:
            return None
        self.retries -= 1
        return seconds
