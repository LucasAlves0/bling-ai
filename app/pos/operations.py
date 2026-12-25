"""A Central de Operações: as vendas acompanhadas que cada pessoa alcança. Desenho em docs/OPERATIONS.md.

Só lê o que o worker já guardou: abrir ou atualizar a tela não consulta o Bling. Quem alcança o quê é decidido pelo
banco, na própria regra de leitura de `pos_orders`.
"""

import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, Field
from sqlalchemy import ARRAY, Row, Uuid, and_, bindparam, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.access.actions import Action
from app.access.context import Identity, company_transaction
from app.access.permissions import Permission
from app.access.team import administering
from app.database.engine import Database
from app.database.models import BusinessRules, PosCompany, PosOrder
from app.pos.projection import Doubt, Stage
from app.sales_orders import NOBODY

LIMIT = 300
RECENT = timedelta(hours=24)
KEPT_OPEN = timedelta(days=2)  # o mesmo prazo em que o worker ainda confere uma venda parada
DEFAULT_INACTIVE_MINUTES = 20


class SaleStage(StrEnum):
    OPEN = "aberta"
    FINISHED = "finalizada"
    CANCELLED = "cancelada"
    DELETED = "excluida"
    UNKNOWN = "desconhecida"


class SellerState(StrEnum):
    KNOWN = "identificado"
    NOBODY = "sem_vendedor"  # o Bling declarou que não há
    NOT_LINKED = "nao_ligado"  # há um código, e ninguém disse de quem é
    NOT_INFORMED = "nao_informado"


class Origin(StrEnum):
    EVENT = "aviso"
    CHECK = "conferencia"


class FeedState(StrEnum):
    ON = "ligados"
    OFF = "desligados"
    CONFIRM = "confirmar"  # a empresa conectou de novo, e o proprietário precisa cadastrar outra vez


_STAGES = {
    Stage.OPEN: SaleStage.OPEN,
    Stage.FINISHED: SaleStage.FINISHED,
    Stage.CANCELLED: SaleStage.CANCELLED,
    Stage.DELETED: SaleStage.DELETED,
    Stage.UNKNOWN: SaleStage.UNKNOWN,
}
_DOUBTS = {
    Doubt.NOT_READ: "O Bling ainda não foi consultado sobre esta venda.",
    Doubt.STALE: "O Bling avisou de uma mudança que a consulta ainda não mostra.",
    Doubt.MISSING: "O Bling não encontrou este pedido.",
    Doubt.NO_ANSWER: "O Bling não respondeu na última consulta.",
}


class PlaceRef(BaseModel):
    id: uuid.UUID
    nome: str


class SellerView(BaseModel):
    estado: SellerState
    id: uuid.UUID | None = None
    nome: str | None = None
    codigo: str | None = Field(None, description="Só quando o código do Bling ainda não foi ligado a uma pessoa.")


class ItemView(BaseModel):
    codigo: str | None
    descricao: str | None
    quantidade: Decimal | None
    valor: Decimal | None


class SaleView(BaseModel):
    id: uuid.UUID
    numero: str | None
    etapa: SaleStage
    situacao: str | None = Field(description="Como a conta do Bling a chama.")
    unidade: PlaceRef | None = Field(description="null: a loja não foi informada ou ninguém a ligou a uma unidade.")
    vendedor: SellerView
    total: Decimal | None
    itens: list[ItemView]
    duvida: str | None = Field(description="Por que isto pode não ser o que está no Bling agora.")
    vista_em: datetime = Field(description="Quando o Teseu soube desta venda.")
    movimento_em: datetime = Field(description="A última mudança conhecida. Daqui se conta a inatividade.")
    movimento_por: Origin
    conferida_em: datetime | None = Field(description="Quando o Bling respondeu sobre ela pela última vez.")
    esperando_desde: datetime | None = Field(description="O aviso mais antigo que ainda espera uma consulta.")


class FeedView(BaseModel):
    conectada: bool
    avisos: FeedState
    ultimo_aviso_em: datetime | None
    ultima_consulta_em: datetime | None
    esperando_desde: datetime | None
    sem_regra_de_abertas: bool = Field(description="Ninguém disse quais situações são de pedidos em aberto.")


class OperationsView(BaseModel):
    agora: datetime = Field(description="O relógio do servidor: o do computador pode estar errado.")
    inativa_apos_minutos: int
    pode_configurar: bool
    fonte: FeedView
    vendas: list[SaleView]
    incompleta: bool = Field(description=f"Há mais de {LIMIT} vendas; só as mais recentes vieram.")


async def _places(session: AsyncSession, orders: Sequence[PosOrder]) -> dict[uuid.UUID, Row]:
    """Unidade e vendedor de cada venda. Quem decide o que pode ser dito é o banco."""
    wanted = text("SELECT * FROM pos_sale_places(:sales)").bindparams(bindparam("sales", type_=ARRAY(Uuid)))
    return {row.sale: row for row in await session.execute(wanted, {"sales": [order.id for order in orders]})}


