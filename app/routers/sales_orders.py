import logging
import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Path, Query
from pydantic import BaseModel, BeforeValidator, Field

from app.bling_mcp import describe_failure
from app.mcp_auth import AuthorizationInProgress, AuthorizationRequired
from app.sales_orders import SalesModuleNotFound, get_sales_order, list_sales_orders, list_sales_statuses
from app.tool_response import ResourceNotFound, ToolCallFailed, UnexpectedToolResponse

logger = logging.getLogger("uvicorn.error")

router = APIRouter()

DEFAULT_LIMIT = 100
MAX_LIMIT = 100


@contextmanager
def _bling_errors(operation: str) -> Iterator[None]:
    """Traduz falhas da consulta em respostas HTTP e logs com mensagens controladas."""
    try:
        yield
    except (AuthorizationRequired, AuthorizationInProgress) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except ResourceNotFound:
        raise HTTPException(status_code=404, detail="Registro não encontrado no Bling.") from None
    except ToolCallFailed:
        logger.error("%s: a ferramenta do Bling retornou erro.", operation)
        raise HTTPException(status_code=502, detail="O Bling não conseguiu executar a consulta.") from None
    except SalesModuleNotFound:
        logger.error("%s: módulo de pedidos de venda não identificado.", operation)
        raise HTTPException(
            status_code=502, detail="Não foi possível identificar o módulo de pedidos de venda no Bling."
        ) from None
    except UnexpectedToolResponse as exc:
        logger.error("%s: formato de resposta inesperado (%s).", operation, exc.shape)
        raise HTTPException(
            status_code=502, detail=f"O Bling respondeu em um formato inesperado ({exc.shape})."
        ) from None
    except Exception as exc:
        failure = describe_failure(exc)
        logger.error("%s falhou na etapa %s: %s", operation, failure.stage, failure.message)
        status_code = 504 if failure.stage == "timeout" else 502
        raise HTTPException(status_code=status_code, detail=failure.message) from None


def _parse_iso_date(value: Any) -> date:
    # O tipo date do Pydantic também aceita timestamps; aqui só vale YYYY-MM-DD.
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("use o formato YYYY-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValueError("data inexistente no calendário") from None


IsoDate = Annotated[date, BeforeValidator(_parse_iso_date)]


class SalesOrdersResponse(BaseModel):
    data_inicial: date
    data_final: date
    pagina: int
    limite: int
    quantidade: int = Field(description="Pedidos nesta página, não o total do período.")
    tem_mais: bool | None = Field(description="Indicador has_more do Bling; null se ele não informar.")
    proxima_pagina: int | None = Field(
        description="Valor de `pagina` para a próxima chamada, com os mesmos filtros; null se não houver."
    )
    pedidos: list[dict[str, Any]]


async def fetch_orders_page(data_inicial: date, data_final: date, pagina: int, limite: int) -> SalesOrdersResponse:
    """Consulta uma página com parâmetros já validados; usada também pelo chat."""
    with _bling_errors("Consulta de pedidos"):
        page = await list_sales_orders(data_inicial, data_final, pagina, limite)

    # Sem o indicador do Bling, uma página com pedidos ainda pode ter continuação.
    may_continue = page.has_more if page.has_more is not None else bool(page.orders)
    return SalesOrdersResponse(
        data_inicial=data_inicial,
        data_final=data_final,
        pagina=pagina,
        limite=limite,
        quantidade=len(page.orders),
        tem_mais=page.has_more,
        proxima_pagina=pagina + 1 if may_continue else None,
        pedidos=page.orders,
    )


@router.get("/pedidos/vendas", response_model=SalesOrdersResponse)
async def get_sales_orders(
    data_inicial: Annotated[IsoDate, Query(description="Início do intervalo, em YYYY-MM-DD.")],
    data_final: Annotated[IsoDate, Query(description="Fim do intervalo, em YYYY-MM-DD.")],
    pagina: Annotated[int, Query(ge=1)] = 1,
    limite: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
):
    """Lista uma página de pedidos de venda do Bling em um intervalo de datas.

    O intervalo usa os filtros `dataInicial` e `dataFinal` da ferramenta `listSalesOrders`.
    O contrato os separa dos filtros de alteração e de data prevista, mas não nomeia a data
    filtrada. A interpretação adotada é a data do pedido, devolvida no campo `data`, com os
    dois limites incluídos, como observado nas respostas reais.
    """
    if data_inicial > data_final:
        raise HTTPException(status_code=422, detail="data_inicial não pode ser posterior a data_final.")
    return await fetch_orders_page(data_inicial, data_final, pagina, limite)


class SalesStatus(BaseModel):
    id: int
    nome: str


class SalesStatusesResponse(BaseModel):
    id_modulo: int = Field(description="Módulo de pedidos de venda identificado no Bling.")
    situacoes: list[SalesStatus]


# Precisa vir antes de /pedidos/vendas/{id_pedido}, que também casaria com este caminho.
@router.get("/pedidos/vendas/situacoes", response_model=SalesStatusesResponse)
async def get_sales_statuses():
    """Lista IDs e nomes das situações de pedidos de venda da conta.

    O MCP não tem uma ferramenta que liste as situações de um módulo. Elas são reunidas
    das transições, então uma situação sem nenhuma transição configurada não aparece.
    """
    with _bling_errors("Consulta de situações"):
        catalog = await list_sales_statuses()
    return SalesStatusesResponse(id_modulo=catalog.module_id, situacoes=catalog.statuses)


@router.get("/pedidos/vendas/{id_pedido}")
async def get_sales_order_detail(
    id_pedido: Annotated[int, Path(ge=1, description="Campo `id` da listagem, não o `numero` do pedido.")],
) -> dict[str, Any]:
    """Detalha um pedido de venda pelo ID interno, sem dados de contato do cliente.

    Em cada item, `valor` é o preço unitário e `desconto` é um percentual. O nome da
    situação está em `GET /pedidos/vendas/situacoes`, pelo `id` de `situacao`.
    """
    with _bling_errors("Detalhe do pedido"):
        return await get_sales_order(id_pedido)
