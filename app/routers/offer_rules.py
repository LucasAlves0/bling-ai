"""As regras de sugestão de venda: escrever, simular, publicar, pausar e arquivar. Nada aqui avisa ninguém."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Self
from uuid import UUID

from fastapi import APIRouter, Query, Request
from pydantic import AwareDatetime, BaseModel, Field, StringConstraints, model_validator

from app.access.permissions import Permission
from app.access.units import open_units
from app.offers import rules
from app.offers.engine import Compatibility, Line, Reason, SaleFacts, Verdict, in_order, judge, winner
from app.offers.metrics import read_report
from app.offers.settings import Mode, read_mode, set_mode
from app.products.service import NO_SOURCE, Quantity
from app.products.source import ProductSource
from app.routers.guard import company_use, database_of
from app.routers.team import Done, UnitName, identity_of, team_refusals
from app.sales_service import Failure, QueryFailed

router = APIRouter(prefix="/sugestoes", tags=["sugestões de venda"])

Code = Annotated[str, StringConstraints(pattern=r"^[!-~]{1,64}$")]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
Note = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]
Amount = Annotated[Decimal, Field(gt=0, le=1_000_000, decimal_places=4)]


class ProductRef(BaseModel):
    id: str
    codigo: str | None
    descricao: str


class VersionView(BaseModel):
    id: UUID
    numero: int
    titulo: str
    produto_x: ProductRef
    produto_y: ProductRef
    unidade: UnitName | None = Field(description="null: vale em todas as unidades.")
    compatibilidade: Compatibility
    evidencia: str | None
    observacao: str | None
    estoque_minimo: Quantity
    prioridade: int
    inicio: datetime | None
    fim: datetime | None
    criada_por: str | None
    criada_em: datetime
    publicada_por: str | None
    publicada_em: datetime | None
    terminou_em: datetime | None
    conexao_atual: bool = Field(description="false: a empresa conectou de novo, e os produtos precisam ser escolhidos.")


class RuleView(BaseModel):
    id: UUID
    revisao: int
    pausada: bool
    aprendida: bool = Field(description="Nasceu de uma análise das vendas: só muda por uma publicação de lá.")
    ignorada: bool = Field(description="Aprendida, com o recurso desligado neste servidor: não sugere nada.")
    publicada: VersionView | None
    rascunho: VersionView | None


class RulesList(BaseModel):
    regras: list[RuleView]
    produtos_disponiveis: bool = Field(description="false: sem a consulta de produtos, uma regra não pode ser escrita.")
    motivo: str | None
    unidades: list[UnitName]
    aprendizado: bool = Field(description="Há recomendações aprendidas para ver: o recurso está ligado, ou já esteve.")


class History(BaseModel):
    versoes: list[VersionView]


class SeenRule(BaseModel):
    revisao: int = Field(description="A que a página mostrava. Se mudou, nada é gravado.")


class Writing(BaseModel):
    regra: UUID | None = Field(None, description="null cria uma regra.")
    revisao: int = 0
    titulo: Title
    produto_x: Code = Field(description="O ID do produto no Bling.")
    produto_y: Code
    unidade: UUID | None = None
    compatibilidade: Compatibility = Compatibility.UNKNOWN
    evidencia: Note | None = None
    observacao: Note | None = None
    estoque_minimo: Amount = Decimal(1)
    prioridade: int = Field(50, ge=1, le=100, description="1 vem primeiro.")
    inicio: AwareDatetime | None = None
    fim: AwareDatetime | None = None

    @model_validator(mode="after")
    def _makes_sense(self) -> Self:
        if self.produto_x == self.produto_y:
            raise ValueError("Escolha dois produtos diferentes.")
        if self.inicio and self.fim and self.fim <= self.inicio:
            raise ValueError("O fim precisa ser depois do início.")
        return self


class Publication(SeenRule):
    rascunho: UUID


class Pausing(SeenRule):
    pausada: bool


class TestLine(BaseModel):
    __test__ = False  # o nome não é o de um teste

    produto: Code | None = Field(description="null: um item que o Bling não ligou a um produto.")
    quantidade: Decimal | None = Field(Decimal(1), ge=0, le=1_000_000)


class Scenario(BaseModel):
    """Uma venda inventada. O estoque também é de teste: nada é consultado no Bling."""

    itens: list[TestLine] = Field(max_length=50)
    unidade: UUID | None = None
    aberta: bool = True
    duvida: bool = False
    estoque: dict[Code, Decimal | None] = Field({}, max_length=50, description="Por produto. Ausente: desconhecido.")
    quando: AwareDatetime | None = None


class CheckView(BaseModel):
    motivo: Reason
    passou: bool


class VerdictView(BaseModel):
    regra: UUID
    versao: UUID
    titulo: str
    rascunho: bool
    recusada_por: Reason | None
    conferencias: list[CheckView]


class SimulationView(BaseModel):
    avaliadas: list[VerdictView]
    escolhida: UUID | None = Field(description="A versão que seria sugerida. Uma por venda.")


def _source(request: Request) -> ProductSource:
    source: ProductSource | None = request.app.state.product_source
    if source is None:
        raise QueryFailed(Failure.UNAVAILABLE, NO_SOURCE)
    return source


def _view(saved: rules.Saved | None) -> VersionView | None:
    if saved is None:
        return None
    row = saved.row
    return VersionView(
        id=row.id,
        numero=row.number,
        titulo=row.title,
        produto_x=ProductRef(id=row.trigger_product, codigo=row.trigger_code, descricao=row.trigger_name),
        produto_y=ProductRef(id=row.offer_product, codigo=row.offer_code, descricao=row.offer_name),
        unidade=UnitName(id=row.unit_id, nome=saved.unit) if row.unit_id else None,
        compatibilidade=row.compatibility,
        evidencia=row.evidence,
        observacao=row.note,
        estoque_minimo=row.min_stock,
        prioridade=row.priority,
        inicio=row.starts_at,
        fim=row.ends_at,
        criada_por=saved.author,
        criada_em=row.created_at,
        publicada_por=saved.publisher,
        publicada_em=row.published_at,
        terminou_em=row.ended_at,
        conexao_atual=saved.holds,
    )


@router.get("/regras")
async def read(request: Request) -> RulesList:
    database, who = database_of(request), identity_of(request)
    with team_refusals():
        found = await rules.read_rules(database, who)
        units = await open_units(database, who)
    available = request.app.state.product_source is not None
    return RulesList(
        regras=[
            RuleView(
                id=one.id,
                revisao=one.revision,
                pausada=one.paused_at is not None,
                aprendida=one.learned,
                ignorada=one.learned and not request.app.state.pos.learned,
                publicada=_view(one.current),
                rascunho=_view(one.draft),
            )
            for one in found
        ],
        produtos_disponiveis=available,
        motivo=None if available else NO_SOURCE,
        unidades=[UnitName(id=unit.id, nome=unit.name) for unit in units],
        aprendizado=request.app.state.pos.learned or any(one.learned for one in found),
    )


@router.get("/regras/{id_regra}/versoes")
async def history(id_regra: UUID, request: Request) -> History:
    with team_refusals():
        found = await rules.read_history(database_of(request), identity_of(request), id_regra)
    return History(versoes=[_view(one) for one in found])


@router.post("/regras")
async def write(wanted: Writing, request: Request) -> Done:
    """Grava o rascunho, com os dois produtos conferidos agora no Bling."""
    source, use = _source(request), company_use(request)

    async def look(bling):
        found = [await rules.find_product(bling, source, code) for code in (wanted.produto_x, wanted.produto_y)]
        return found, bling.generation

    with team_refusals():
        (trigger, offer), generation = await use.run(Permission.CURATE, look)
        content = rules.Content(
            title=wanted.titulo,
            trigger=trigger,
            offer=offer,
            unit=wanted.unidade,
            compatibility=wanted.compatibilidade,
            evidence=wanted.evidencia or None,
            note=wanted.observacao or None,
            min_stock=wanted.estoque_minimo,
            priority=wanted.prioridade,
            starts_at=wanted.inicio,
            ends_at=wanted.fim,
        )
        await rules.save_draft(
            database_of(request), identity_of(request), generation, wanted.regra, wanted.revisao, content
        )
    return Done()


@router.post("/regras/{id_regra}/publicacao")
async def publish(id_regra: UUID, wanted: Publication, request: Request) -> Done:
    """Confere os produtos de novo: um deles pode ter sido retirado depois que o rascunho foi escrito."""
    database, who, source = database_of(request), identity_of(request), _source(request)
    with team_refusals():
        draft = await rules.read_draft(database, who, id_regra, wanted.revisao)

        async def look(bling):
            for code in (draft.trigger_product, draft.offer_product):
                await rules.find_product(bling, source, code)

        await company_use(request).run(Permission.CURATE, look)
        await rules.publish(database, who, id_regra, wanted.revisao, wanted.rascunho)
    return Done()


@router.post("/regras/{id_regra}/pausa")
async def pause(id_regra: UUID, wanted: Pausing, request: Request) -> Done:
    with team_refusals():
        await rules.pause(database_of(request), identity_of(request), id_regra, wanted.revisao, wanted.pausada)
    return Done()


@router.post("/regras/{id_regra}/arquivamento")
async def archive(id_regra: UUID, wanted: SeenRule, request: Request) -> Done:
    with team_refusals():
        await rules.archive(database_of(request), identity_of(request), id_regra, wanted.revisao)
    return Done()


class ModeView(BaseModel):
    modo: Mode
    desde: datetime | None
    avisos_liberados: bool = Field(description="false: este servidor não avisa ninguém, qualquer que seja o modo.")


class NewMode(BaseModel):
    modo: Mode


@router.get("/modo")
async def read_current_mode(request: Request) -> ModeView:
    with team_refusals():
        found = await read_mode(database_of(request), identity_of(request))
    return ModeView(modo=found.mode, desde=found.since, avisos_liberados=request.app.state.pos.offers)


@router.post("/modo")
async def change_mode(wanted: NewMode, request: Request) -> Done:
    with team_refusals():
        allowed = request.app.state.pos.offers
        await set_mode(database_of(request), identity_of(request), wanted.modo, live_allowed=allowed)
    return Done()


class SpreadView(BaseModel):
    """Em segundos. Um percentil só aparece com medidas bastantes: p95 com 20, p99 com 100."""

    medidas: int
    media: float | None
    p50: float | None
    p95: float | None
    p99: float | None
    maximo: float | None


class ReportView(BaseModel):
    dias: int
    avaliadas: int
    incompleta: bool = Field(description="true: havia mais, e só as mais novas foram contadas.")
    esperando: int
    resultados: dict[str, int] = Field(description="Quantas decisões terminaram de cada jeito.")
    motivos_das_regras: dict[str, int] = Field(description="Por regra: uma venda com três regras conta três vezes.")
    consultas_de_estoque: int
    tempos: dict[str, SpreadView]


@router.get("/avaliacao")
async def read_evaluation(request: Request, dias: Annotated[int, Query(ge=1, le=30)] = 7) -> ReportView:
    """O que a avaliação fez. Só contagens e tempos: nenhum pedido, produto ou nome."""
    with team_refusals():
        found = await read_report(database_of(request), identity_of(request), timedelta(days=dias))
    return ReportView(
        dias=dias,
        avaliadas=found.total,
        incompleta=found.cut,
        esperando=found.waiting,
        resultados=found.outcomes,
        motivos_das_regras=found.refusals,
        consultas_de_estoque=found.stock_calls,
        tempos={
            step: SpreadView(medidas=one.count, media=one.mean, p50=one.p50, p95=one.p95, p99=one.p99, maximo=one.worst)
            for step, one in found.steps.items()
        },
    )


def _verdict(verdict: Verdict, drafts: set[UUID]) -> VerdictView:
    return VerdictView(
        regra=verdict.rule.rule,
        versao=verdict.rule.id,
        titulo=verdict.rule.title,
        rascunho=verdict.rule.id in drafts,
        recusada_por=verdict.refused,
        conferencias=[CheckView(motivo=check.reason, passou=check.passed) for check in verdict.checks],
    )


@router.post("/regras/simulacao")
async def simulate(wanted: Scenario, request: Request) -> SimulationView:
    """O que aconteceria com esta venda. Um rascunho entra no lugar da versão publicada da mesma regra."""
    database, who = database_of(request), identity_of(request)
    now = wanted.quando or datetime.now(UTC)
    with team_refusals():
        found = await rules.read_rules(database, who)
    if not request.app.state.pos.learned:  # como a avaliação das vendas
        found = [one for one in found if not one.learned]
    chosen = [(one, one.draft or one.current) for one in found]
    known = [
        rules.as_rule(version.row, paused=one.paused_at is not None, holds=version.holds)
        for one, version in chosen
        if version is not None
    ]
    sale = SaleFacts(
        open=wanted.aberta,
        doubt=wanted.duvida,
        unit=wanted.unidade,
        lines=tuple(Line(item.produto, item.quantidade) for item in wanted.itens),
    )
    verdicts = [judge(rule, sale, wanted.estoque.get(rule.offer), now) for rule in in_order(known)]
    best = winner(verdicts)
    drafts = {one.draft.row.id for one in found if one.draft}
    return SimulationView(
        avaliadas=[_verdict(verdict, drafts) for verdict in verdicts], escolhida=best and best.rule.id
    )
