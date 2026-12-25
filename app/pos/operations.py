"""A Central de Operações: as vendas acompanhadas que cada pessoa alcança. Desenho em docs/OPERATIONS.md.

Só lê o que o worker já guardou: abrir ou atualizar a tela não consulta o Bling. Quem alcança o quê é decidido pelo
banco, na própria regra de leitura de `pos_orders`.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from hashlib import sha256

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
    completa: bool = Field(description="false: `vendas` traz só o que mudou desde o cursor enviado.")
    vendas: list[SaleView]
    visiveis: list[uuid.UUID] | None = Field(
        description="As vendas que devem ficar na tela, quando não são mais as mesmas. As outras saem dela."
    )
    cursor: str = Field(description="Para pedir só as próximas mudanças.")
    incompleta: bool = Field(description=f"Há mais de {LIMIT} vendas; só as mais recentes vieram.")


async def _places(session: AsyncSession, orders: Sequence[PosOrder]) -> dict[uuid.UUID, Row]:
    """Unidade e vendedor de cada venda. Quem decide o que pode ser dito é o banco."""
    wanted = text("SELECT * FROM pos_sale_places(:sales)").bindparams(bindparam("sales", type_=ARRAY(Uuid)))
    return {row.sale: row for row in await session.execute(wanted, {"sales": [order.id for order in orders]})}


def seller_view(code: str | None, place: Row) -> SellerView:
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
        vendedor=seller_view(order.seller_ref, place),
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
# O prazo maior vem antes e sozinho: é ele que deixa o índice pular as vendas antigas.
_STILL_SHOWN = and_(
    func.now() - KEPT_OPEN < _MOVED,
    or_(func.now() - RECENT < _MOVED, PosOrder.stage.in_((Stage.OPEN, Stage.UNKNOWN))),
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


async def _read_sales(session: AsyncSession, wanted: Sequence[uuid.UUID]) -> list[SaleView]:
    if not wanted:
        return []
    chosen = select(PosOrder).where(PosOrder.id.in_(wanted)).order_by(_MOVED.desc(), PosOrder.id.desc())
    orders = (await session.scalars(chosen)).all()
    places = await _places(session, orders)
    # Uma venda que saiu do alcance entre as duas leituras fica de fora.
    return [view_of(order, places[order.id]) for order in orders if order.id in places]


@dataclass(frozen=True)
class Cursor:
    """Até onde uma tela já sabe. Não é uma permissão: o que ela pode ver é decidido de novo a cada pedido."""

    scope: str  # quem pergunta, o que alcança e como as unidades e pessoas se chamam
    version: int  # a maior versão que ela recebeu
    shown: str  # um resumo de quais vendas estavam na tela

    def __str__(self) -> str:
        return f"{self.scope}.{self.version}.{self.shown}"

    @classmethod
    def read(cls, value: str | None) -> Cursor | None:
        match = re.fullmatch(r"([0-9a-f]{64})\.([0-9]{1,18})\.([0-9a-f]{16})", value or "")
        return match and cls(match[1], int(match[2]), match[3])


def _digest(ids: Sequence[uuid.UUID]) -> str:
    return sha256(b"".join(sorted(one.bytes for one in ids))).hexdigest()[:16]


async def read_operations(
    database: Database, identity: Identity, *, enabled: bool, since: str | None = None
) -> OperationsView:
    """Todas as vendas da tela ou, com um cursor que ainda serve, só as que mudaram depois dele.

    A ordem das leituras importa: alcance, versões e, por último, o conteúdo. Uma mudança no meio vem repetida na
    próxima vez, e nunca fica de fora: a versão de uma empresa cresce na ordem em que as mudanças são confirmadas.
    """
    async with company_transaction(database, identity) as operation:
        operation.access.units_for(Permission.VIEW_OPERATIONS)
        session = operation.session
        scope = await session.scalar(select(func.pos_scope()))
        settings = (await session.execute(select(PosCompany.inactive_minutes, PosCompany.version))).one_or_none()
        newest = (
            select(PosOrder.id, PosOrder.version)
            .where(_STILL_SHOWN)
            .order_by(_MOVED.desc(), PosOrder.id.desc())
            .limit(LIMIT + 1)
        )
        found = (await session.execute(newest)).all()
        visible = {one.id: one.version for one in found[:LIMIT]}
        now = Cursor(scope, max(visible.values(), default=0), _digest(list(visible)))
        known = Cursor.read(since)
        # Um número acima do que a empresa já teve só acontece se o banco voltou de uma cópia.
        if known and (known.scope != scope or known.version > (settings.version if settings else 0)):
            known = None
        wanted = [one for one, version in visible.items() if known is None or version > known.version]
        sales = await _read_sales(session, wanted)
        # A venda que saiu das escolhidas não pode fazer a tela esquecer até onde já tinha lido.
        version = max(now.version, known.version if known else 0)
        return OperationsView(
            agora=await session.scalar(select(func.clock_timestamp())),
            inativa_apos_minutos=settings.inactive_minutes if settings else DEFAULT_INACTIVE_MINUTES,
            pode_configurar=operation.access.allows(Permission.MANAGE_RULES),
            fonte=await read_feed(session, identity, enabled=enabled),
            completa=known is None,
            vendas=sales,
            visiveis=list(visible) if known and known.shown != now.shown else None,
            incompleta=len(found) > LIMIT,
            cursor=str(replace(now, version=version)),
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
