"""As conexões na memória, para os testes que não precisam do banco.

Imita as respostas de `DatabaseConnections`, sem as garantias dele: perfis, sessões, isolamento, cifra e concorrência
são testados no PostgreSQL, em tests/integration/test_bling_storage.py.
"""

import asyncio
import uuid
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import UTC, datetime

from app.access.context import Identity
from app.integrations.contracts import (
    AccountMismatch,
    AttemptView,
    Authorization,
    Link,
    RemoteRevocation,
    Renewal,
    Signal,
    Superseded,
    Withdrawn,
)
from app.mcp_auth import AuthorizationRequired


@dataclass
class _Company:
    link: Link | None = None
    authorization: Authorization | None = None
    attempt: uuid.UUID | None = None  # a que está de pé
    session_id: uuid.UUID | None = None
    base: int = 0
    state: str | None = None
    view: AttemptView = AttemptView()  # noqa: RUF009 (imutável)
    answer: object = None


class MemoryConnections:
    def __init__(self) -> None:
        self.companies: defaultdict[uuid.UUID, _Company] = defaultdict(_Company)
        self._renewing: defaultdict[uuid.UUID, asyncio.Lock] = defaultdict(asyncio.Lock)

    async def close(self) -> None: ...

    async def link(self, who: Identity) -> Link | None:
        return self.companies[who.company_id].link

    async def load(self, who: Identity) -> Authorization | None:
        return self.companies[who.company_id].authorization

    async def renew(self, who: Identity, used: Authorization, renewal: Renewal) -> Authorization:
        mine = self.companies[who.company_id]
        async with self._renewing[who.company_id]:
            current = mine.authorization
            if current is None or current.generation != used.generation:
                raise Superseded()
            if current.version != used.version:
                return current  # outra consulta renovou enquanto esta esperava
            try:
                fresh = await renewal(current)
            except AuthorizationRequired:
                await self.refuse(who, current)
                raise
            if mine.authorization is not current:  # desconectada ou trocada durante a espera
                raise Superseded()
            mine.authorization = replace(fresh, generation=current.generation, version=current.version + 1)
            return mine.authorization

    async def refuse(self, who: Identity, used: Authorization) -> None:
        mine = self.companies[who.company_id]
        current = mine.authorization
        if current and (current.generation, current.version) == (used.generation, used.version):
            mine.authorization = None
            mine.link = replace(mine.link, active=False, changed_at=datetime.now(UTC))

    async def withdraw(self, who: Identity) -> Withdrawn | None:
        mine = self.companies[who.company_id]
        await self.cancel(who)
        if mine.link is None or mine.link.remote_revocation is not None:
            return None
        gone = Withdrawn(uuid.uuid4(), mine.link.generation + 1, mine.authorization)
        mine.authorization = None
        mine.link = replace(
            mine.link,
            generation=gone.generation,
            active=False,
            account_id=None,
            changed_at=datetime.now(UTC),
            remote_revocation=RemoteRevocation.PENDING,
        )
        return gone

    async def settle(self, withdrawn: Withdrawn) -> None:
        for mine in self.companies.values():
            if mine.link and mine.link.generation == withdrawn.generation and mine.link.remote_revocation:
                mine.link = replace(mine.link, remote_revocation=RemoteRevocation.DONE)

    async def begin(self, who: Identity, session_id: uuid.UUID, attempt: uuid.UUID) -> bool:
        mine = self.companies[who.company_id]
        if mine.attempt is not None:
            return False
        mine.attempt, mine.session_id, mine.state, mine.answer = attempt, session_id, None, None
        mine.base = mine.link.generation if mine.link else 0
        mine.view = AttemptView(running=True)
        return True

    def _find(self, attempt: uuid.UUID) -> _Company | None:
        return next((mine for mine in self.companies.values() if mine.attempt == attempt), None)

    async def show(self, who: Identity, attempt: uuid.UUID, state: str, url: str) -> bool:
        mine = self._find(attempt)
        if mine is None or mine.state is not None:
            return False
        mine.state, mine.view = state, replace(mine.view, url=url)
        return True

    async def answer(self, state: str, answer: object) -> uuid.UUID | None:
        for mine in self.companies.values():
            if mine.attempt is not None and mine.view.url is not None and mine.state == state:
                mine.answer, mine.view = answer, replace(mine.view, url=None)
                return mine.attempt
        return None

    async def follow(self, who: Identity, attempt: uuid.UUID) -> Signal:
        mine = self._find(attempt)
        if mine is None:
            return Signal(False)
        answer, mine.answer = mine.answer, None
        return Signal(True, answer)

    async def end(self, attempt: uuid.UUID, failure: str | None = None) -> None:
        if mine := self._find(attempt):
            mine.attempt, mine.view = None, AttemptView(failure=failure, ended_at=datetime.now(UTC))

    async def cancel(self, who: Identity) -> bool:
        mine = self.companies[who.company_id]
        ended = mine.attempt is not None
        if ended:
            await self.end(mine.attempt)
        return ended

    async def attempt(self, who: Identity, session_id: uuid.UUID | None) -> AttemptView:
        mine = self.companies[who.company_id]
        own = mine.session_id == session_id
        return mine.view if own else replace(mine.view, url=None)

    async def save(self, who: Identity, attempt: uuid.UUID, fresh: Authorization) -> Authorization:
        mine = self.companies[who.company_id]
        before = mine.link
        if mine.attempt != attempt or (before.generation if before else 0) != mine.base:
            raise Superseded()
        if before is not None and before.account_id not in (None, fresh.account_id):
            raise AccountMismatch()
        now = datetime.now(UTC)
        mine.authorization = replace(fresh, generation=mine.base + 1, version=0)
        mine.link = Link(mine.base + 1, True, fresh.account_id, fresh.expires_at, now, now)
        await self.end(attempt)
        return mine.authorization
