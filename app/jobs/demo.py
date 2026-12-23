"""Tarefas fictícias que imitam o que virá: um evento curto e um arquivo demorado.

Servem para validar a fila e para aprender como ela se comporta. Não existem em produção, não
leem arquivos nem acessam a rede. As entregas 8 e 13 criam as tarefas reais no mesmo formato.
"""

import asyncio
import hashlib
from typing import Any

from procrastinate import App

from app.jobs.queue import PermanentFailure, Result, idempotent_task

EVENT = "demo.evento"
FILE = "demo.arquivo"


class TemporaryFailure(Exception):
    """Imita um serviço fora do ar por alguns instantes."""


def register_demo_tasks(queue: App, *, file_timeout: float = 60, **options: Any) -> None:
    @idempotent_task(queue, EVENT, timeout=10, **options)
    async def event(*, attempt: int, falhas: int = 0, invalido: bool = False) -> Result:
        if invalido:
            raise PermanentFailure()
        if attempt <= falhas:
            raise TemporaryFailure()
        return {"tentativa": attempt}

    @idempotent_task(queue, FILE, timeout=file_timeout, **options)
    async def file(*, attempt: int, paginas: int = 3, segundos_por_pagina: float = 0.1) -> Result:
        digest = hashlib.sha256()
        for page in range(1, paginas + 1):
            digest.update(f"pagina ficticia {page}".encode())
            await asyncio.sleep(segundos_por_pagina)  # é aqui que uma parada consegue interromper
        return {"paginas": paginas, "resumo": digest.hexdigest()[:16], "tentativa": attempt}
