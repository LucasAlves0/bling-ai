"""O que as vendas passadas sugerem que se ofereça junto: pedir, conferir, decidir, publicar e voltar atrás.

Nada daqui publica sozinho nem avisa alguém. Desenho em docs/LEARNING.md.
"""

import asyncio
from datetime import date, datetime
from decimal import Decimal
from fractions import Fraction
from typing import Self
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, model_validator

from app.access.permissions import Permission
from app.access.units import open_units
from app.learning import curation, experiment
from app.learning.baskets import Refusal
from app.learning.pairs import Counts, Criteria
from app.offers.engine import Compatibility
from app.products.service import NO_SOURCE, Quantity, named_products
from app.routers.guard import company_use, database_of
from app.routers.offer_rules import Amount, Note, ProductRef, Title
from app.routers.team import Done, UnitName, identity_of, team_refusals
from app.sales_service import Failure, QueryFailed

router = APIRouter(prefix="/aprendizado", tags=["recomendações aprendidas"])

OFF = "As recomendações aprendidas estão desligadas neste servidor."
NO_HISTORY = (
    "Ainda não há vendas passadas que o Teseu possa analisar: nenhuma fonte provou ter todos os pedidos com os itens."
)


class CriteriaView(BaseModel):
    """Números de piloto. Os da loja são uma decisão do proprietário."""

    dias: int
    cestas_minimas: int
    juntos_minimo: int
    confianca_minima: float
    lift_minimo: float
    semanas_minimas: int


class FactsView(BaseModel):
    pedidos: int = Field(description="Pedidos diferentes que a fonte entregou, no alcance pedido.")
    cestas: int = Field(description="As vendas em que os pares foram procurados.")
    cestas_depois: int = Field(description="As do fim do período, que só conferem.")
    descoberta_ate: date
    fora: dict[str, int] = Field(description="Por que os outros pedidos não contaram.")
    pares: int = Field(description="Quantos passaram dos mínimos. A lista traz só os de maior lift, até um limite.")


class RunView(BaseModel):
    id: UUID
    estado: str
    motivo: Refusal | None
    unidade: UnitName | None = Field(description="null: a empresa toda.")
    inicio: date
    fim: date
    fonte: str
    simulada: bool
    pedida_por: str | None
    pedida_em: datetime
    terminou_em: datetime | None
    regra: int | None = Field(description="A versão das regras de negócio que disse o que é uma venda. 0 é a inicial.")
    conexao_atual: bool
    criterios: CriteriaView
    resumo: FactsView | None


class PublicationView(BaseModel):
    id: UUID
    numero: int
    analise: UUID
    regras: int = Field(description="Quantas a publicação criou.")
    valendo: int = Field(description="Quantas valem agora: nem pausadas, nem arquivadas, nem de outra conexão.")
    restaura: UUID | None
    publicada_por: str | None
    publicada_em: datetime
    terminou_em: datetime | None


class StatusView(BaseModel):
    ligado: bool = Field(description="false: nenhuma regra aprendida vale, e só é possível ler e reverter.")
    motivo: str | None = Field(description="Por que uma análise não pode ser pedida.")
    unidades: list[UnitName]
    regra_atual: int
    em_vigor: PublicationView | None
    analises: list[RunView]
    publicacoes: list[PublicationView]


class CountsView(BaseModel):
    """Contagens, e o que sai delas. As fórmulas estão em docs/LEARNING.md."""

    cestas: int
    com_x: int
    com_y: int
    juntos: int
    suporte: float
    confianca: float | None
    popularidade: float | None
    lift: float | None


class ReviewView(BaseModel):
    id: UUID
    numero: int
    aceito: bool
    titulo: str | None
    compatibilidade: Compatibility
    evidencia: str | None
    motivo: str | None
    estoque_minimo: Quantity
    prioridade: int
    por: str | None
    em: datetime


class PairView(BaseModel):
    id: UUID
    produto_x: ProductRef
    produto_y: ProductRef
    descoberta: CountsView
    depois: CountsView
    semanas: int
    regra_manual: bool = Field(description="Alguém já escreveu uma regra com este par. Ela não é trocada.")
    decisao: ReviewView | None


class RunDetails(BaseModel):
    analise: RunView
    pares: list[PairView]


class Asking(BaseModel):
    unidade: UUID | None = Field(None, description="null: a empresa toda.")


