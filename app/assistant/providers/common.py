"""O que os adaptadores têm em comum: um prazo só para a chamada inteira e a leitura de uma recusa.

Nenhum deles repete uma chamada. Repetir pode custar duas vezes, e quem decide é quem conhece o orçamento.
"""

import asyncio
import json
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing
from typing import Any

import httpx2

from app.assistant.contracts import Fault, ProviderEvent, ProviderFailed

_STATUSES = {
    401: Fault.CREDENTIALS,
    402: Fault.LIMITED,  # falta de saldo ou problema na cobrança
    403: Fault.CREDENTIALS,
    404: Fault.MODEL,
    408: Fault.TIMEOUT,
    429: Fault.LIMITED,
    503: Fault.OVERLOADED,
    504: Fault.TIMEOUT,
    529: Fault.OVERLOADED,
}
_REFUSED_BEFORE = {Fault.CREDENTIALS, Fault.LIMITED, Fault.MODEL, Fault.OVERLOADED, Fault.REJECTED}


def refused(status: int) -> ProviderFailed:
    """Uma recusa por HTTP. O corpo não é lido: ele pode repetir a pergunta da pessoa."""
    fault = _STATUSES.get(status, Fault.REJECTED if 400 <= status < 500 else Fault.UNREACHABLE)
    return ProviderFailed(fault, charged=False if fault in _REFUSED_BEFORE else None)


def unreachable(cause: BaseException | None) -> ProviderFailed:
    """Só uma conexão que nem abriu garante que nada foi gerado."""
    if isinstance(cause, httpx2.ConnectError | httpx2.ConnectTimeout):
        return ProviderFailed(Fault.UNREACHABLE, charged=False)
    if isinstance(cause, httpx2.TimeoutException):
        return ProviderFailed(Fault.TIMEOUT)
    return ProviderFailed(Fault.UNREACHABLE)


MAX_STREAM_CHARS = 1_000_000


async def events_of(response: httpx2.Response) -> AsyncIterator[dict[str, Any]]:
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


def arguments_of(text: str) -> dict[str, Any]:
    try:
        found = json.loads(text or "{}")
    except ValueError:
        raise ProviderFailed(Fault.FORMAT) from None
    if not isinstance(found, dict):
        raise ProviderFailed(Fault.FORMAT)
    return found


async def within(seconds: float, events: AsyncGenerator[ProviderEvent, None]) -> AsyncIterator[ProviderEvent]:
    """Os eventos, até o prazo. Ele conta desde a conexão: um provedor que responde aos poucos não o renova."""
    end = asyncio.get_running_loop().time() + seconds
    async with aclosing(events):
        while True:
            try:
                async with asyncio.timeout_at(end):
                    event = await anext(events)
            except StopAsyncIteration:
                return
            except TimeoutError:
                raise ProviderFailed(Fault.TIMEOUT) from None
            yield event
