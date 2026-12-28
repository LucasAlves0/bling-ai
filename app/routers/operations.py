"""A Central de Operações. As vendas vêm do banco: nenhuma destas rotas consulta o Bling."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.pos.operations import CheckAnswer, OperationsView, ask_check, read_operations, set_inactivity
from app.routers.guard import database_of
from app.routers.team import Done, identity_of, team_refusals

router = APIRouter(prefix="/operacoes", tags=["operações"])


class Inactivity(BaseModel):
    minutos: int = Field(ge=5, le=480)


class CheckAsked(BaseModel):
    pedida: bool = Field(description="false: já foi pedida há menos de 30 s, ou a venda foi excluída.")


@router.get("")
async def operations(request: Request) -> OperationsView:
    """As vendas acompanhadas que a pessoa alcança, e se os avisos do Bling estão chegando."""
    with team_refusals():
        return await read_operations(database_of(request), identity_of(request), enabled=request.app.state.pos.events)


@router.get("/atualizacoes")
async def updates(request: Request, desde: Annotated[str | None, Query(max_length=120)] = None) -> OperationsView:
    """O que mudou desde `desde`, ou a lista inteira quando ele não serve mais. A página pergunta sozinha."""
    with team_refusals():
        return await read_operations(
            database_of(request), identity_of(request), enabled=request.app.state.pos.events, since=desde
        )


@router.post("/inatividade")
async def change_inactivity(pedido: Inactivity, request: Request) -> Done:
    """Depois de quantos minutos sem mudança uma venda aparece como parada."""
    with team_refusals():
        await set_inactivity(database_of(request), identity_of(request), pedido.minutos)
    return Done()


@router.post("/{id_venda}/conferencia", status_code=202)
async def check_sale(id_venda: UUID, request: Request) -> CheckAsked:
    """Pede uma nova consulta ao Bling. Quem a faz é o worker, em alguns segundos."""
    with team_refusals():
        answer = await ask_check(database_of(request), identity_of(request), id_venda)
    if answer is CheckAnswer.MISSING:
        raise HTTPException(404, "Venda não encontrada.")
    return CheckAsked(pedida=answer is CheckAnswer.ASKED)
