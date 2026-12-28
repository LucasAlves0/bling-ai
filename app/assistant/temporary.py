"""Uma conversa que não é guardada. O texto passa pelo servidor e some: nem o banco nem o log o recebem.

Quem guarda a conversa é a página, enquanto está aberta. A cada pergunta ela manda as últimas trocas, que valem como
o que a pessoa disse, e nunca como prova: toda consulta é conferida e feita de novo.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, select, update

from app.access.context import Identity, company_transaction
from app.assistant import settings
from app.assistant.conversations import (
    ANSWER_SECONDS,
    Answer,
    Begun,
    State,
    Turn,
    Whole,
    deliverable,
    wait_for_a_place,
)
from app.database.engine import Database
from app.database.models import ChatTemporaryRun


async def begin(
    database: Database, who: Identity, text: str, before: Sequence[Turn], seconds: float = ANSWER_SECONDS
) -> Begun:
    async with company_transaction(database, who) as operation:
        now = await wait_for_a_place(operation.session, who)
        run = ChatTemporaryRun(
            company_id=who.company_id, user_id=who.user_id, deadline_at=now + timedelta(seconds=seconds)
        )
        operation.session.add(run)
        await operation.session.flush()
        answer = Answer(run.id, 1, State.RUNNING)
        grant = (await settings.read_in(operation.session, who)).grant
        return Begun(run.id, run.id, text, answer, True, run.deadline_at, grant=grant, before=tuple(before))


async def stop(database: Database, who: Identity, run: uuid.UUID) -> None:
    async with company_transaction(database, who) as operation:
        await operation.session.execute(update(ChatTemporaryRun).where(ChatTemporaryRun.id == run).values(stopped=True))


@dataclass(frozen=True)
class Passing:
    """O lugar de uma resposta temporária, para a transmissão. A linha some quando ela termina, de qualquer jeito."""

    database: Database
    who: Identity
    begun: Begun

    async def state(self) -> State | None:
        async with company_transaction(self.database, self.who) as operation:
            stopped = await operation.session.scalar(
                select(ChatTemporaryRun.stopped).where(
                    ChatTemporaryRun.id == self.begun.answer.id,
                    ChatTemporaryRun.deadline_at > func.clock_timestamp(),
                )
            )
        if stopped:
            await self.close(State.STOPPED)
            return State.STOPPED
        return None if stopped is None else State.RUNNING

    async def finish(self, whole: Whole) -> Answer | None:
        async with company_transaction(self.database, self.who) as operation:
            if not await deliverable(operation, whole):
                return None
            # Prazo e parada na mesma instrução que entrega, como na conversa guardada. O prazo é lido de novo no fim:
            # a instrução pode ter esperado por quem segurava a linha.
            alive = ChatTemporaryRun.deadline_at > func.clock_timestamp()
            taken = self._gone().where(ChatTemporaryRun.stopped.is_(False), alive).returning(alive)
            if not await operation.session.scalar(taken):
                return None
        return replace(
            self.begun.answer,
            state=State.DONE,
            kind=whole.kind,
            body=whole.body,
            detail=whole.detail,
            ended_at=datetime.now(UTC),
        )

    async def close(self, state: State, failure: str | None = None) -> bool:
        async with company_transaction(self.database, self.who.settling()) as operation:
            return (await operation.session.execute(self._gone())).rowcount == 1

    def _gone(self):
        return delete(ChatTemporaryRun).where(ChatTemporaryRun.id == self.begun.answer.id)
