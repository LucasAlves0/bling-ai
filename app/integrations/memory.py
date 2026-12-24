"""Autorizações só na memória deste processo: somem ao reiniciar, e outro processo não as vê.

Nos dois casos a resposta é "não conectado", nunca o acesso de outra empresa.
"""

import asyncio
import uuid
from collections import defaultdict
from dataclasses import replace

from app.integrations.contracts import Authorization, Renewal, Superseded


class MemoryAuthorizations:
    def __init__(self) -> None:
        self._current: dict[uuid.UUID, Authorization] = {}
        self._generations: defaultdict[uuid.UUID, int] = defaultdict(int)
        self._renewing: defaultdict[uuid.UUID, asyncio.Lock] = defaultdict(asyncio.Lock)

    async def load(self, company_id: uuid.UUID) -> Authorization | None:
        return self._current.get(company_id)

    async def replace(self, company_id: uuid.UUID, fresh: Authorization, over: Authorization | None) -> Authorization:
        current = self._current.get(company_id)
        if (current and current.generation) != (over and over.generation):
            raise Superseded()
        self._generations[company_id] += 1
        stored = replace(fresh, generation=self._generations[company_id], version=0)
        self._current[company_id] = stored
        return stored

    async def renew(self, company_id: uuid.UUID, used: Authorization, renewal: Renewal) -> Authorization:
        async with self._renewing[company_id]:
            current = self._current.get(company_id)
            if current is None or current.generation != used.generation:
                raise Superseded()
            if current.version != used.version:
                return current  # outra consulta renovou enquanto esta esperava
            renewed = replace(await renewal(current), generation=current.generation, version=current.version + 1)
            if self._current.get(company_id) is not current:  # desconectada ou trocada durante a espera
                raise Superseded()
            self._current[company_id] = renewed
            return renewed

    async def drop(self, company_id: uuid.UUID, used: Authorization) -> None:
        current = self._current.get(company_id)
        if current and (current.generation, current.version) == (used.generation, used.version):
            del self._current[company_id]
