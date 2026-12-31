"""O dinheiro das chamadas de IA: reservar antes, acertar depois.

A reserva é pelo pior caso, e quem a concede é o banco, com as outras chamadas da empresa já somadas. O que sai daqui
é uma **estimativa** pela tabela de preços do catálogo. A cobrança de verdade só o painel do provedor mostra.
"""

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from enum import StrEnum
from uuid import UUID, uuid4

from sqlalchemy import text

from app.access.context import Identity, Operation, company_transaction
from app.access.permissions import AccessDenied
from app.assistant.catalog import Model
from app.assistant.contracts import Usage
from app.assistant.streaming import AnswerFailed, Failure
from app.database.engine import Database
from app.database.errors import DatabaseFailure

logger = logging.getLogger("uvicorn.error")

# O que o provedor acrescenta por conta própria: a moldura das mensagens e as instruções das ferramentas.
OVERHEAD_TOKENS = 2000
MAX_COUNT = 2**31 - 1  # o maior número que a coluna guarda
SLACK_SECONDS = 30  # depois do prazo da chamada, antes de a reserva ser dada como sem fim conhecido

REFUSALS = {
    "rate": "Foram muitas perguntas em um minuto. Espere um pouco e pergunte de novo.",
    "question": "Esta pergunta, com as tentativas já feitas, passaria do limite de custo por pergunta. "
    "Encurte o texto ou comece outra conversa.",
    "person_day": "Você chegou ao seu limite de uso das últimas 24 horas. Ele é liberado aos poucos.",
    "company_day": "A empresa chegou ao limite de uso das últimas 24 horas. Avise o proprietário.",
    "company_month": "A empresa chegou ao limite de uso dos últimos 30 dias. Avise o proprietário.",
}


class Feature(StrEnum):
    CONVERSATION = "conversation"
    TEMPORARY = "temporary"
    QUESTION = "question"  # POST /chat, sem conversa


def ceiling(model: Model, size: int, max_output_tokens: int) -> int:
    """O máximo que uma chamada com `size` bytes de texto pode custar."""
    tokens = size + OVERHEAD_TOKENS
    if tokens > model.max_input_tokens:  # daqui em diante o provedor cobra outro preço
        raise AnswerFailed(Failure.BUDGET, REFUSALS["question"])
    return tokens * model.price.input + max_output_tokens * model.price.output


def counted(usage: Usage | None) -> bool:
    """Se o provedor disse quanto entrou e quanto saiu. Se faz sentido é outra pergunta, a de `consistent`."""
    return usage is not None and usage.input_tokens is not None and usage.output_tokens is not None


def consistent(usage: Usage, wrote: bool) -> bool:
    """Uma contagem negativa, um cache maior que a entrada ou um zero depois de um texto não valem como conta."""
    numbers = usage.input_tokens, usage.output_tokens, usage.cached_tokens or 0
    if not all(0 <= number <= MAX_COUNT for number in numbers) or numbers[2] > numbers[0]:
        return False
    return not wrote or min(numbers[:2]) > 0


def estimate(model: Model, usage: Usage | None, wrote: bool = False) -> int | None:
    """None se o provedor não contou, ou se a conta não fecha: vale a reserva, e nunca zero."""
    if not counted(usage) or not consistent(usage, wrote):
        return None
    cached = usage.cached_tokens or 0  # sem essa conta, tudo pelo preço cheio
    price = model.price
    return (usage.input_tokens - cached) * price.input + cached * price.cached + usage.output_tokens * price.output


@dataclass
class Spending:
    """Uma chamada em andamento. Quem a faz diz como terminou; sem isso, ela fica como desconhecida."""

    model: Model
    usage: Usage | None = field(default=None)
    free: bool = False  # o provedor recusou antes de gerar
    wrote: bool = False  # chegou um texto ou uma proposta: um uso zerado não é possível
    reserved: int = 0


@asynccontextmanager
async def spending(
    database: Database,
    who: Identity,
    feature: Feature,
    origin: UUID,
    model: Model,
    amount: int,
    seconds: float,
    still: Callable[[Operation], Awaitable[None]] | None = None,
    attempt: UUID | None = None,
) -> AsyncIterator[Spending]:
    """Só entra se couber nos limites. Ao sair, por qualquer caminho, acerta o que se sabe.

    `origin` é a pergunta. Tentar de novo ou trocar de modelo soma no mesmo limite; `attempt` só diz qual tentativa foi.
    `still` confere a aprovação com a linha da empresa já travada pela reserva, e a desfaz se levantar uma exceção.
    """
    reservation = uuid4()
    async with company_transaction(database, who) as operation:
        refused = await operation.session.scalar(
            text(
                "SELECT reserve_ai_usage(:id, :feature, :origin, :attempt, :provider, :model, :price,"
                " :simulated, :amount, :seconds)"
            ),
            {
                "id": reservation,
                "feature": feature,
                "origin": origin,
                "attempt": attempt or origin,
                "provider": model.provider,
                "model": model.key,
                "price": model.price.version,
                "simulated": model.simulated,
                "amount": amount,
                "seconds": int(seconds) + SLACK_SECONDS,
            },
        )
        if still is not None and not refused:
            await still(operation)
    if refused == "off":
        raise AnswerFailed(Failure.OFF)
    if refused:
        raise AnswerFailed(Failure.BUDGET, REFUSALS[refused])
    current = Spending(model, reserved=amount)
    try:
        yield current
    finally:
        # Quem cancela a resposta não cancela o acerto: o que o provedor cobrou já é sabido, e só falta gravar.
        settling = asyncio.ensure_future(_settle(database, who, reservation, current))
        try:
            await asyncio.shield(settling)
        except asyncio.CancelledError:
            await settling
            raise


async def _settle(database: Database, who: Identity, reservation: UUID, spent: Spending) -> None:
    cost = None if spent.free else estimate(spent.model, spent.usage, spent.wrote)
    state = "released" if spent.free else "unknown" if cost is None else "settled"
    doubtful = state == "unknown" and counted(spent.usage)
    usage = Usage() if doubtful or spent.usage is None else spent.usage
    if doubtful:
        logger.warning("Assistente: a contagem de uso do modelo %s não fecha. Vale a reserva.", spent.model.key)
    elif cost is not None and cost > spent.reserved:
        logger.warning("Assistente: uma chamada ao modelo %s passou da reserva.", spent.model.key)
    try:
        async with company_transaction(database, who.settling()) as operation:  # o gasto é real, mesmo sem a sessão
            await operation.session.execute(
                text("SELECT settle_ai_usage(:id, :state, :cost, :input, :output, :cached, :doubtful)"),
                {
                    "id": reservation,
                    "state": state,
                    "cost": cost,
                    "input": usage.input_tokens,
                    "output": usage.output_tokens,
                    "cached": usage.cached_tokens,
                    "doubtful": doubtful,
                },
            )
    except (AccessDenied, DatabaseFailure):
        # A reserva continua valendo inteira, e o worker a marca como sem fim conhecido.
        logger.error("Assistente: o consumo de uma chamada não pôde ser acertado.")