def _seller(code: str | None, place: Row) -> SellerView:
    if place.person_id is not None:
        return SellerView(estado=SellerState.KNOWN, id=place.person_id, nome=place.person_name)
    if code is None:
        return SellerView(estado=SellerState.NOT_INFORMED)
    if code == NOBODY:
        return SellerView(estado=SellerState.NOBODY)
    return SellerView(estado=SellerState.NOT_LINKED, codigo=code)


def view_of(order: PosOrder, place: Row) -> SaleView:
    changed, warned = order.changed_at or order.created_at, order.last_event_at
    by_event = warned is not None and warned >= changed
    return SaleView(
        id=order.id,
        numero=order.number,
        etapa=_STAGES[Stage(order.stage)],
        situacao=order.status_name,
        unidade=None if place.unit_id is None else PlaceRef(id=place.unit_id, nome=place.unit_name),
        vendedor=_seller(order.seller_ref, place),
        total=order.total,
        itens=[ItemView(**{key: item.get(key) for key in ItemView.model_fields}) for item in order.items],
        duvida=None if order.doubt is None else _DOUBTS[Doubt(order.doubt)],
        vista_em=min(order.first_event_at or order.created_at, order.created_at),
        movimento_em=warned if by_event else changed,
        movimento_por=Origin.EVENT if by_event else Origin.CHECK,
        conferida_em=order.observed_at,
        esperando_desde=order.waiting_since,
    )


_MOVED = func.greatest(PosOrder.last_event_at, PosOrder.changed_at, PosOrder.created_at)
_STILL_SHOWN = or_(
    func.now() - RECENT < _MOVED,
    and_(PosOrder.stage.in_((Stage.OPEN, Stage.UNKNOWN)), func.now() - KEPT_OPEN < _MOVED),
)


async def read_feed(session: AsyncSession, identity: Identity, *, enabled: bool) -> FeedView:
    found = (await session.execute(text("SELECT * FROM pos_feed_state()"))).one()
    rules = await session.scalar(
        select(BusinessRules.content).where(
            BusinessRules.company_id == identity.company_id,
            BusinessRules.published_at.is_not(None),
            BusinessRules.ended_at.is_(None),
        )
    )
    state = FeedState.ON if found.holds else FeedState.CONFIRM if found.registered else FeedState.OFF
    return FeedView(
        conectada=found.connected,
        avisos=state if enabled else FeedState.OFF,
        ultimo_aviso_em=found.last_event_at,
        ultima_consulta_em=found.last_read_at,
        esperando_desde=found.waiting_since,
        sem_regra_de_abertas=not (rules or {}).get("abertas"),
    )


async def read_sales(session: AsyncSession) -> tuple[list[SaleView], bool]:
    wanted = select(PosOrder).where(_STILL_SHOWN).order_by(_MOVED.desc(), PosOrder.id.desc()).limit(LIMIT + 1)
    orders = (await session.scalars(wanted)).all()
    shown = orders[:LIMIT]
    places = await _places(session, shown)
    # Uma venda que saiu do alcance entre as duas leituras fica de fora.
    return [view_of(order, places[order.id]) for order in shown if order.id in places], len(orders) > LIMIT


async def read_operations(database: Database, identity: Identity, *, enabled: bool) -> OperationsView:
    async with company_transaction(database, identity) as operation:
        operation.access.units_for(Permission.VIEW_OPERATIONS)
        minutes = await operation.session.scalar(select(PosCompany.inactive_minutes))
        sales, more = await read_sales(operation.session)
        return OperationsView(
            agora=await operation.session.scalar(select(func.clock_timestamp())),
            inativa_apos_minutos=minutes or DEFAULT_INACTIVE_MINUTES,
            pode_configurar=operation.access.allows(Permission.MANAGE_RULES),
            fonte=await read_feed(operation.session, identity, enabled=enabled),
            vendas=sales,
            incompleta=more,
        )


async def set_inactivity(database: Database, identity: Identity, minutes: int) -> None:
    changing = administering(
        database, identity, Action.POS_SETTINGS_CHANGED, identity.company_id, Permission.MANAGE_RULES
    )
    async with changing as operation:
        await operation.session.execute(text("SELECT set_pos_inactivity(:minutes)"), {"minutes": minutes})


class CheckAnswer(StrEnum):
    ASKED = "asked"
    WAIT = "wait"  # pedida há pouco, ou excluída
    MISSING = "missing"


async def ask_check(database: Database, identity: Identity, sale: uuid.UUID) -> CheckAnswer:
    """Pede ao worker que leia a venda de novo. Só quem a vê consegue."""
    async with company_transaction(database, identity) as operation:
        operation.access.units_for(Permission.VIEW_OPERATIONS)
        return CheckAnswer(await operation.session.scalar(text("SELECT request_pos_check(:sale)"), {"sale": sale}))
