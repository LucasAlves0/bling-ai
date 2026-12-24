import logging
import math
import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Path, Query, Request
from pydantic import BaseModel, BeforeValidator, Field

from app.access.permissions import AccessDenied, Permission
from app.bling_failures import describe_failure
from app.bling_mcp import BlingReader
from app.database.errors import DatabaseError
from app.mcp_auth import AuthorizationInProgress, AuthorizationRequired
from app.routers.guard import company_use
from app.sales_orders import (
    SalesModuleNotFound,
    SalesStatusCatalog,
    get_sales_order,
    list_sales_orders,
    list_sales_statuses,
)
from app.sales_totals import (
    INCLUDED_STATUS,
    IncludedStatusNotFound,
    InvalidOrder,
    TotalAccumulator,
    included_status_ids,
)
from app.tool_response import ResourceNotFound, ToolCallFailed, UnexpectedToolResponse

logger = logging.getLogger("uvicorn.error")

router = APIRouter()

DEFAULT_LIMIT = 100
MAX_LIMIT = 100
# Trava contra uma paginação que não termina: 20 mil pedidos em um período.
MAX_TOTAL_PAGES = 200


@contextmanager
def bling_errors(operation: str) -> Iterator[None]:
    """Traduz falhas da consulta em respostas HTTP e logs com mensagens controladas."""
    try:
        yield
    except (AccessDenied, DatabaseError):  # não são falhas do Bling, e cada uma já tem a própria resposta
        raise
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
    except IncludedStatusNotFound:
        logger.error("%s: situação do total ausente no catálogo.", operation)
        raise HTTPException(
            status_code=502,
            detail=f"A situação “{INCLUDED_STATUS}” não foi encontrada na conta, e o total depende dela.",
        ) from None
    except UnexpectedToolResponse as exc:
        logger.error("%s: formato de resposta inesperado (%s).", operation, exc.shape)
        raise HTTPException(
            status_code=502,
            detail="O Bling respondeu de um jeito que a aplicação não reconhece. Avise quem cuida do sistema.",
        ) from None
    except Exception as exc:
        failure = describe_failure(exc)
        logger.error("%s falhou na etapa %s: %s", operation, failure.stage, failure.message)
        status_code = {"timeout": 504, "storage": 503, "limited": 503}.get(failure.stage, 502)
        pause = getattr(exc, "seconds", None)
        headers = {"Retry-After": str(math.ceil(pause))} if pause else None
        raise HTTPException(status_code=status_code, detail=failure.shown, headers=headers) from None


def _parse_iso_date(value: Any) -> date:
    # O tipo date do Pydantic também aceita timestamps; aqui só vale YYYY-MM-DD.
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("use o formato YYYY-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValueError("data inexistente no calendário") from None


IsoDate = Annotated[date, BeforeValidator(_parse_iso_date)]


UnitScope = Annotated[UUID | None, Query(description="Uma unidade. Recusada enquanto o Bling não separar os pedidos.")]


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


async def fetch_orders_page(
    bling: BlingReader, data_inicial: date, data_final: date, pagina: int, limite: int
) -> SalesOrdersResponse:
    """Consulta uma página com parâmetros já validados; usada também pelo chat."""
    with bling_errors("Consulta de pedidos"):
        page = await list_sales_orders(bling, data_inicial, data_final, pagina, limite)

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
    unidade: UnitScope = None,
    *,
    request: Request,
):
    """Lista uma página de pedidos de venda do Bling em um intervalo de datas.

    O intervalo usa os filtros `dataInicial` e `dataFinal` da ferramenta `listSalesOrders`.
    O contrato os separa dos filtros de alteração e de data prevista, mas não nomeia a data
    filtrada. A interpretação adotada é a data do pedido, devolvida no campo `data`, com os
    dois limites incluídos, como observado nas respostas reais.
    """
    if data_inicial > data_final:
        raise HTTPException(status_code=422, detail="data_inicial não pode ser posterior a data_final.")
    return await company_use(request).run(
        Permission.VIEW_ORDERS,
        lambda bling: fetch_orders_page(bling, data_inicial, data_final, pagina, limite),
        unit=unidade,
    )


class SalesStatus(BaseModel):
    id: int
    nome: str


class SalesStatusesResponse(BaseModel):
    id_modulo: int = Field(description="Módulo de pedidos de venda identificado no Bling.")
    situacoes: list[SalesStatus]


async def _fetch_statuses(bling: BlingReader) -> SalesStatusCatalog:
    with bling_errors("Consulta de situações"):
        return await list_sales_statuses(bling)


# As rotas fixas precisam vir antes de /pedidos/vendas/{id_pedido}, que também casaria com elas.
@router.get("/pedidos/vendas/situacoes", response_model=SalesStatusesResponse)
async def get_sales_statuses(request: Request):
    """Lista IDs e nomes das situações de pedidos de venda da conta.

    O MCP não tem uma ferramenta que liste as situações de um módulo. Elas são reunidas
    das transições, então uma situação sem nenhuma transição configurada não aparece.
    """
    catalog = await company_use(request).run(Permission.VIEW_ORDERS, _fetch_statuses)
    return SalesStatusesResponse(id_modulo=catalog.module_id, situacoes=catalog.statuses)


