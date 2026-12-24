"""De onde vêm as tentativas: uma defesa a mais contra quem tenta poucas senhas em muitas contas.

A espera por conta não percebe esse ataque, porque cada conta recebe poucas recusas. Aqui se contam as contas
diferentes recusadas a partir da mesma origem. Desligada por padrão: atrás de um proxy, todos chegam com o
endereço dele, e o limite bloquearia a empresa inteira. Ver docs/ACCOUNT_SECURITY.md.
"""

import hashlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from ipaddress import IPv6Address, ip_address, ip_network

from fastapi import Request
from sqlalchemy import text

from app.access.accounts import SignInRefused, TooManyAttempts
from app.access.factors import FactorRefused
from app.config import AccessSettings
from app.database.engine import Database


def origin_of(host: str | None) -> str | None:
    """A outra ponta da conexão, nunca um cabeçalho, que qualquer um escreve. None se ela não identifica ninguém.

    Neste computador, todos os usos chegam do mesmo endereço. No IPv6, uma casa recebe uma rede /64 inteira.
    """
    try:
        address = ip_address(host or "")
    except ValueError:
        return None
    if isinstance(address, IPv6Address):
        address = address.ipv4_mapped or address
    if address.is_loopback or address.is_unspecified:
        return None
    return str(ip_network(f"{address}/64", strict=False)) if address.version == 6 else str(address)


def _hash(value: str) -> bytes:
    return hashlib.sha256(value.encode()).digest()


@asynccontextmanager
async def watched(
    database: Database, settings: AccessSettings, request: Request, subject: str, *, always: bool = False
) -> AsyncIterator[None]:
    """Reserva antes e anota depois. `always`: conta mesmo sem recusa, como um pedido de recuperação.

    Uma queda ou um cancelamento no meio não vira recusa: a reserva vence sozinha em 30 segundos.
    """
    origin = origin_of(request.client.host if request.client else None)
    if origin is None or not settings.origin_limit:
        yield
        return
    values = {"origin": _hash(origin), "subject": _hash(subject)}
    async with database.transaction() as session:
        statement = text("SELECT reserve_origin(:origin, :subject, :limit)")
        wait = await session.scalar(statement, values | {"limit": settings.origin_limit})
    if wait:
        raise TooManyAttempts(wait)
    try:
        yield
    except (SignInRefused, FactorRefused, TooManyAttempts):
        await _settle(database, values, refused=True)
        raise
    await _settle(database, values, refused=always)


async def _settle(database: Database, values: dict[str, bytes], *, refused: bool) -> None:
    async with database.transaction() as session:
        await session.execute(text("SELECT settle_origin(:origin, :subject, :refused)"), values | {"refused": refused})
