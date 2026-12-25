"""O painel de quem acompanha a loja. Nenhuma destas rotas consulta o Bling nem um modelo de IA."""

import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from enum import IntEnum, StrEnum
from typing import Annotated

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field

from app.insights.overview import SMALL, Group, Nature, Overview, Sales, read_overview
from app.pos.operations import PlaceRef
from app.routers.guard import database_of
from app.routers.team import identity_of, team_refusals

router = APIRouter(prefix="/painel", tags=["painel"])


class Days(IntEnum):
    """Os períodos que a tela oferece. Os três contam para trás a partir de agora."""

    DAY = 1
    WEEK = 7
    MONTH = 30


class Unit(StrEnum):
    COUNT = "quantidade"
    MONEY = "BRL"


class Indicator(BaseModel):
    id: str
    nome: str
    valor: Decimal | None = Field(description="null: não há o que mostrar. Não é zero.")
    de: int | None = Field(None, description="De quantos casos, quando o valor é uma parte deles.")
    unidade: Unit
    natureza: Nature
    criterio: str = Field(description="O que entra na conta.")
    motivo: str | None = Field(None, description="Por que não é um fato completo.")


class GroupView(BaseModel):
    id: uuid.UUID | None
    nome: str
    finalizadas: int
    total: Decimal
    ticket_medio: Decimal | None
    canceladas: int
    sem_confirmacao: int


class OverviewView(BaseModel):
    dias: int
    desde: datetime
    ate: datetime
    ultimo_aviso_em: datetime | None
    ultima_consulta_em: datetime | None
    falta: list[str] = Field(description="Por que as contas de venda podem estar incompletas.")
    indicadores: list[Indicator]
    unidades: list[GroupView]
    vendedores: list[GroupView]
    filtro_unidades: list[PlaceRef]
    filtro_vendedores: list[PlaceRef]
    sem_dados: dict[str, str] = Field(description="Indicadores que o Teseu não mostra, e por quê.")


# O que foi pedido e não pode ser mostrado com honestidade.
MISSING = {
    "Total do Bling": "O total de todos os pedidos fica em Vendas. Aqui só entram as vendas acompanhadas no caixa.",
    "Metas": "Nenhuma política de metas foi definida pelo proprietário.",
    "Devoluções": "Ainda não foi decidido como uma devolução entra nas contas.",
    "Vendas causadas pelas sugestões": "A peça entrar depois da sugestão não prova que entrou por causa dela.",
}


def _group(one: Group) -> GroupView:
    return GroupView(
        id=one.id,
        nome=one.name,
        finalizadas=one.sales.finished,
        total=one.sales.total,
        ticket_medio=one.sales.ticket,
        canceladas=one.sales.cancelled,
        sem_confirmacao=one.sales.unsettled,
    )


def _of_sales(sales: Sales, partial: bool) -> list[Indicator]:
    unpriced = sales.finished - sales.priced
    without = f"{unpriced} sem valor informado, fora da conta." if unpriced else None
    why = "Veja o que falta, acima." if partial else None

    def one(id_: str, name: str, value, unit: Unit, criterion: str, reason: str | None = why) -> Indicator:
        nature = Nature.PARTIAL if reason else Nature.FACT
        return Indicator(
            id=id_, nome=name, valor=value, unidade=unit, natureza=nature, criterio=criterion, motivo=reason
        )

    ticket = one(
        "ticket_medio", "Valor médio por venda", sales.ticket, Unit.MONEY,
        "O valor das vendas finalizadas dividido pela quantidade delas.", without or why,
    )  # fmt: skip
    if sales.ticket is None:
        ticket = ticket.model_copy(
            update={"natureza": Nature.UNCLEAR, "motivo": "Nenhuma venda finalizada com valor no período."}
        )
    return [
        one("finalizadas", "Vendas finalizadas", sales.finished, Unit.COUNT,
            "Vendas do caixa que as regras da empresa dão como finalizadas."),
        one("total", "Valor das finalizadas", sales.total, Unit.MONEY,
            "A soma do valor final de cada uma, como está no Bling.", without or why),
        ticket,
        one("canceladas", "Canceladas ou excluídas", sales.cancelled, Unit.COUNT,
            "Vendas que o Bling mostra como canceladas ou que foram excluídas."),
        one("abertas", "Ainda abertas", sales.open, Unit.COUNT, "Como estão agora, e não como estavam no período."),
        Indicator(
            id="sem_confirmacao", nome="Sem confirmação", valor=sales.unsettled, unidade=Unit.COUNT,
            natureza=Nature.UNCLEAR if sales.unsettled else Nature.FACT,
            criterio="Vendas em que a última consulta falhou, está atrasada ou trouxe uma situação sem regra.",
            motivo="Não se sabe como terminaram." if sales.unsettled else None,
        ),
    ]  # fmt: skip


def _of_offers(found: Overview) -> list[Indicator]:
    totals, cut = found.offers, "Havia mais do que cabe aqui." if found.offers_cut else None
    few = "Nenhuma venda finalizada para comparar." if not totals.comparable else (
        f"Menos de {SMALL} vendas para comparar." if totals.comparable < SMALL else None
    )  # fmt: skip
    return [
        Indicator(
            id="sugestoes_vistas", nome="Sugestões vistas", valor=totals.seen, de=totals.emitted, unidade=Unit.COUNT,
            natureza=Nature.PARTIAL if cut else Nature.FACT,
            criterio="Sugestões que estiveram à vista na página, das que foram criadas.", motivo=cut,
        ),
        Indicator(
            id="incluidas_depois", nome="Peça incluída depois da sugestão",
            valor=totals.included if totals.comparable else None, de=totals.comparable or None, unidade=Unit.COUNT,
            natureza=Nature.UNCLEAR if few else Nature.PARTIAL if cut else Nature.FACT,
            criterio="Das vendas finalizadas pela mesma pessoa, com a sugestão vista. Não prova que ela foi a causa.",
            motivo=few or cut,
        ),
    ]  # fmt: skip


@router.get("/visao")
async def overview(
    request: Request,
    dias: Annotated[Days, Query(description="As últimas 24 horas, 7 ou 30 dias.")] = Days.WEEK,
    unidade: uuid.UUID | None = None,
    vendedor: uuid.UUID | None = None,
) -> OverviewView:
    """Os indicadores do que a pessoa alcança. Os filtros só escolhem entre o que ela já pode ver."""
    with team_refusals():
        found = await read_overview(
            database_of(request),
            identity_of(request),
            timedelta(days=dias),
            enabled=request.app.state.pos.events,
            unit=unidade,
            seller=vendedor,
        )
    return OverviewView(
        dias=dias,
        desde=found.since,
        ate=found.until,
        ultimo_aviso_em=found.feed.ultimo_aviso_em,
        ultima_consulta_em=found.feed.ultima_consulta_em,
        falta=list(found.gaps),
        indicadores=[*_of_sales(found.sales, bool(found.gaps)), *_of_offers(found)],
        unidades=[_group(one) for one in found.units],
        vendedores=[_group(one) for one in found.sellers],
        filtro_unidades=[PlaceRef(id=id_, nome=name) for id_, name in found.unit_options],
        filtro_vendedores=[PlaceRef(id=id_, nome=name) for id_, name in found.seller_options],
        sem_dados=MISSING,
    )
