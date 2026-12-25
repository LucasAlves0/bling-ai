"""A caixa de sugestões de quem está no balcão. Cada leitura é conferida de novo pelo banco (app/offers/inbox.py)."""

from datetime import datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.http_security import SESSION_COOKIE
from app.offers import inbox
from app.offers.inbox import Reader
from app.offers.push import InvalidTarget, Target, public_key
from app.offers.settings import Mode
from app.routers.guard import database_of
from app.routers.sessions import explained
from app.routers.team import Done, identity_of, team_refusals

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


class Seen(BaseModel):
    ids: Annotated[list[UUID], Field(min_length=1, max_length=50)]


class Pause(BaseModel):
    pausada: bool


class Subscription(BaseModel):
    """O que o Chrome entrega ao se inscrever. Serve para avisar este navegador: não vai para o log nem volta."""

    endereco: str = Field(max_length=1000, repr=False)
    chave: str = Field(max_length=200, repr=False)
    segredo: str = Field(max_length=100, repr=False)


class Received(BaseModel):
    mostrar: bool


def _reader(request: Request) -> Reader:
    state = request.app.state
    return Reader(database_of(request), state.access, request.cookies.get(SESSION_COOKIE, ""), state.pos.offers)


@router.get("")
async def read(request: Request) -> InboxView:
    """O que vale agora para esta pessoa, neste computador. Ler não marca como visto."""
    pos = request.app.state.pos
    with explained(refused_status=403):
        found = await inbox.read_inbox(_reader(request))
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
    )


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
