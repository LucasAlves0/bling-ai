"""A caixa de sugestões de quem está no balcão. Cada leitura é conferida de novo pelo banco (app/offers/inbox.py)."""

from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.http_security import SESSION_COOKIE
from app.offers import inbox, results
from app.offers.inbox import Reader
from app.offers.push import InvalidTarget, Target, public_key
from app.offers.results import Answer, Ending, Totals
from app.offers.settings import Mode
from app.routers.guard import database_of
from app.routers.sessions import explained
from app.routers.team import Done, identity_of, team_refusals

HISTORY = 50

router = APIRouter(prefix="/sugestoes", tags=["sugestões"])


class ProductName(BaseModel):
    descricao: str
    codigo: str | None


class OfferInfo(BaseModel):
    id: UUID
    venda: str | None = Field(description="O número que o caixa mostra.")
    levou: ProductName
    sugerido: ProductName
    observacao: str | None
    unidade: str
    disponivel: Decimal = Field(description="Quanto havia ao sugerir. Pode ter mudado.")
    criada_em: datetime
    vence_em: datetime
    vista_em: datetime | None


class BrowserNotices(BaseModel):
    liberados: bool = Field(description="false: este servidor não envia avisos ao navegador.")
    chave: str | None
    ligados: bool = Field(description="Neste computador, para esta pessoa.")


class InboxView(BaseModel):
    agora: datetime
    modo: Mode
    avisos_liberados: bool = Field(description="false: este servidor não mostra sugestões a ninguém.")
    computador_autorizado: bool
    pausada: bool
    navegador: BrowserNotices
    sugestoes: list[OfferInfo]
    recentes: list["RecentInfo"] = Field(description="Já saíram da tela, e a pessoa ainda pode responder.")


class RecentInfo(BaseModel):
    id: UUID
    venda: str | None
    levou: ProductName
    sugerido: ProductName
    unidade: str
    criada_em: datetime
    oferecida: bool = Field(description="A pessoa já disse que ofereceu.")


class Seen(BaseModel):
    ids: Annotated[list[UUID], Field(min_length=1, max_length=50)]


class Response(StrEnum):
    OFFERED = "ja_ofereci"
    DISMISSED = "dispensada"
    INCOMPATIBLE = "incompativel"


ANSWERS = {
    Response.OFFERED: Answer.OFFERED,
    Response.DISMISSED: Answer.DISMISSED,
    Response.INCOMPATIBLE: Answer.INCOMPATIBLE,
}


class Answering(BaseModel):
    resposta: Response


class Pause(BaseModel):
    pausada: bool


class Subscription(BaseModel):
    """O que o Chrome entrega ao se inscrever. Serve para avisar este navegador: não vai para o log nem volta."""

    endereco: str = Field(max_length=1000, repr=False)
    chave: str = Field(max_length=200, repr=False)
    segredo: str = Field(max_length=100, repr=False)


class TotalsView(BaseModel):
    """Tudo observado. Nada daqui prova que a sugestão causou uma inclusão."""

    emitidas: int
    entregues: int = Field(description="Chegaram à página da pessoa.")
    recebidas_pelo_navegador: int
    vistas: int = Field(description="A base das respostas e das vendas abaixo.")
    respostas: dict[Response, int] = Field(description="Uma sugestão pode ter duas: oferecida e depois dispensada.")
    sem_resposta: int
    respondidas_sem_ver: int = Field(description="Fora das vistas: a resposta veio depois de a venda andar.")
    vendas: dict[Ending, int] = Field(description="Cada sugestão vista está em exatamente uma.")
    incluidas_depois: int = Field(description="Y entrou depois de vista e estava na venda finalizada.")
    comparaveis: int = Field(description="Finalizadas pela mesma pessoa, em que se sabe o que houve com Y.")


class RuleTotalsView(BaseModel):
    regra: UUID
    titulo: str
    totais: TotalsView


class HistoryEntry(BaseModel):
    id: UUID
    criada_em: datetime
    venda: str | None
    unidade: str
    pessoa: str
    regra: str
    levou: str
    sugerido: str
    entregue: bool
    vista: bool
    respostas: list[Response]
    desfecho: Ending


class ResultsView(BaseModel):
    dias: int
    oportunidades: int | None = Field(description="Nulo para quem só alcança algumas unidades.")
    em_silencio: int = Field(description="Decididas sem avisar ninguém. Fora de todas as contas.")
    incompleto: bool
    totais: TotalsView
    regras: list[RuleTotalsView]
    historico: list[HistoryEntry] = Field(description=f"As {HISTORY} mais novas.")


class Received(BaseModel):
    mostrar: bool


def _reader(request: Request) -> Reader:
    state = request.app.state
    return Reader(database_of(request), state.access, request.cookies.get(SESSION_COOKIE, ""), state.pos.offers)


