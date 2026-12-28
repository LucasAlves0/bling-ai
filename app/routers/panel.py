"""O painel de quem acompanha a loja. Nenhuma destas rotas consulta o Bling nem um modelo de IA."""

import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from enum import IntEnum, StrEnum
from typing import Annotated

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field

from app.access.permissions import Permission
from app.assistant.catalog import CATALOG
from app.assistant.usage import Total
from app.insights.controls import Switch, read_controls
from app.insights.health import Part, State, diagnose, judge_bling
from app.insights.overview import SMALL, Coverage, Group, Nature, Overview, Sales, read_overview
from app.insights.spending import Room, Slice, read_spending, warn_at
from app.integrations.codes import Connector
from app.offers.metrics import P95_FROM
from app.pos.intake import SourceChanged, remove_source
from app.pos.operations import PlaceRef
from app.routers.assistant import dollars
from app.routers.guard import AccessRefused, Reason, company_use, database_of
from app.routers.team import Done, identity_of, team_refusals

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


class HoleView(BaseModel):
    desde: datetime
    ate: datetime


class OverviewView(BaseModel):
    dias: int
    desde: datetime
    ate: datetime
    ultimo_aviso_em: datetime | None
    ultima_consulta_em: datetime | None
    falta: list[str] = Field(description="Por que as contas de venda podem estar incompletas.")
    cobertura: Coverage = Field(description="Quanto do período foi acompanhado. Só em `completa` um zero é um zero.")
    lacunas: list[HoleView] = Field(
        description="Todos os intervalos sem uma procura completa, dos mais antigos para os novos. O que termina em "
        "`ate` ainda está em aberto: em geral, são os minutos desde a última procura."
    )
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


UNSEEN = "O Teseu não acompanhou a loja neste período. Isto não quer dizer que não houve vendas."