class Deciding(BaseModel):
    vista: int = Field(ge=0, description="O número da decisão que a tela mostrava; 0 sem nenhuma.")
    aceito: bool
    titulo: Title | None = None
    compatibilidade: Compatibility = Compatibility.UNKNOWN
    evidencia: Note | None = None
    motivo: Note | None = None
    estoque_minimo: Amount = Decimal(1)
    prioridade: int = Field(50, ge=1, le=100)

    @model_validator(mode="after")
    def _makes_sense(self) -> Self:
        if self.aceito and not self.titulo:
            raise ValueError("Dê um título à regra.")
        if self.aceito and self.compatibilidade is Compatibility.INCOMPATIBLE:
            raise ValueError("Um par incompatível não pode ser aceito.")
        if self.compatibilidade is Compatibility.CONFIRMED and not self.evidencia:
            raise ValueError("Escreva como a compatibilidade foi confirmada.")
        if not self.aceito and not self.motivo:
            raise ValueError("Escreva por que o par foi rejeitado.")
        return self


class Publishing(BaseModel):
    analise: UUID
    vista: UUID | None = Field(description="A publicação que a tela mostrava em vigor.")
    decisoes: list[UUID] = Field(min_length=1, max_length=curation.MOST, description="As que a tela mostrava.")


class Restoring(BaseModel):
    publicacao: UUID
    vista: UUID | None


class Reverting(BaseModel):
    vista: UUID


class ArmView(BaseModel):
    blocos: int
    oportunidades: int
    vistas: int
    compras: int
    mantidas: int
    taxa: float | None


class ExperimentView(BaseModel):
    """Um ensaio do método com uma loja inventada. Não diz nada sobre a loja de verdade."""

    simulado: bool
    efeito_real: float = Field(description="A diferença certa, que só uma loja inventada conhece.")
    oferta: ArmView
    controle: ArmView
    resultado: experiment.Verdict
    diferenca: float | None
    minimo: float | None
    maximo: float | None
    margem: Quantity | None = Field(description="null: desconhecida.")


def _only_on(request: Request) -> None:
    if not request.app.state.pos.learned:
        raise HTTPException(409, OFF)


def _why_not(request: Request) -> str | None:
    if not request.app.state.pos.learned:
        return OFF
    return NO_HISTORY if request.app.state.history_source is None else None


def _run(found: curation.KnownRun) -> RunView:
    row, criteria = found.row, Criteria.read(found.row.criteria)
    return RunView(
        id=row.id,
        estado=row.state,
        motivo=row.reason,
        unidade=UnitName(id=row.unit_id, nome=found.unit) if row.unit_id else None,
        inicio=row.starts_on,
        fim=row.ends_on,
        fonte=row.source,
        simulada=row.simulated,
        pedida_por=found.author,
        pedida_em=row.requested_at,
        terminou_em=row.finished_at,
        regra=row.rules_number,
        conexao_atual=found.holds,
        criterios=CriteriaView(
            dias=criteria.days,
            cestas_minimas=criteria.min_baskets,
            juntos_minimo=criteria.min_together,
            confianca_minima=float(criteria.min_confidence),
            lift_minimo=float(criteria.min_lift),
            semanas_minimas=criteria.min_weeks,
        ),
        resumo=FactsView(**row.facts) if row.facts else None,
    )


def _publication(found: curation.KnownPublication) -> PublicationView:
    row = found.row
    return PublicationView(
        id=row.id,
        numero=row.number,
        analise=found.run,
        regras=found.rules,
        valendo=found.working,
        restaura=row.restored_from,
        publicada_por=found.author,
        publicada_em=row.published_at,
        terminou_em=row.ended_at,
    )


def _rounded(value: Fraction | None) -> float | None:
    return None if value is None else round(float(value), 4)


def _counts(baskets: int, trigger: int, offer: int, together: int) -> CountsView:
    counts = Counts(baskets, trigger, offer, together)
    return CountsView(
        cestas=baskets,
        com_x=trigger,
        com_y=offer,
        juntos=together,
        suporte=_rounded(counts.support),
        confianca=_rounded(counts.confidence),
        popularidade=_rounded(counts.popularity),
        lift=_rounded(counts.lift),
    )


def _pair(found: curation.KnownPair, facts: FactsView) -> PairView:
    row, review = found.row, found.review
    return PairView(
        id=row.id,
        produto_x=ProductRef(id=row.trigger_product, codigo=row.trigger_code, descricao=row.trigger_name),
        produto_y=ProductRef(id=row.offer_product, codigo=row.offer_code, descricao=row.offer_name),
        descoberta=_counts(facts.cestas, row.with_trigger, row.with_offer, row.together),
        depois=_counts(facts.cestas_depois, row.later_trigger, row.later_offer, row.later_together),
        semanas=row.weeks,
        regra_manual=found.manual,
        decisao=review
        and ReviewView(
            id=review.row.id,
            numero=review.row.number,
            aceito=review.row.decision == "accepted",
            titulo=review.row.title,
            compatibilidade=review.row.compatibility,
            evidencia=review.row.evidence,
            motivo=review.row.reason,
            estoque_minimo=review.row.min_stock,
            prioridade=review.row.priority,
            por=review.author,
            em=review.row.created_at,
        ),
    )


