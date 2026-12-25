import logging
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from app.access.capabilities import refusal
from app.access.permissions import Permission
from app.assistant.ledger import Feature, spending
from app.assistant.phrases import br, describe_page, describe_total, year_was_informed
from app.assistant.streaming import AnswerFailed
from app.chat_model import (
    LIST_ORDERS,
    MODEL_TIMEOUT_SECONDS,
    TOTAL_SALES,
    ModelFailure,
    configured,
    most,
    propose_query,
)
from app.routers.guard import AccessRefused, Reason, company_use, only_whole_company
from app.routers.team import identity_of
from app.sales_service import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    IsoDate,
    SalesOrdersResponse,
    SalesTotalResponse,
    orders_of,
    total_of,
)

logger = logging.getLogger("uvicorn.error")

router = APIRouter()

ASK_PERIOD = (
    "Eu listo os pedidos de venda registrados entre duas datas ou calculo o total de vendas. "
    "Informe a data inicial e a final com o ano, por exemplo: "
    "“Quais pedidos foram registrados entre 1 e 7 de dezembro de 2026?”"
)


# A permissão de cada ferramenta do modelo. Poder perguntar não dá acesso a nenhum dado.
_NEEDS = {LIST_ORDERS: Permission.VIEW_ORDERS, TOTAL_SALES: Permission.VIEW_REVENUE}


class ChatRequest(BaseModel):
    mensagem: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
    unidade: UUID | None = Field(None, description="Recusada enquanto o Bling não separar os pedidos por unidade.")


class ChatResponse(BaseModel):
    tipo: Literal["pedidos", "total", "periodo_necessario", "parametros_invalidos", "indisponivel"]
    resposta: str = Field(description="Texto curto para exibir ao usuário.")
    consulta: SalesOrdersResponse | None = Field(
        default=None, description="Mesmo conteúdo de `GET /pedidos/vendas`; null se nada foi listado."
    )
    total: SalesTotalResponse | None = Field(
        default=None, description="Mesmo conteúdo de `GET /pedidos/vendas/total`; null se nada foi calculado."
    )


class _ProposedPeriod(BaseModel):
    """Argumentos do modelo, com as mesmas regras dos endpoints de pedidos."""

    model_config = ConfigDict(extra="forbid")

    data_inicial: IsoDate
    data_final: IsoDate


class _ProposedQuery(_ProposedPeriod):
    pagina: Annotated[int, Field(ge=1, strict=True)] = 1
    limite: Annotated[int, Field(ge=1, le=MAX_LIMIT, strict=True)] = DEFAULT_LIMIT


@router.post("/chat", response_model=ChatResponse)
async def chat(question: ChatRequest, request: Request):
    """Lista os pedidos de venda de um período ou calcula o total de vendas.

    Cada mensagem é independente. O provedor do modelo recebe só a mensagem e o esquema das
    ferramentas; os pedidos ficam na aplicação, que também escreve a resposta.

    Conta no mesmo orçamento das conversas, e só responde com o assistente ligado e o modelo aprovado.

    As ferramentas oferecidas são só as que o perfil permite, e a escolha do modelo é conferida de novo.
    """
    use = company_use(request)
    access = await use.access()
    refusals = {tool: refusal(access, permission) for tool, permission in _NEEDS.items()}
    allowed = [tool for tool, reason in refusals.items() if reason is None]
    if not allowed:  # sem gastar uma chamada paga para concluir que não há o que consultar
        return ChatResponse(tipo="indisponivel", resposta=f"Ainda não posso consultar dados. {refusals[LIST_ORDERS]}")
    only_whole_company(question.unidade)  # também antes da chamada paga
    try:
        found = configured()
        amount = most(found.model, question.mensagem, allowed)
        async with spending(
            use.database, identity_of(request), Feature.QUESTION, uuid4(), found.model, amount, MODEL_TIMEOUT_SECONDS
        ) as spent:
            proposed = await propose_query(question.mensagem, allowed, found.settings, spent)
    except AnswerFailed as failed:  # desligado, ou sem orçamento
        raise AccessRefused(409, Reason.CONFLICT, failed.shown) from None
    except ModelFailure as failure:
        logger.error("Interpretação da pergunta falhou: %s", failure.message)
        raise HTTPException(status_code=failure.status_code, detail=failure.shown) from None

    # null equivale a não informado, e então valem os padrões da consulta.
    proposed_arguments = proposed.arguments if proposed else {}
    arguments = {key: value for key, value in proposed_arguments.items() if value is not None}
    if "data_inicial" not in arguments or "data_final" not in arguments:
        return ChatResponse(tipo="periodo_necessario", resposta=ASK_PERIOD)
    try:
        query = (_ProposedPeriod if proposed.tool == TOTAL_SALES else _ProposedQuery)(**arguments)
    except ValidationError as exc:
        fields = {error["loc"][0] for error in exc.errors() if error["loc"]}
        if fields & {"data_inicial", "data_final"}:
            text = "O período tem uma data inválida. Confira o dia, o mês e o ano e envie a pergunta de novo."
        else:
            text = f"Posso trazer de 1 a {MAX_LIMIT} pedidos por página, a partir da página 1. Ajuste a pergunta."
        return ChatResponse(tipo="parametros_invalidos", resposta=text)
    if not all(year_was_informed(day, question.mensagem) for day in (query.data_inicial, query.data_final)):
        return ChatResponse(tipo="periodo_necessario", resposta=ASK_PERIOD)
    if query.data_inicial > query.data_final:
        return ChatResponse(
            tipo="parametros_invalidos",
            resposta=(
                f"A data inicial ({br(query.data_inicial)}) é posterior à final ({br(query.data_final)}). "
                "Corrija o período e envie a pergunta de novo."
            ),
        )

    if isinstance(query, _ProposedQuery):
        page = await orders_of(use, query.data_inicial, query.data_final, query.pagina, query.limite)
        return ChatResponse(tipo="pedidos", resposta=describe_page(page), consulta=page)
    total = await total_of(use, query.data_inicial, query.data_final)
    return ChatResponse(tipo="total", resposta=describe_total(total), total=total)
