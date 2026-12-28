"""O que a empresa tinha aprovado quando a pergunta começou, conferido de novo antes de cada passo.

Ver se o assistente está ligado agora não basta: desligado e religado durante a espera, ele parece nunca ter parado.
"""

from dataclasses import dataclass

from app.access.context import Identity, Operation, company_transaction
from app.assistant import settings
from app.assistant.proof import Proof, holds
from app.assistant.settings import Grant
from app.assistant.streaming import AnswerFailed, Failure
from app.database.engine import Database


@dataclass(frozen=True)
class Fence:
    """Uma pergunta, o modelo que a responde e a aprovação que ela tinha no começo."""

    database: Database
    who: Identity
    model: str
    grant: Grant

    async def __call__(self) -> None:
        """Antes de cada consulta. O que já saiu não volta; o que se garante é não sair outra."""
        async with company_transaction(self.database, self.who) as operation:
            await self.inside(operation)

    async def inside(self, operation: Operation) -> None:
        if not (await settings.read_in(operation.session, self.who)).honours(self.grant, self.model):
            raise AnswerFailed(Failure.OFF)

    async def deliver(self, proof: Proof) -> bool:
        """A última conferência, com a aprovação e o que foi lido na mesma transação."""
        async with company_transaction(self.database, self.who) as operation:
            await self.inside(operation)
            return await holds(operation, proof)


async def raise_fence(database: Database, who: Identity, model: str) -> Fence:
    policy = await settings.read(database, who)
    fence = Fence(database, who, model, policy.grant)
    if not policy.honours(fence.grant, model):
        raise AnswerFailed(Failure.OFF)
    return fence
