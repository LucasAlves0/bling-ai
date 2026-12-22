import logging
import re
from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from app.chat_model import ModelFailure, propose_query
from app.routers.sales_orders import DEFAULT_LIMIT, MAX_LIMIT, IsoDate, SalesOrdersResponse, fetch_orders_page

logger = logging.getLogger("uvicorn.error")

router = APIRouter()

ASK_PERIOD = (
    "Por enquanto, eu só listo os pedidos de venda registrados entre duas datas. "
    "Informe a data inicial e a final com o ano, por exemplo: "
    "“Quais pedidos foram registrados entre 1 e 7 de dezembro de 2026?”"
)


class ChatRequest(BaseModel):
    mensagem: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class ChatResponse(BaseModel):
    tipo: Literal["pedidos", "periodo_necessario", "parametros_invalidos"]
    resposta: str = Field(description="Texto curto para exibir ao usuário.")
    consulta: SalesOrdersResponse | None = Field(
        default=None, description="Mesmo conteúdo de `GET /pedidos/vendas`; null se nada foi consultado."
    )


class _ProposedQuery(BaseModel):
    """Argumentos do modelo, com as mesmas regras do endpoint de pedidos."""

    model_config = ConfigDict(extra="forbid")

    data_inicial: IsoDate
    data_final: IsoDate
    pagina: Annotated[int, Field(ge=1, strict=True)] = 1
    limite: Annotated[int, Field(ge=1, le=MAX_LIMIT, strict=True)] = DEFAULT_LIMIT


def _year_was_informed(day: date, message: str) -> bool:
    """O modelo não sabe a data atual; um ano ausente da mensagem foi suposto por ele."""
    short_date = rf"\d[/.-]\d{{1,2}}[/.-]{day.year % 100:02d}(?!\d)"
    return re.search(rf"(?<!\d){day.year}(?!\d)", message) is not None or re.search(short_date, message) is not None


def _br(day: date) -> str:
    return day.strftime("%d/%m/%Y")


def _describe_page(page: SalesOrdersResponse) -> str:
    start, end = _br(page.data_inicial), _br(page.data_final)
    period = f"em {start}" if start == end else f"entre {start} e {end}"
    if page.quantidade:
        noun = "pedido registrado" if page.quantidade == 1 else "pedidos registrados"
        text = f"A página {page.pagina} traz {page.quantidade} {noun} {period}."
    elif page.pagina == 1:
        text = f"Não encontrei pedidos registrados {period}."
    else:
        text = f"A página {page.pagina} não tem pedidos registrados {period}."
    if page.proxima_pagina is None:
        return text
    lead = "Há mais pedidos." if page.tem_mais else "O Bling não informou se há mais pedidos."
    return (
        f"{text} {lead} Para continuar, repita a pergunta com o período e "
        f"peça a página {page.proxima_pagina}, com {page.limite} por página."
    )


@router.post("/chat", response_model=ChatResponse)
async def chat(request: ChatRequest):
    """Responde a uma pergunta sobre os pedidos de venda registrados em um período.

    Cada mensagem é independente. O provedor do modelo recebe só a mensagem e o esquema da
    ferramenta; os pedidos ficam na aplicação, que também escreve a resposta.
    """
    try:
        proposed = await propose_query(request.mensagem)
    except ModelFailure as failure:
        logger.error("Interpretação da pergunta falhou: %s", failure.message)
        raise HTTPException(status_code=failure.status_code, detail=failure.message) from None

    # null equivale a não informado, e então valem os padrões da consulta.
    arguments: dict[str, Any] = {key: value for key, value in (proposed or {}).items() if value is not None}
    if "data_inicial" not in arguments or "data_final" not in arguments:
        return ChatResponse(tipo="periodo_necessario", resposta=ASK_PERIOD)
    try:
        query = _ProposedQuery(**arguments)
    except ValidationError as exc:
        fields = {error["loc"][0] for error in exc.errors() if error["loc"]}
        if fields & {"data_inicial", "data_final"}:
            text = "O período tem uma data inválida. Confira o dia, o mês e o ano e envie a pergunta de novo."
        else:
            text = f"Posso trazer de 1 a {MAX_LIMIT} pedidos por página, a partir da página 1. Ajuste a pergunta."
        return ChatResponse(tipo="parametros_invalidos", resposta=text)
    if not all(_year_was_informed(day, request.mensagem) for day in (query.data_inicial, query.data_final)):
        return ChatResponse(tipo="periodo_necessario", resposta=ASK_PERIOD)
    if query.data_inicial > query.data_final:
        return ChatResponse(
            tipo="parametros_invalidos",
            resposta=(
                f"A data inicial ({_br(query.data_inicial)}) é posterior à final ({_br(query.data_final)}). "
                "Corrija o período e envie a pergunta de novo."
            ),
        )

    page = await fetch_orders_page(query.data_inicial, query.data_final, query.pagina, query.limite)
    return ChatResponse(tipo="pedidos", resposta=_describe_page(page), consulta=page)
