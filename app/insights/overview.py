"""Os indicadores da loja em um período, e quanto cada um pode ser levado a sério. Desenho em docs/PANEL.md.

Tudo sai do que o Teseu já guardou: abrir o painel não consulta o Bling. Quem alcança qual venda é decidido pelo banco.
Os filtros só escolhem entre o que a pessoa já pode ver.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import ARRAY, Uuid, bindparam, func, select, text

from app.access.context import Identity, company_transaction
from app.access.permissions import Permission
from app.database.engine import Database
from app.database.models import BusinessRules, PosOrder
from app.offers.results import Entry, Totals, read_results
from app.pos.operations import FeedState, FeedView, SellerState, SellerView, read_feed, seller_view
from app.pos.projection import Stage

LIMIT = 20_000
SMALL = 20  # com menos casos, um a mais mudaria muito uma proporção
# Até aqui, um fim sem prova é só a procura seguinte, que se repete a cada poucos minutos. Isto escolhe o aviso: nunca
# esconde o intervalo nem completa o período.
COVERAGE_GAP = timedelta(hours=1)

Span = tuple[datetime, datetime]


class Nature(StrEnum):
    """O que um número é. Nenhum aparece sem isto."""

    FACT = "fato"  # contado a partir do que o Bling respondeu
    ESTIMATE = "estimativa"
    PARTIAL = "incompleto"  # é o que se sabe, e falta alguma coisa
    UNCLEAR = "inconclusivo"  # poucos casos, ou nenhum: não dá para concluir


class Coverage(StrEnum):
    """Quanto do período o Teseu acompanhou. Zero vendas só quer dizer "nenhuma venda" quando é tudo."""

    WHOLE = "completa"
    PART = "parcial"
    NONE = "nenhuma"


@dataclass(frozen=True)
class Sale:
    stage: Stage
    doubt: bool
    total: Decimal | None
    unit: tuple[uuid.UUID, str] | None
    seller: SellerView
    rules: int | None

    @property
    def settled(self) -> bool:
        return not self.doubt and self.stage is not Stage.UNKNOWN


@dataclass(frozen=True)
class Sales:
    """Somas do servidor, com `Decimal`. Uma venda em dúvida não entra em nenhuma soma, e é contada à parte."""

    finished: int = 0
    priced: int = 0  # das finalizadas, as que têm valor
    total: Decimal = Decimal(0)
    cancelled: int = 0
    open: int = 0
    unsettled: int = 0

    @property
    def ticket(self) -> Decimal | None:
        """Nulo sem nenhuma venda: zero seria um valor, e não a falta dele."""
        return (self.total / self.priced).quantize(Decimal("0.01")) if self.priced else None

    @classmethod
    def of(cls, sales: Sequence[Sale]) -> "Sales":
        known = [one for one in sales if one.settled]
        finished = [one for one in known if one.stage is Stage.FINISHED]
        prices = [one.total for one in finished if one.total is not None]
        return cls(
            finished=len(finished),
            priced=len(prices),
            total=sum(prices, Decimal(0)),
            cancelled=sum(one.stage in (Stage.CANCELLED, Stage.DELETED) for one in known),
            open=sum(one.stage is Stage.OPEN for one in known),
            unsettled=len(sales) - len(known),
        )


@dataclass(frozen=True)
class Group:
    id: uuid.UUID | None
    name: str
    sales: Sales


@dataclass(frozen=True)
class Overview:
    since: datetime
    until: datetime
    feed: FeedView
    gaps: tuple[str, ...]  # o que falta para as contas de venda estarem completas
    holes: tuple[Span, ...]  # quando nenhuma procura completa cobriu o período
    coverage: Coverage
    sales: Sales
    units: tuple[Group, ...]
    sellers: tuple[Group, ...]
    unit_options: tuple[tuple[uuid.UUID, str], ...]
    seller_options: tuple[tuple[uuid.UUID, str], ...]
    offers: Totals
    offers_cut: bool


_UNLINKED = {
    SellerState.NOBODY: "Sem vendedor",
    SellerState.NOT_INFORMED: "Vendedor não informado",
    SellerState.NOT_LINKED: "Vendedor ainda não ligado a uma pessoa",
}
NO_UNIT = "Loja não informada ou não ligada a uma unidade"


def _groups(sales: Sequence[Sale], key) -> tuple[Group, ...]:
    found: dict[tuple[uuid.UUID | None, str], list[Sale]] = {}
    for one in sales:
        found.setdefault(key(one), []).append(one)
    groups = [Group(id_, name, Sales.of(ones)) for (id_, name), ones in found.items()]
    return tuple(sorted(groups, key=lambda one: (-one.sales.total, one.name)))


def _unit(one: Sale) -> tuple[uuid.UUID | None, str]:
    return one.unit or (None, NO_UNIT)


def _seller(one: Sale) -> tuple[uuid.UUID | None, str]:
    known = one.seller.estado is SellerState.KNOWN
    return (one.seller.id, one.seller.nome) if known else (None, _UNLINKED[one.seller.estado])


def uncovered(spans: Sequence[Span], since: datetime, until: datetime) -> list[Span]:
    """O que sobra do período sem nenhum dos intervalos, que vêm em ordem. Nada é pequeno demais para aparecer."""
    holes, reached = [], since
    for began, ended in spans:
        if began > reached:
            holes.append((reached, min(began, until)))
        reached = max(reached, ended)
        if reached >= until:
            return holes
    return [*holes, (reached, until)]


def _gaps(
    coverage,
    feed: FeedView,
    holes: Sequence[Span],
    since: datetime,
    until: datetime,
    sales: Sequence[Sale],
    rules: int,
    cut: bool,
) -> list[str]:
    gaps = []
    if coverage is None or not feed.conectada:
        gaps.append("O Bling não está conectado. Vendas novas não estão chegando.")
    else:
        if coverage.since > since:
            gaps.append("O período começa antes da conexão atual. O que veio antes dela não aparece.")
        if feed.avisos is not FeedState.ON:
            gaps.append("Os avisos do Bling não estão ligados.")
        if coverage.covered_at is None or coverage.covered_at < until - COVERAGE_GAP:
            gaps.append("A última procura por vendas sem aviso não terminou há pouco.")
        elif not coverage.covered_whole:
            gaps.append("Há mais vendas em um dia do que o Teseu consegue procurar.")
    recent = [one for one in holes if one[1] == until and until - one[0] <= COVERAGE_GAP]
    if len(holes) > len(recent):
        gaps.append(
            "O Teseu não acompanhou a loja o tempo todo. Uma venda feita nos intervalos abaixo pode não aparecer, e "
            "uma encontrada depois conta na hora em que foi encontrada."
        )
    if recent:
        gaps.append("O fim do período ainda não foi conferido. Uma venda feita nele pode ainda não aparecer.")
    if any(not one.settled for one in sales):
        gaps.append("Há vendas sem confirmação do Bling. Elas ficam fora das somas.")
    if {one.rules for one in sales if one.rules is not None} - {rules}:  # mesmo que todas sejam da mesma, antiga
        gaps.append("As regras de negócio mudaram no período. Vendas antigas foram lidas com as regras de antes.")
    if cut:
        gaps.append("Havia mais vendas do que cabe aqui. Só as mais novas foram contadas.")
    return gaps


def _options(pairs) -> tuple[tuple[uuid.UUID, str], ...]:
    return tuple(sorted({one for one in pairs if one[0] is not None}, key=lambda one: one[1].casefold()))


async def read_overview(
    database: Database,
    identity: Identity,
    period: timedelta,
    *,
    enabled: bool,
    unit: uuid.UUID | None = None,
    seller: uuid.UUID | None = None,
) -> Overview:
    kept = PosOrder
    async with company_transaction(database, identity) as operation:
        operation.access.units_for(Permission.VIEW_OFFER_RESULTS)
        session = operation.session
        until = await session.scalar(select(func.clock_timestamp()))
        since = until - period
        # Quando o Teseu passou a acompanhar a venda. A data do pedido não é guardada, e nenhuma outra é suposta.
        asked = select(kept).where(kept.company_id == identity.company_id, kept.created_at > since)
        orders = (await session.scalars(asked.order_by(kept.created_at.desc()).limit(LIMIT))).all()
        named = text("SELECT * FROM pos_sale_places(:sales)").bindparams(bindparam("sales", type_=ARRAY(Uuid)))
        places = {row.sale: row for row in await session.execute(named, {"sales": [one.id for one in orders]})}
        feed = await read_feed(session, identity, enabled=enabled)
        published = select(BusinessRules.number).where(
            BusinessRules.company_id == identity.company_id,
            BusinessRules.published_at.is_not(None),
            BusinessRules.ended_at.is_(None),
        )
        rules = await session.scalar(published) or 0  # 0 é a regra inicial, como em app/business_rules/versions.py
        asked_for = text("SELECT * FROM pos_coverage(:since)")
        coverage = (await session.execute(asked_for, {"since": since})).one_or_none()
    holes = uncovered(list(zip(coverage.began, coverage.ended, strict=True)) if coverage else [], since, until)
    whole = [
        Sale(
            Stage(one.stage),
            one.doubt is not None or one.waiting_since is not None,  # um aviso sem resposta: ela pode já ser outra
            one.total,
            None if places[one.id].unit_id is None else (places[one.id].unit_id, places[one.id].unit_name),
            seller_view(one.seller_ref, places[one.id]),
            one.rules_number,
        )
        for one in orders
        if one.id in places
    ]
    chosen = [one for one in whole if unit in (None, _unit(one)[0]) and seller in (None, _seller(one)[0])]
    results = await read_results(database, identity, period)

    def shown(one: Entry) -> bool:
        return unit in (None, one.unit_id) and seller in (None, one.person_id)

    return Overview(
        since=since,
        until=until,
        feed=feed,
        gaps=tuple(_gaps(coverage, feed, holes, since, until, chosen, rules, len(orders) == LIMIT)),
        holes=tuple(holes),
        coverage=Coverage.WHOLE if not holes else Coverage.NONE if holes == [(since, until)] else Coverage.PART,
        sales=Sales.of(chosen),
        units=_groups(chosen, _unit),
        sellers=_groups(chosen, _seller),
        unit_options=_options(map(_unit, whole)),
        seller_options=_options(map(_seller, whole)),
        offers=Totals.of(filter(shown, results.entries)),
        offers_cut=results.cut,
    )