class TotalCriteria(BaseModel):
    situacoes: list[str] = [INCLUDED_STATUS]
    data: str = "Data do pedido"
    valor: str = "Campo total do pedido no Bling"
    lojas: str = "Todas as lojas somadas"


class SalesTotalResponse(BaseModel):
    data_inicial: date
    data_final: date
    completo: bool = Field(description="false se alguma página não pôde ser somada; os números são parciais.")
    motivo_incompleto: str | None = None
    precisa_reconectar: bool = False
    quantidade: int = Field(description="Pedidos que atendem aos critérios.")
    valor: Decimal = Field(description="Soma em reais, enviada como texto para não perder precisão.")
    pedidos_consultados: int = Field(description="Pedidos lidos no período, em qualquer situação.")
    criterios: TotalCriteria = TotalCriteria()


async def compute_total(bling: BlingReader, data_inicial: date, data_final: date) -> SalesTotalResponse:
    """Percorre todas as páginas de um período já validado; usada também pelo chat.

    Uma falha antes de somar a primeira página é um erro comum da consulta. Depois dela, o
    resultado parcial é devolvido com `completo` falso.
    """
    with bling_errors("Total do período"):
        status_ids = included_status_ids((await list_sales_statuses(bling)).statuses)
    accumulator = TotalAccumulator(data_inicial, data_final, status_ids)

    def result(reason: str | None = None, reconnect: bool = False) -> SalesTotalResponse:
        if reason is not None:
            logger.warning("Total do período incompleto: %s", reason)
        return SalesTotalResponse(
            data_inicial=data_inicial,
            data_final=data_final,
            completo=reason is None,
            motivo_incompleto=reason,
            precisa_reconectar=reconnect,
            quantidade=accumulator.count,
            valor=accumulator.amount,
            pedidos_consultados=accumulator.orders_read,
        )

    for number in range(1, MAX_TOTAL_PAGES + 1):
        try:
            page = await fetch_orders_page(bling, data_inicial, data_final, number, MAX_LIMIT)
        except HTTPException as exc:
            if number == 1:
                raise
            if exc.status_code == 409:
                return result(f"A autorização do Bling foi perdida na página {number}.", reconnect=True)
            return result(f"A página {number} falhou. {exc.detail}")
        try:
            new_orders = accumulator.add_page(page.pedidos)
        except InvalidOrder:
            return result(f"A página {number} tem um pedido sem os dados necessários para o cálculo.")
        if page.proxima_pagina is None:
            return result()
        if new_orders == 0:
            return result(f"O Bling indicou continuação, mas a página {number} não trouxe pedidos novos.")
    return result(f"O período passa do limite de {MAX_TOTAL_PAGES} páginas. Escolha um intervalo menor.")


@router.get("/pedidos/vendas/total", response_model=SalesTotalResponse)
async def get_sales_total(
    data_inicial: Annotated[IsoDate, Query(description="Início do intervalo, em YYYY-MM-DD.")],
    data_final: Annotated[IsoDate, Query(description="Fim do intervalo, em YYYY-MM-DD.")],
    unidade: UnitScope = None,
    *,
    request: Request,
):
    """Quantidade e valor dos pedidos atendidos do período, com todas as lojas somadas.

    Mede pedidos de venda, não valor faturado ou recebido. Se `completo` for false, os
    números cobrem só as páginas somadas antes da falha.
    """
    if data_inicial > data_final:
        raise HTTPException(status_code=422, detail="data_inicial não pode ser posterior a data_final.")
    return await company_use(request).run(
        Permission.VIEW_REVENUE, lambda bling: compute_total(bling, data_inicial, data_final), unit=unidade
    )


@router.get("/pedidos/vendas/{id_pedido}")
async def get_sales_order_detail(
    id_pedido: Annotated[int, Path(ge=1, description="Campo `id` da listagem, não o `numero` do pedido.")],
    unidade: UnitScope = None,
    *,
    request: Request,
) -> dict[str, Any]:
    """Detalha um pedido de venda pelo ID interno, sem dados de contato do cliente.

    Em cada item, `valor` é o preço unitário e `desconto` é um percentual. O nome da
    situação está em `GET /pedidos/vendas/situacoes`, pelo `id` de `situacao`.
    """
    return await company_use(request).run(
        Permission.VIEW_ORDERS, lambda bling: _fetch_order(bling, id_pedido), unit=unidade
    )


async def _fetch_order(bling: BlingReader, id_pedido: int) -> dict[str, Any]:
    with bling_errors("Detalhe do pedido"):
        return await get_sales_order(bling, id_pedido)
