"""Barreira dos testes: rede externa e navegador falham na hora, em vez de serem usados sem querer.

O servidor Bling e o modelo são simulados no transporte HTTP, então nenhum teste precisa sair
de 127.0.0.1. Se um deles tentar, a causa aparece no erro em vez de virar uma chamada real.
"""

import asyncio
import socket
import webbrowser

_LOCAL = frozenset({"127.0.0.1", "::1", "localhost"})


class ExternalAccessBlocked(AssertionError):
    """Um teste tentou sair do ambiente simulado."""


def _check(host: object) -> None:
    name = host.decode() if isinstance(host, bytes) else host
    if name is not None and name not in _LOCAL:
        raise ExternalAccessBlocked(f"Acesso externo bloqueado nos testes: {name}")


def block_external_access() -> None:
    if getattr(socket.getaddrinfo, "blocks_external_access", False):
        return
    real_getaddrinfo, real_connect = socket.getaddrinfo, socket.socket.connect

    def getaddrinfo(host, *args, **kwargs):
        _check(host)
        return real_getaddrinfo(host, *args, **kwargs)

    def connect(self, address):
        if isinstance(address, tuple):
            _check(address[0])
        return real_connect(self, address)

    # O asyncio não passa pelas funções acima quando o endereço já é um IP.
    real_create_connection = asyncio.BaseEventLoop.create_connection

    async def create_connection(self, protocol_factory, host=None, *args, **kwargs):
        _check(host)
        return await real_create_connection(self, protocol_factory, host, *args, **kwargs)

    def open_browser(*args, **kwargs):
        raise ExternalAccessBlocked("Um teste tentou abrir o navegador.")

    getaddrinfo.blocks_external_access = True
    socket.getaddrinfo = getaddrinfo
    socket.socket.connect = connect
    asyncio.BaseEventLoop.create_connection = create_connection
    webbrowser.open = open_browser
