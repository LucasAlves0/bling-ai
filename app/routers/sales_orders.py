"""As rotas de vendas. O que cada consulta faz está em app/sales_service.py."""

from datetime import UTC, datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Path, Query, Request
from pydantic import BaseModel, Field

from app.access.permissions import Permission
from app.routers.guard import company_use
from app.sales_service import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    ComparisonResponse,
    IsoDate,
    RelativePeriodsResponse,
    SalesOrdersResponse,
    SalesTotalResponse,
    StatusGroup,
    comparison_of,
    fetch_order,
    fetch_statuses,
    orders_of,
    periods_of,
    total_of,
)

router = APIRouter()

UnitScope = Annotated[UUID | None, Query(description="Uma unidade. Recusada enquanto o Bling não separar os pedidos.")]


@router.get("/pedidos/vendas", response_model=SalesOrdersResponse)
async def get_sales_orders(
    data_inicial: Annotated[IsoDate, Query(description="Início do intervalo, em YYYY-MM-DD.")],
    data_final: Annotated[IsoDate, Query(description="Fim do intervalo, em YYYY-MM-DD.")],
    pagina: Annotated[int, Query(ge=1)] = 1,
    limite: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    situacoes: Annotated[
        list[Annotated[int, Field(ge=1)]], Query(max_length=50, description="IDs de `GET /pedidos/vendas/situacoes`.")
    ] = (),
    grupo: Annotated[StatusGroup | None, Query(description="Um grupo das regras da empresa.")] = None,
    unidade: UnitScope = None,
    *,
    request: Request,
):
    """Lista uma página de pedidos de venda do Bling em um intervalo de datas.

    O intervalo usa os filtros `dataInicial` e `dataFinal` da ferramenta `listSalesOrders`.
    O contrato os separa dos filtros de alteração e de data prevista, mas não nomeia a data
    filtrada. A interpretação adotada é a data do pedido, devolvida no campo `data`, com os
    dois limites incluídos, como observado nas respostas reais.

    Para as próximas páginas de um grupo, repita `situacoes` com os IDs devolvidos: a lista
    continua a mesma, ainda que a regra da empresa mude no meio.
    """
    wanted = sorted(set(situacoes))
    return await orders_of(company_use(request), data_inicial, data_final, pagina, limite, wanted, grupo, unidade)


class SalesStatus(BaseModel):
    id: int
    nome: str


class SalesStatusesResponse(BaseModel):
    id_modulo: int = Field(description="Módulo de pedidos de venda identificado no Bling.")
    situacoes: list[SalesStatus]


# As rotas fixas precisam vir antes de /pedidos/vendas/{id_pedido}, que também casaria com elas.
@router.get("/pedidos/vendas/situacoes", response_model=SalesStatusesResponse)
async def get_sales_statuses(request: Request):
    """Lista IDs e nomes das situações de pedidos de venda da conta.

    O MCP não tem uma ferramenta que liste as situações de um módulo. Elas são reunidas
    das transições, então uma situação sem nenhuma transição configurada não aparece.
    """
    catalog = await company_use(request).run(Permission.VIEW_ORDERS, fetch_statuses)
    return SalesStatusesResponse(id_modulo=catalog.module_id, situacoes=catalog.statuses)


@router.get("/pedidos/vendas/total", response_model=SalesTotalResponse)
async def get_sales_total(
    data_inicial: Annotated[IsoDate, Query(description="Início do intervalo, em YYYY-MM-DD.")],
    data_final: Annotated[IsoDate, Query(description="Fim do intervalo, em YYYY-MM-DD.")],
    unidade: UnitScope = None,
    *,
    request: Request,
):
    """Quantidade e valor dos pedidos do período pela regra da empresa, com todas as lojas somadas.

    Mede pedidos de venda, não valor faturado ou recebido. Se `completo` for false, os
    números cobrem só as páginas somadas antes da falha.
    """
    return await total_of(company_use(request), data_inicial, data_final, unidade)


@router.get("/pedidos/vendas/comparacao")
async def get_sales_comparison(
    data_inicial: Annotated[IsoDate, Query(description="Início do período atual.")],
    data_final: Annotated[IsoDate, Query(description="Fim do período atual.")],
    base_inicial: Annotated[IsoDate, Query(description="Início do período com que se compara.")],
    base_final: Annotated[IsoDate, Query(description="Fim do período com que se compara.")],
    request: Request,
) -> ComparisonResponse:
    """Compara dois períodos escolhidos por quem pergunta. Nenhum é suposto como o equivalente do outro."""
    return await comparison_of(company_use(request), (data_inicial, data_final), (base_inicial, base_final))


@router.get("/pedidos/vendas/periodos")
async def get_relative_periods(request: Request) -> RelativePeriodsResponse:
    """As datas de hoje, desta semana e deste mês, como a empresa os definiu nas regras. Não consulta o Bling."""
    return await periods_of(company_use(request), datetime.now(UTC))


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
        Permission.VIEW_ORDERS, lambda bling: fetch_order(bling, id_pedido), unit=unidade
    )
