"""Loop de eventos compatível com o psycopg, para a API e para os comandos.

No Windows, o asyncio usa por padrão o ProactorEventLoop, que o psycopg assíncrono não aceita.
A escolha fica em quem inicia o processo (`--loop app.runtime:new_event_loop` no Uvicorn), sem
mudar a política global, que valeria também para bibliotecas e testes que não usam o banco.
"""

import asyncio
import sys
from collections.abc import Coroutine
from typing import Any


def new_event_loop() -> asyncio.AbstractEventLoop:
    return asyncio.SelectorEventLoop() if sys.platform == "win32" else asyncio.new_event_loop()


def run[T](main: Coroutine[Any, Any, T]) -> T:
    with asyncio.Runner(loop_factory=new_event_loop) as runner:
        return runner.run(main)


def loop_supports_database() -> bool:
    proactor = getattr(asyncio, "ProactorEventLoop", None)  # só existe no Windows
    return proactor is None or not isinstance(asyncio.get_running_loop(), proactor)
