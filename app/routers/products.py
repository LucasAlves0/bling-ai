"""Produtos, preços e estoque. A tradução das falhas em HTTP está em app/routers/failures.py."""

from functools import partial
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field, StringConstraints

from app.access.links import deposit_scope
from app.access.permissions import Permission
from app.products.service import MAX_LIMIT, NO_SOURCE, ProductsResponse, find_products
from app.products.source import ProductSource, SearchBy
from app.routers.guard import company_use, database_of
from app.routers.team import UnitName, identity_of
from app.sales_service import Failure, QueryFailed

router = APIRouter(tags=["produtos"])

SearchText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class ProductsStatus(BaseModel):
    disponivel: bool
    motivo: str | None
    simulada: bool
    unidades: list[UnitName] = Field(description="As que têm depósito ligado e que a pessoa alcança.")


@router.get("/produtos/situacao")
async def products_status(request: Request) -> ProductsStatus:
    """O que a tela pode oferecer, sem consultar o Bling."""
    source: ProductSource | None = request.app.state.product_source
    if source is None:
        return ProductsStatus(disponivel=False, motivo=NO_SOURCE, simulada=False, unidades=[])
    scope = await deposit_scope(database_of(request), identity_of(request), Permission.VIEW_STOCK)
    units = {unit.id: UnitName(id=unit.id, nome=unit.name) for unit in scope.units.values()}
    return ProductsStatus(disponivel=True, motivo=None, simulada=source.simulated, unidades=list(units.values()))


@router.get("/produtos")
async def list_products(
    request: Request,
    busca: Annotated[SearchText, Query(description="O código exato, o ID, ou parte da descrição.")],
    por: SearchBy = SearchBy.DESCRIPTION,
    pagina: Annotated[int, Query(ge=1, le=1000)] = 1,
    limite: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = 20,
    unidade: UUID | None = None,
) -> ProductsResponse:
    """Procura produtos e traz o estoque dos depósitos que a pessoa alcança."""
    source: ProductSource | None = request.app.state.product_source
    if por is SearchBy.DESCRIPTION and len(busca) < 3:
        raise QueryFailed(Failure.INVALID, "Escreva ao menos três letras da descrição.")
    if source is None:
        raise QueryFailed(Failure.UNAVAILABLE, NO_SOURCE)
    read_scope = partial(deposit_scope, database_of(request), identity_of(request), Permission.VIEW_STOCK, unit=unidade)
    found = await company_use(request).run(
        Permission.VIEW_STOCK,
        lambda bling: find_products(bling, source, read_scope, por, busca, pagina, limite, unidade),
    )
    return found.response
