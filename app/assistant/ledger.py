"""O dinheiro das chamadas de IA: reservar antes, acertar depois.

A reserva é pelo pior caso, e quem a concede é o banco, com as outras chamadas da empresa já somadas. O que sai daqui
é uma **estimativa** pela tabela de preços do catálogo. A cobrança de verdade só o painel do provedor mostra.
"""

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
SLACK_SECONDS = 30  # depois do prazo da chamada, antes de a reserva ser dada como sem fim conhecido

REFUSALS = {
    "rate": "Foram muitas perguntas em um minuto. Espere um pouco e pergunte de novo.",
    "question": "Esta pergunta passaria do limite de custo por pergunta. Encurte o texto ou comece outra conversa.",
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


def estimate(model: Model, usage: Usage | None) -> int | None:
    """None se o provedor não contou: vale a reserva, e nunca zero."""
    if usage is None or usage.input_tokens is None or usage.output_tokens is None:
        return None
    cached = min(usage.cached_tokens or 0, usage.input_tokens)  # sem essa conta, tudo pelo preço cheio
    price = model.price
    return (usage.input_tokens - cached) * price.input + cached * price.cached + usage.output_tokens * price.output


@dataclass
class Spending:
    """Uma chamada em andamento. Quem a faz diz como terminou; sem isso, ela fica como desconhecida."""

    model: Model
    usage: Usage | None = field(default=None)
    free: bool = False  # o provedor recusou antes de gerar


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
) -> AsyncIterator[Spending]:
    """Só entra se couber nos limites. Ao sair, por qualquer caminho, acerta o que se sabe.

    `still` confere a aprovação com a linha da empresa já travada pela reserva, e a desfaz se levantar uma exceção.
    """
    reservation = uuid4()
    async with company_transaction(database, who) as operation:
        refused = await operation.session.scalar(
            text(
                "SELECT reserve_ai_usage(:id, :feature, :origin, :provider, :model, :price,"
                " :simulated, :amount, :seconds)"
            ),
            {
                "id": reservation,
                "feature": feature,
                "origin": origin,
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
    current = Spending(model)
    try:
        yield current
    finally:
        await _settle(database, who, reservation, current)


async def _settle(database: Database, who: Identity, reservation: UUID, spent: Spending) -> None:
    cost = None if spent.free else estimate(spent.model, spent.usage)
    state = "released" if spent.free else "unknown" if cost is None else "settled"
    usage = spent.usage or Usage()
    try:
        async with company_transaction(database, who) as operation:
            await operation.session.execute(
                text("SELECT settle_ai_usage(:id, :state, :cost, :input, :output, :cached)"),
                {
                    "id": reservation,
                    "state": state,
                    "cost": cost,
                    "input": usage.input_tokens,
                    "output": usage.output_tokens,
                    "cached": usage.cached_tokens,
                },
            )
    except (AccessDenied, DatabaseFailure):
        # A reserva continua valendo inteira, e o worker a marca como sem fim conhecido.
        logger.error("Assistente: o consumo de uma chamada não pôde ser acertado.")