@router.get("")
async def read(request: Request) -> InboxView:
    """O que vale agora para esta pessoa, neste computador. Ler não marca como visto."""
    pos, reader = request.app.state.pos, _reader(request)
    with explained(refused_status=403):
        found = await inbox.read_inbox(reader)
        recent = await inbox.recent_offers(reader)
    return InboxView(
        agora=found.now,
        modo=found.mode,
        avisos_liberados=pos.offers,
        computador_autorizado=found.computer,
        pausada=found.paused,
        navegador=BrowserNotices(liberados=pos.push, chave=public_key(pos), ligados=found.subscribed),
        sugestoes=[
            OfferInfo(
                id=one.id,
                venda=one.order,
                levou=ProductName(descricao=one.trigger, codigo=one.trigger_code),
                sugerido=ProductName(descricao=one.offer, codigo=one.offer_code),
                observacao=one.note,
                unidade=one.unit,
                disponivel=one.available,
                criada_em=one.created_at,
                vence_em=one.expires_at,
                vista_em=one.seen_at,
            )
            for one in found.offers
        ],
        recentes=[
            RecentInfo(
                id=one.id,
                venda=one.order,
                levou=ProductName(descricao=one.trigger, codigo=one.trigger_code),
                sugerido=ProductName(descricao=one.offer, codigo=one.offer_code),
                unidade=one.unit,
                criada_em=one.created_at,
                oferecida=one.offered,
            )
            for one in recent
        ],
    )


def _totals(found: Totals) -> TotalsView:
    return TotalsView(
        emitidas=found.emitted,
        entregues=found.delivered,
        recebidas_pelo_navegador=found.received,
        vistas=found.seen,
        respostas={shown: found.answers.get(answer, 0) for shown, answer in ANSWERS.items()},
        sem_resposta=found.unanswered,
        respondidas_sem_ver=found.answered_unseen,
        vendas={one: found.endings.get(one, 0) for one in Ending},
        incluidas_depois=found.included,
        comparaveis=found.comparable,
    )


@router.get("/resultados")
async def read_results(request: Request, dias: Annotated[int, Query(ge=1, le=30)] = 30) -> ResultsView:
    """O que a equipe fez com as sugestões e como as vendas terminaram. O gerente, só nas unidades dele."""
    with team_refusals():
        found = await results.read_results(database_of(request), identity_of(request), timedelta(days=dias))
    shown = {answer: name for name, answer in ANSWERS.items()}
    return ResultsView(
        dias=dias,
        oportunidades=found.opportunities,
        em_silencio=found.silent,
        incompleto=found.cut,
        totais=_totals(found.totals),
        regras=[RuleTotalsView(regra=one.rule, titulo=one.title, totais=_totals(one.totals)) for one in found.rules],
        historico=[
            HistoryEntry(
                id=one.id,
                criada_em=one.created_at,
                venda=one.order,
                unidade=one.unit,
                pessoa=one.person,
                regra=one.rule,
                levou=one.trigger,
                sugerido=one.offer,
                entregue=one.delivered,
                vista=one.seen,
                respostas=[shown[answer] for answer in one.answers],
                desfecho=one.ending,
            )
            for one in found.entries[:HISTORY]
        ],
    )


@router.post("/{id_sugestao}/resposta")
async def answer(id_sugestao: UUID, wanted: Answering, request: Request) -> Done:
    """O que a pessoa fez. Nada muda no Bling."""
    with explained(refused_status=403):
        try:
            await inbox.answer(_reader(request), id_sugestao, ANSWERS[wanted.resposta])
        except inbox.AnswerRefused as exc:
            raise HTTPException(409, str(exc)) from None
    return Done()


@router.post("/vistas")
async def mark_seen(wanted: Seen, request: Request) -> Done:
    """A página estava à vista com estas sugestões."""
    with explained(refused_status=403):
        await inbox.mark_seen(_reader(request), wanted.ids)
    return Done()


@router.post("/pausa")
async def pause(wanted: Pause, request: Request) -> Done:
    """A própria pessoa para de receber, em qualquer computador, ou volta."""
    with explained(refused_status=403):
        await inbox.pause(_reader(request), wanted.pausada)
    return Done()


@router.post("/navegador")
async def subscribe(wanted: Subscription, request: Request) -> Done:
    """Liga os avisos deste navegador para esta pessoa. Se eram de outra, passam a ser só desta."""
    if not request.app.state.pos.push:
        raise HTTPException(409, "Os avisos do navegador estão desligados neste servidor.")
    try:
        target = Target.read(wanted.endereco, wanted.chave, wanted.segredo)
    except InvalidTarget:
        raise HTTPException(422, "Este navegador não pode receber avisos do Teseu. Use o Chrome.") from None
    with explained(refused_status=403), team_refusals():
        company = identity_of(request).company_id
        await inbox.subscribe(_reader(request), company, request.app.state.bling_keys, target)
    return Done()


@router.post("/navegador/desligamento")
async def unsubscribe(request: Request) -> Done:
    with explained(refused_status=403):
        await inbox.unsubscribe(_reader(request))
    return Done()


@router.post("/navegador/{id_aviso}/recebimento")
async def receive(id_aviso: UUID, request: Request) -> Received:
    """O navegador pergunta, ao receber um aviso, se ainda deve mostrá-lo. Um aviso alheio recebe a mesma resposta."""
    with explained(refused_status=403):
        return Received(mostrar=await inbox.receive(_reader(request), id_aviso))