def _of_sales(sales: Sales, partial: bool, seen: bool = True) -> list[Indicator]:
    """`seen` falso: nada do período foi acompanhado, e nenhuma venda chegou. Não há o que contar, nem zero."""
    unpriced = sales.finished - sales.priced
    without = f"{unpriced} sem valor informado, fora da conta." if unpriced else None
    why = "Veja o que falta, acima." if partial else None

    def one(id_: str, name: str, value, unit: Unit, criterion: str, reason: str | None = why) -> Indicator:
        nature = Nature.PARTIAL if reason else Nature.FACT
        if not seen:
            value, nature, reason = None, Nature.UNCLEAR, UNSEEN
        return Indicator(
            id=id_, nome=name, valor=value, unidade=unit, natureza=nature, criterio=criterion, motivo=reason
        )

    ticket = one(
        "ticket_medio", "Valor médio por venda", sales.ticket, Unit.MONEY,
        "O valor das vendas finalizadas dividido pela quantidade delas.", without or why,
    )  # fmt: skip
    if seen and sales.ticket is None:
        ticket = ticket.model_copy(
            update={"natureza": Nature.UNCLEAR, "motivo": "Nenhuma venda finalizada com valor no período."}
        )
    unsettled = one(
        "sem_confirmacao", "Sem confirmação", sales.unsettled, Unit.COUNT,
        "Vendas em que a última consulta falhou, está atrasada ou trouxe uma situação sem regra.",
    )  # fmt: skip
    if seen and sales.unsettled:
        unsettled = unsettled.model_copy(update={"natureza": Nature.UNCLEAR, "motivo": "Não se sabe como terminaram."})
    return [
        one("finalizadas", "Vendas finalizadas", sales.finished, Unit.COUNT,
            "Vendas do caixa que as regras da empresa dão como finalizadas."),
        one("total", "Valor das finalizadas", sales.total, Unit.MONEY,
            "A soma do valor final de cada uma, como está no Bling.", without or why),
        ticket,
        one("canceladas", "Canceladas ou excluídas", sales.cancelled, Unit.COUNT,
            "Vendas que o Bling mostra como canceladas ou que foram excluídas."),
        one("abertas", "Ainda abertas", sales.open, Unit.COUNT, "Como estão agora, e não como estavam no período."),
        unsettled,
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
    seen = found.coverage is not Coverage.NONE or bool(found.unit_options) or found.sales != Sales()
    return OverviewView(
        dias=dias,
        desde=found.since,
        ate=found.until,
        ultimo_aviso_em=found.feed.ultimo_aviso_em,
        ultima_consulta_em=found.feed.ultima_consulta_em,
        falta=list(found.gaps),
        cobertura=found.coverage,
        lacunas=[HoleView(desde=since, ate=until) for since, until in found.holes],
        indicadores=[*_of_sales(found.sales, bool(found.gaps), seen), *_of_offers(found)],
        unidades=[_group(one) for one in found.units],
        vendedores=[_group(one) for one in found.sellers],
        filtro_unidades=[PlaceRef(id=id_, nome=name) for id_, name in found.unit_options],
        filtro_vendedores=[PlaceRef(id=id_, nome=name) for id_, name in found.seller_options],
        sem_dados=MISSING,
    )


class HealthPart(BaseModel):
    id: str
    nome: str
    estado: State
    motivo: str
    ultima_vez_em: datetime | None = Field(description="O último sinal, aviso ou resposta válida.")
    total: int | None = Field(description="No período. null: não se conta.")
    por_hora: float | None
    falhas: int | None
    tipos_de_falha: dict[str, int]
    esperando: int | None
    esperando_desde: datetime | None
    medidas: int | None = Field(description="Quantas medidas formam os tempos.")
    p50_segundos: float | None
    p95_segundos: float | None = Field(description=f"null com menos de {P95_FROM} medidas: seria o acaso de uma delas.")


class HealthView(BaseModel):
    horas: int
    agora: datetime
    partes: list[HealthPart]


class Hours(IntEnum):
    HOUR = 1
    DAY = 24
    WEEK = 168


# Uma classe de falha vira uma frase. Um código que não está aqui aparece como "Outro motivo".
FAULTS = {
    "not_read": "Ainda não consultada",
    "stale_detail": "A consulta não mostrou a mudança avisada",
    "missing": "Pedido não encontrado",
    "no_answer": "O Bling não respondeu",
    "estoque_desconhecido": "Estoque desconhecido",
    "sem_consulta_de_estoque": "Sem uma consulta de estoque",
    "conexao_antiga": "A conexão mudou no meio",
    "no_connection": "Sem conexão com o Bling",
    "estoque_antigo": "O saldo consultado já era antigo",
    "falha": "A análise do arquivo falhou",
    "released": "Chamada que falhou, sem custo",
    "unknown": "Chamada sem contagem no fim",
}


def _health_part(one: Part, hours: int) -> HealthPart:
    kinds: dict[str, int] = {}
    for code, times in (one.failures or {}).items():
        shown = FAULTS.get(code, "Outro motivo")
        kinds[shown] = kinds.get(shown, 0) + times
    return HealthPart(
        id=one.id,
        nome=one.name,
        estado=one.state,
        motivo=one.reason,
        ultima_vez_em=one.last_at,
        total=one.total,
        por_hora=None if one.total is None else round(one.total / hours, 1),
        falhas=one.failed,
        tipos_de_falha=kinds,
        esperando=one.waiting,
        esperando_desde=one.waiting_since,
        medidas=one.measured,
        p50_segundos=one.p50 and round(one.p50, 2),
        p95_segundos=one.p95 and round(one.p95, 2),
    )


@router.get("/saude")
async def health(
    request: Request,
    horas: Annotated[Hours, Query(description="A última hora, 24 horas ou 7 dias.")] = Hours.DAY,
) -> HealthView:
    """Só o que já estava guardado: abrir esta tela não consulta o Bling nem um modelo."""
    state = request.app.state
    view = await (await company_use(request).connection(Permission.VIEW_AUDIT)).view()
    with team_refusals():
        found = await diagnose(
            database_of(request),
            identity_of(request),
            timedelta(hours=horas),
            bling=judge_bling(view.access, view.health),
            events_enabled=state.pos.events,
            assistant_installed=state.assistant is not None,
            resting=state.assistant.resting if state.assistant else frozenset(),
            files_enabled=state.attachments,
        )
    return HealthView(horas=horas, agora=found.at, partes=[_health_part(one, horas) for one in found.parts])


class Used(BaseModel):
    nome: str
    chamadas: int
    recusadas: int = Field(description="O provedor recusou antes de gerar. Não custam.")
    sem_contagem: int = Field(description="Ninguém sabe quanto usaram. Valem o máximo reservado.")
    contagem_invalida: int = Field(description="Das sem contagem, as que vieram com números que não fecham.")
    acima_da_reserva: int = Field(description="Gastaram mais do que o reservado. Contam inteiras.")
    estimado: Decimal | None = Field(description="null: nenhuma chamada com custo conhecido. Não é zero.")
    reservado: Decimal
    tokens_entrada: int
    tokens_saida: int
    natureza: Nature


class CeilingView(BaseModel):
    nome: str
    limite: Decimal | None
    usado: Decimal
    resta: Decimal | None
    situacao: Room


class TariffView(BaseModel):
    versao: str
    modelos: list[str]
    fonte: str
    simulada: bool


class SpendingView(BaseModel):
    dias: int
    moeda: str = "USD"
    total: Used
    por_provedor: list[Used]
    por_modelo: list[Used]
    por_recurso: list[Used]
    por_pessoa: list[Used] = Field(description="As vinte que mais usaram.")
    limites: list[CeilingView]
    avisar_em: int = Field(description="A partir de quantos por cento do limite a tela avisa.")
    tabelas: list[TariffView]
    so_simuladas: bool = Field(description="true: nenhuma chamada foi a um provedor de verdade.")
    sem_dados: dict[str, str]


class WarnAt(BaseModel):
    avisar_em: Annotated[int, Field(ge=50, le=95)]


NO_COST = {
    "Valor em reais": "Nenhuma regra de câmbio foi definida. Os valores ficam na moeda da tabela, o dólar.",
    "Custo por mil sugestões": "As sugestões vêm de regras fixas e não usam IA. Não há custo de IA para dividir.",
    "Cobrança do provedor": "O Teseu só estima, pela tabela de preços. A cobrança está na conta de cada provedor.",
    "Uso por unidade": "Uma pergunta é de uma pessoa, e não de uma unidade.",
}
FEATURES = {"conversation": "Conversas", "temporary": "Conversas temporárias", "question": "Chat de uma pergunta"}


def _used(found: Total, name: str) -> Used:
    nature = Nature.UNCLEAR if not found.calls else Nature.PARTIAL if found.held else Nature.ESTIMATE
    return Used(
        nome=name,
        chamadas=found.calls,
        recusadas=found.refused,
        sem_contagem=found.unknown,
        contagem_invalida=found.inconsistent,
        acima_da_reserva=found.over,
        estimado=dollars(found.estimated) if found.settled else None,
        reservado=dollars(found.held),
        tokens_entrada=found.input_tokens,
        tokens_saida=found.output_tokens,
        natureza=nature,
    )


@router.get("/uso")
async def usage(request: Request, dias: Annotated[Days, Query()] = Days.MONTH) -> SpendingView:
    """Quanto a IA usou e quanto ainda cabe. Nenhuma pergunta nem resposta aparece aqui."""
    with team_refusals():
        found = await read_spending(database_of(request), identity_of(request), timedelta(days=dias))

    def divided(one: Slice, shown) -> list[Used]:
        return [_used(total, shown(total.key)) for total in found.slices[one]]

    return SpendingView(
        dias=dias,
        total=_used(found.whole, "Total"),
        por_provedor=divided(Slice.PROVIDER, str),
        por_modelo=divided(Slice.MODEL, lambda key: CATALOG[key].label if key in CATALOG else key),
        por_recurso=divided(Slice.FEATURE, lambda key: FEATURES.get(key, key)),
        por_pessoa=divided(Slice.PERSON, lambda key: key or "Sem nome"),
        limites=[
            CeilingView(
                nome=one.name,
                limite=None if one.limit is None else dollars(one.limit),
                usado=dollars(one.used),
                resta=None if one.left is None else dollars(one.left),
                situacao=one.room(found.warn_at),
            )
            for one in found.ceilings
        ],
        avisar_em=found.warn_at,
        tabelas=[
            TariffView(
                versao=one.version,
                modelos=list(one.models),
                fonte=one.source or "Tabela antiga, que este programa não conhece mais.",
                simulada=one.simulated,
            )
            for one in found.tariffs
        ],
        so_simuladas=not found.real_calls,
        sem_dados=NO_COST,
    )


@router.post("/uso/aviso")
async def change_warning(wanted: WarnAt, request: Request) -> Done:
    """Só muda quando a tela avisa. Quem impede uma chamada são os limites do assistente."""
    with team_refusals():
        await warn_at(database_of(request), identity_of(request), wanted.avisar_em)
    return Done()


class ControlView(BaseModel):
    id: Switch
    ligado: bool
    pode_desligar: bool


class TallyView(BaseModel):
    acao: str
    feitas: int
    recusadas: int
    falhas: int
    ultima_em: datetime


class SessionsView(BaseModel):
    abertas: int
    pessoas: int
    encerradas: dict[str, int] = Field(description="Nas últimas 24 horas, por motivo.")


class ControlsView(BaseModel):
    dias: int
    controles: list[ControlView]
    trilha: list[TallyView]
    sessoes: SessionsView
    sem_dados: dict[str, str]


NOT_SHOWN = {
    "Conversas": "São de cada pessoa. Ninguém as lê por aqui, nem o proprietário, e não há decisão que permita isso.",
    "Senhas erradas": "Pertencem à conta da pessoa, que pode atuar em outra empresa. Ela as vê no próprio perfil.",
    "Chaves e segredos": "Nunca aparecem em nenhuma tela.",
}


@router.get("/controles")
async def controls(request: Request, dias: Annotated[Days, Query()] = Days.WEEK) -> ControlsView:
    """O que está ligado na empresa e o que mudou, sem nomes, conversas ou segredos."""
    view = await (await company_use(request).connection(Permission.VIEW_AUDIT)).view()
    with team_refusals():
        found = await read_controls(
            database_of(request),
            identity_of(request),
            timedelta(days=dias),
            bling=view.access,
            events_enabled=request.app.state.pos.events,
        )
    return ControlsView(
        dias=dias,
        controles=[ControlView(id=one.switch, ligado=one.on, pode_desligar=one.can) for one in found.controls],
        trilha=[
            TallyView(
                acao=one.action,
                feitas=one.succeeded,
                recusadas=one.denied,
                falhas=one.failed,
                ultima_em=one.last_at,
            )
            for one in found.trail
        ],
        sessoes=SessionsView(abertas=found.sessions, pessoas=found.people, encerradas=found.ended),
        sem_dados=NOT_SHOWN,
    )


@router.post("/controles/avisos/desligamento")
async def stop_events(request: Request) -> Done:
    """Para de aceitar os avisos de venda do Bling. Voltar exige registrar a fonte de novo, com outro segredo."""
    try:
        with team_refusals():
            await remove_source(database_of(request), identity_of(request), Connector.BLING_MCP)
    except SourceChanged:
        raise AccessRefused(409, Reason.CONFLICT, "Os avisos já estavam desligados. Abra a tela de novo.") from None
    return Done()