@router.get("")
async def read(request: Request) -> StatusView:
    """O que já foi analisado e o que está em vigor. Abrir a tela não consulta o Bling."""
    database, who = database_of(request), identity_of(request)
    with team_refusals():
        found = await curation.read_situation(database, who)
        units = await open_units(database, who)
    return StatusView(
        ligado=request.app.state.pos.learned,
        motivo=_why_not(request),
        unidades=[UnitName(id=unit.id, nome=unit.name) for unit in units],
        regra_atual=found.rules_number,
        em_vigor=found.current and _publication(found.current),
        analises=[_run(one) for one in found.runs],
        publicacoes=[_publication(one) for one in found.publications],
    )


@router.post("/analises")
async def ask(wanted: Asking, request: Request) -> Done:
    """Deixa a análise para o worker. Uma por vez em cada empresa."""
    _only_on(request)
    if (source := request.app.state.history_source) is None:
        raise HTTPException(409, NO_HISTORY)
    with team_refusals():
        await curation.request_run(database_of(request), identity_of(request), source, wanted.unidade, Criteria())
    return Done()


@router.get("/analises/{id_analise}")
async def read_run(id_analise: UUID, request: Request) -> RunDetails:
    with team_refusals():
        found = await curation.read_run(database_of(request), identity_of(request), id_analise)
    if found is None:
        raise HTTPException(404, "Esta análise não existe mais.")
    run = _run(found[0])
    return RunDetails(analise=run, pares=[_pair(one, run.resumo) for one in found[1]])


@router.post("/pares/{id_par}/decisao")
async def decide(id_par: UUID, wanted: Deciding, request: Request) -> Done:
    """Aceita, corrige ou rejeita. Nada entra em vigor aqui."""
    _only_on(request)
    decision = curation.Decision(
        accepted=wanted.aceito,
        title=wanted.titulo,
        compatibility=wanted.compatibilidade,
        evidence=wanted.evidencia or None,
        reason=wanted.motivo or None,
        min_stock=wanted.estoque_minimo,
        priority=wanted.prioridade,
    )
    with team_refusals():
        await curation.review(database_of(request), identity_of(request), id_par, wanted.vista, decision)
    return Done()


async def _publish(request: Request, seen: UUID | None, bundle: curation.Bundle) -> None:
    source = request.app.state.product_source
    if source is None:
        raise QueryFailed(Failure.UNAVAILABLE, NO_SOURCE)

    async def look(bling):
        found = await named_products(bling, source, bundle.products)
        return found, bling.generation

    products, generation = await company_use(request).run(Permission.CURATE, look)
    if generation != bundle.generation:
        raise curation.TeamRefused(curation.OTHER_CONNECTION)
    await curation.publish(database_of(request), identity_of(request), seen, bundle, products)


@router.post("/publicacao")
async def publish(wanted: Publishing, request: Request) -> Done:
    """Põe em vigor as decisões aceitas e confirmadas da análise, no lugar da publicação anterior."""
    _only_on(request)
    with team_refusals():
        database, who = database_of(request), identity_of(request)
        bundle = await curation.read_bundle(database, who, wanted.analise, wanted.decisoes)
        await _publish(request, wanted.vista, bundle)
    return Done()


@router.post("/publicacao/restauracao")
async def restore(wanted: Restoring, request: Request) -> Done:
    """Uma publicação nova, com as mesmas decisões de uma anterior."""
    _only_on(request)
    with team_refusals():
        bundle = await curation.read_former(database_of(request), identity_of(request), wanted.publicacao)
        await _publish(request, wanted.vista, bundle)
    return Done()


@router.post("/publicacao/reversao")
async def revert(wanted: Reverting, request: Request) -> Done:
    """Tira de vigor as regras aprendidas. As escritas à mão continuam."""
    with team_refusals():
        await curation.revert(database_of(request), identity_of(request), wanted.vista)
    return Done()


def _arm(found: experiment.Arm) -> ArmView:
    return ArmView(
        blocos=found.blocks,
        oportunidades=found.opportunities,
        vistas=found.shown,
        compras=found.bought,
        mantidas=found.kept,
        taxa=found.rate,
    )


@router.get("/experimento")
async def rehearse(request: Request) -> ExperimentView:
    """O método de comparação, ensaiado com vendas inventadas. Nenhum cliente participa de um experimento."""
    _only_on(request)
    shop = experiment.Shop()
    report = await asyncio.to_thread(_rehearsal, shop)
    return ExperimentView(
        simulado=report.simulated,
        efeito_real=shop.truth,
        oferta=_arm(report.offer),
        controle=_arm(report.control),
        resultado=report.verdict,
        diferenca=report.difference,
        minimo=report.low,
        maximo=report.high,
        margem=report.margin,
    )


def _rehearsal(shop: experiment.Shop) -> experiment.Report:
    return experiment.analyse("ensaio", experiment.simulate(shop, "ensaio", seed=1), simulated=True)
