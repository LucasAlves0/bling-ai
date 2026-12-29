"""Pedir uma análise, decidir sobre cada par, publicar as decisões e voltar atrás.

O que vale na loja continua sendo uma regra de sugestão comum (app/offers): publicar cria uma para cada par aceito, com
a mesma exigência de compatibilidade confirmada, e reverter arquiva só as que a publicação criou. Tudo ou nada, em uma
transação. Uma regra escrita à mão nunca é trocada: com o mesmo par, a publicação é recusada e diz qual é.
"""

import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import ColumnElement, String, and_, cast, exists, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.access.actions import Action
from app.access.audit import Subject
from app.access.context import Identity, Operation, company_transaction
from app.access.permissions import Permission
from app.access.team import TeamChanged, TeamRefused, administering
from app.business_rules.versions import number_in_force
from app.database.engine import Database
from app.database.errors import DatabaseFailure
from app.database.models import (
    BlingConnection,
    LearningPair,
    LearningPublication,
    LearningReview,
    LearningRule,
    LearningRun,
    OfferRule,
    OfferRuleVersion,
    Unit,
    User,
)
from app.integrations.codes import Connector
from app.learning.history import HistorySource
from app.learning.pairs import Criteria
from app.offers.engine import Compatibility
from app.offers.rules import SAME_PAIR_RULE, Content, ProductGone, open_unit, put_in_force, write_draft
from app.products.source import Product

RUNS_SHOWN = 20
PUBLICATIONS_SHOWN = 20
MOST = 50  # regras em uma publicação: cada uma é uma decisão que alguém precisa ter lido
# Os últimos dias ainda mudam: um pedido é finalizado, cancelado ou devolvido. São 2, e mais 1 porque a data daqui é a
# de UTC, que à noite no Brasil já é a de amanhã.
SETTLED = timedelta(days=3)
CHANGED = "As decisões mudaram depois que a página as carregou. Confira a situação atual e tente de novo."
OTHER_CONNECTION = "A empresa conectou de novo ao Bling depois desta análise. Peça outra."
_REFUSED = {
    "no_connection": "A empresa não está conectada ao Bling.",
    "no_store": "Esta unidade não tem uma loja do Bling ligada a ela.",
    "too_many": "A empresa já pediu 20 análises nas últimas 24 horas. Tente amanhã.",
    "busy": "Já há uma análise em andamento. Espere o resultado dela.",
}


@dataclass(frozen=True)
class KnownRun:
    row: LearningRun
    unit: str | None
    author: str | None
    holds: bool  # os produtos ainda são os da conexão de agora


@dataclass(frozen=True)
class KnownReview:
    row: LearningReview
    author: str | None


@dataclass(frozen=True)
class KnownPair:
    row: LearningPair
    review: KnownReview | None  # a que vale
    manual: bool  # alguém já escreveu uma regra com este par, na mesma unidade


@dataclass(frozen=True)
class KnownPublication:
    row: LearningPublication
    author: str | None
    rules: int
    working: int  # as que valem agora: nem pausadas, nem arquivadas, nem de outra conexão
    run: uuid.UUID


@dataclass(frozen=True)
class Situation:
    runs: list[KnownRun]
    publications: list[KnownPublication]  # da mais nova para a mais antiga
    rules_number: int  # a regra da empresa em vigor

    @property
    def current(self) -> KnownPublication | None:
        return next((one for one in self.publications if one.row.ended_at is None), None)


@dataclass(frozen=True)
class Decision:
    accepted: bool
    title: str | None
    compatibility: Compatibility
    evidence: str | None
    reason: str | None
    min_stock: Decimal
    priority: int


@dataclass(frozen=True)
class Chosen:
    """Uma decisão que será publicada, com o par dela."""

    review: LearningReview
    pair: LearningPair


@dataclass(frozen=True)
class Bundle:
    """O que uma publicação leva, lido antes de consultar os produtos."""

    generation: int
    unit: uuid.UUID | None
    chosen: tuple[Chosen, ...]
    restored: uuid.UUID | None = None

    @property
    def products(self) -> list[str]:
        return sorted({one for each in self.chosen for one in (each.pair.trigger_product, each.pair.offer_product)})


def window(criteria: Criteria, now: datetime | None = None) -> tuple[date, date]:
    end = ((now or datetime.now(UTC)) - SETTLED).date()
    return end - timedelta(days=criteria.days - 1), end


async def request_run(
    database: Database, identity: Identity, source: HistorySource, unit: uuid.UUID | None, criteria: Criteria
) -> uuid.UUID:
    if unit is not None and not source.separates_stores:
        raise TeamRefused("As vendas passadas não dizem de que loja são. Peça a análise da empresa toda.")
    start, end = window(criteria)
    subject = Subject()
    async with administering(
        database, identity, Action.LEARNING_REQUESTED, subject, Permission.CURATE, unit=unit
    ) as operation:
        if unit is not None:
            await open_unit(operation.session, identity.company_id, unit)
        asked = text(
            "SELECT * FROM request_learning_run(:unit, :start, :end, CAST(:criteria AS jsonb), :source, :simulated)"
        )
        values = {
            "unit": unit,
            "start": start,
            "end": end,
            "criteria": json.dumps(criteria.stored()),
            "source": source.name,
            "simulated": source.simulated,
        }
        found = (await operation.session.execute(asked, values)).one()
        if found.outcome in _REFUSED:
            raise TeamRefused(_REFUSED[found.outcome])
        subject.id = found.run
    return found.run


async def _generation(session: AsyncSession, company: uuid.UUID) -> int | None:
    """A da conexão que vale agora; None sem uma."""
    return await session.scalar(
        select(BlingConnection.generation).where(
            BlingConnection.company_id == company,
            BlingConnection.connector == Connector.BLING_MCP,
            BlingConnection.status == "active",
        )
    )


def _published() -> ColumnElement[bool]:
    """Uma regra aprendida tem uma versão só: não é editada."""
    return OfferRuleVersion.published_at.is_not(None)


def _holds() -> ColumnElement[bool]:
    """A mesma regra de `bling_link_holds`: a conexão da versão, ou outra que provou ser da mesma conta."""
    return and_(
        BlingConnection.company_id == OfferRuleVersion.company_id,
        BlingConnection.connector == OfferRuleVersion.connector,
        BlingConnection.status == "active",
        or_(
            BlingConnection.generation == OfferRuleVersion.generation,
            BlingConnection.account_id == OfferRuleVersion.account_id,
        ),
    )


def _runs(company: uuid.UUID):
    return (
        select(LearningRun, Unit.name, User.name)
        .outerjoin(Unit, Unit.id == LearningRun.unit_id)
        .outerjoin(User, User.id == LearningRun.requested_by)
        .where(LearningRun.company_id == company)
    )


async def read_situation(database: Database, identity: Identity) -> Situation:
    async with company_transaction(database, identity) as operation:
        operation.access.require(Permission.CURATE)
        session, company = operation.session, identity.company_id
        generation = await _generation(session, company)
        runs = await session.execute(_runs(company).order_by(LearningRun.id.desc()).limit(RUNS_SHOWN))
        publications = await session.execute(
            select(
                LearningPublication,
                User.name,
                func.count(LearningRule.rule_id),
                func.count(LearningRule.rule_id).filter(
                    LearningPublication.ended_at.is_(None),
                    OfferRule.archived_at.is_(None),
                    OfferRule.paused_at.is_(None),
                    BlingConnection.generation.is_not(None),
                ),
                func.min(cast(LearningPair.run_id, String)),
            )
            .join(LearningRule, LearningRule.publication_id == LearningPublication.id)
            .join(LearningReview, LearningReview.id == LearningRule.review_id)
            .join(LearningPair, LearningPair.id == LearningReview.pair_id)
            .join(OfferRule, OfferRule.id == LearningRule.rule_id)
            .join(OfferRuleVersion, and_(OfferRuleVersion.rule_id == OfferRule.id, _published()))
            .outerjoin(BlingConnection, _holds())
            .outerjoin(User, User.id == LearningPublication.published_by)
            .where(LearningPublication.company_id == company)
            .group_by(LearningPublication.id, User.name)
            .order_by(LearningPublication.number.desc())
            .limit(PUBLICATIONS_SHOWN)
        )
        return Situation(
            [KnownRun(row, unit, author, row.generation == generation) for row, unit, author in runs],
            [
                KnownPublication(row, author, rules, working, uuid.UUID(run))
                for row, author, rules, working, run in publications
            ],
            await number_in_force(operation),
        )


async def read_run(database: Database, identity: Identity, run: uuid.UUID) -> tuple[KnownRun, list[KnownPair]] | None:
    async with company_transaction(database, identity) as operation:
        operation.access.require(Permission.CURATE)
        session, company = operation.session, identity.company_id
        found = (await session.execute(_runs(company).where(LearningRun.id == run))).one_or_none()
        if found is None:
            return None
        row, unit, author = found
        manual = exists().where(*_same_pair(row), ~_from_learning())
        rows = await session.execute(
            select(LearningPair, manual)
            .where(LearningPair.company_id == company, LearningPair.run_id == run)
            .order_by(LearningPair.place)
        )
        reviews = await _reviews(session, company, run)
        return (
            KnownRun(row, unit, author, row.generation == await _generation(session, company)),
            [KnownPair(pair, reviews.get(pair.id), taken) for pair, taken in rows],
        )


def _same_pair(run: LearningRun):
    """Uma regra em vigor com o par, na mesma unidade e na mesma conexão da análise."""
    version = OfferRuleVersion
    return (
        version.company_id == LearningPair.company_id,
        version.connector == run.connector,
        version.generation == run.generation,
        version.published_at.is_not(None),
        version.ended_at.is_(None),
        version.trigger_product == LearningPair.trigger_product,
        version.offer_product == LearningPair.offer_product,
        version.unit_id.is_not_distinct_from(run.unit_id),
    )


def _from_learning():
    return exists().where(
        LearningRule.company_id == OfferRuleVersion.company_id, LearningRule.rule_id == OfferRuleVersion.rule_id
    )


async def _reviews(session: AsyncSession, company: uuid.UUID, run: uuid.UUID) -> dict[uuid.UUID, KnownReview]:
    """A decisão que vale em cada par desta análise."""
    rows = await session.execute(
        select(LearningReview, User.name)
        .distinct(LearningReview.pair_id)
        .join(LearningPair, LearningPair.id == LearningReview.pair_id)
        .outerjoin(User, User.id == LearningReview.created_by)
        .where(LearningReview.company_id == company, LearningPair.run_id == run)
        .order_by(LearningReview.pair_id, LearningReview.number.desc())
    )
    return {review.pair_id: KnownReview(review, author) for review, author in rows}


async def review(database: Database, identity: Identity, pair: uuid.UUID, seen: int, decision: Decision) -> None:
    """Escreve outra decisão sobre o par. O que já está em vigor só muda com uma publicação."""
    content = {
        "decisao": "accepted" if decision.accepted else "rejected",
        "titulo": decision.title,
        "compatibilidade": decision.compatibility,
        "evidencia": decision.evidence,
        "motivo": decision.reason,
        "estoque_minimo": str(decision.min_stock),
        "prioridade": decision.priority,
    }
    async with administering(database, identity, Action.LEARNING_REVIEWED, pair, Permission.CURATE) as operation:
        asked = text("SELECT review_learning_pair(:pair, :seen, CAST(:content AS jsonb))")
        values = {"pair": pair, "seen": seen, "content": json.dumps(content)}
        if await operation.session.scalar(asked, values) is None:
            raise TeamChanged(CHANGED)


def _publishable(review: LearningReview) -> bool:
    return review.decision == "accepted" and review.compatibility == Compatibility.CONFIRMED


async def read_bundle(database: Database, identity: Identity, run: uuid.UUID, shown: Sequence[uuid.UUID]) -> Bundle:
    """As decisões aceitas e confirmadas da análise, se são exatamente as que a tela mostrava."""
    async with company_transaction(database, identity) as operation:
        operation.access.require(Permission.CURATE)
        session, company = operation.session, identity.company_id
        row = await session.scalar(
            select(LearningRun).where(
                LearningRun.company_id == company, LearningRun.id == run, LearningRun.state == "done"
            )
        )
        if row is None:
            raise TeamChanged(CHANGED)
        ready = [one.row for one in (await _reviews(session, company, run)).values() if _publishable(one.row)]
        if {one.id for one in ready} != set(shown):
            raise TeamChanged(CHANGED)
        return await _bundle(operation, row, ready)


async def read_former(database: Database, identity: Identity, publication: uuid.UUID) -> Bundle:
    """As mesmas decisões de uma publicação que já terminou."""
    async with company_transaction(database, identity) as operation:
        operation.access.require(Permission.CURATE)
        session, company = operation.session, identity.company_id
        found = (
            await session.scalars(
                select(LearningReview)
                .join(LearningRule, LearningRule.review_id == LearningReview.id)
                .join(LearningPublication, LearningPublication.id == LearningRule.publication_id)
                .where(
                    LearningPublication.company_id == company,
                    LearningPublication.id == publication,
                    LearningPublication.ended_at.is_not(None),
                )
            )
        ).all()
        if not found:
            raise TeamChanged(CHANGED)
        run = await session.scalar(
            select(LearningRun)
            .join(LearningPair, LearningPair.run_id == LearningRun.id)
            .where(LearningPair.id == found[0].pair_id)
        )
        return await _bundle(operation, run, found, publication)


async def _bundle(
    operation: Operation, run: LearningRun, reviews: Sequence[LearningReview], restored: uuid.UUID | None = None
) -> Bundle:
    if not reviews:
        raise TeamRefused("Aceite ao menos um par, com a compatibilidade confirmada, antes de publicar.")
    if len(reviews) > MOST:
        raise TeamRefused(f"Uma publicação leva até {MOST} regras. Rejeite ou deixe sem confirmar as outras.")
    if run.generation != await _generation(operation.session, run.company_id):
        raise TeamRefused(OTHER_CONNECTION)
    pairs = await operation.session.scalars(
        select(LearningPair).where(LearningPair.id.in_([one.pair_id for one in reviews]))
    )
    known = {pair.id: pair for pair in pairs}
    for one in reviews:
        pair = known[one.pair_id]
        latest = await _latest(operation.session, run, pair)
        # Outra aprovação, com outra evidência ou outros limites, também supera. Só voltar a uma publicação, a pedido,
        # leva a decisão daquela época, e nunca contra uma recusa ou uma confirmação retirada.
        if not _publishable(latest) or (restored is None and latest.id != one.id):
            raise TeamRefused(
                f"A decisão mais nova sobre {pair.trigger_name} e {pair.offer_name} é outra, talvez em outra análise. "
                "Confira o par e decida de novo antes de publicar."
            )
    chosen = sorted((Chosen(one, known[one.pair_id]) for one in reviews), key=lambda one: one.pair.place)
    return Bundle(run.generation, run.unit_id, tuple(chosen), restored)


async def _latest(session: AsyncSession, run: LearningRun, pair: LearningPair) -> LearningReview:
    """A última palavra sobre os dois produtos. Outra análise escreve o mesmo par em outra linha."""
    return await session.scalar(
        select(LearningReview)
        .join(LearningPair, LearningPair.id == LearningReview.pair_id)
        .join(LearningRun, LearningRun.id == LearningPair.run_id)
        .where(
            LearningReview.company_id == run.company_id,
            LearningPair.trigger_product == pair.trigger_product,
            LearningPair.offer_product == pair.offer_product,
            LearningRun.unit_id.is_not_distinct_from(run.unit_id),
            LearningRun.connector == run.connector,
            LearningRun.generation == run.generation,
        )
        .order_by(LearningReview.created_at.desc(), LearningReview.id.desc())
        .limit(1)
    )


async def publish(
    database: Database, identity: Identity, seen: uuid.UUID | None, bundle: Bundle, products: dict[str, Product]
) -> uuid.UUID:
    """Troca a publicação em vigor por esta, de uma vez. `products` é o cadastro de agora, lido fora da transação.

    `seen` é a publicação que a tela mostrava em vigor. As regras desta entram no lugar das dela.
    """
    for code in bundle.products:
        if (product := products.get(code)) is None or product.active is False:
            raise ProductGone(code)
    subject = Subject(bundle.restored)
    current: Chosen | None = None
    try:
        async with administering(
            database, identity, Action.LEARNING_PUBLISHED, subject, Permission.CURATE, unit=bundle.unit
        ) as operation:
            session = operation.session
            if bundle.unit is not None:
                await open_unit(session, identity.company_id, bundle.unit)
            if not await session.scalar(select(func.end_learning_publication(seen))):
                raise TeamChanged(CHANGED)
            subject.id = made = await session.scalar(select(func.open_learning_publication(bundle.restored)))
            for current in bundle.chosen:
                await _add(session, made, bundle, current, products)
    except DatabaseFailure as exc:
        if exc.constraint == SAME_PAIR_RULE and current is not None:
            pair = current.pair
            raise TeamRefused(
                f"Já existe uma regra escrita à mão para {pair.trigger_name} e {pair.offer_name}. "
                "Rejeite este par ou arquive a regra. Nada foi publicado."
            ) from None
        raise
    return made


async def _add(
    session: AsyncSession, publication: uuid.UUID, bundle: Bundle, one: Chosen, products: dict[str, Product]
) -> None:
    review, pair = one.review, one.pair
    content = Content(
        title=review.title,
        trigger=products[pair.trigger_product],
        offer=products[pair.offer_product],
        unit=bundle.unit,
        compatibility=Compatibility(review.compatibility),
        evidence=review.evidence,
        note=None,
        min_stock=review.min_stock,
        priority=review.priority,
        starts_at=None,
        ends_at=None,
    )
    rule = await write_draft(session, bundle.generation, None, 0, content)
    if rule is None:
        raise TeamRefused(OTHER_CONNECTION)
    draft = await session.scalar(select(OfferRuleVersion.id).where(OfferRuleVersion.rule_id == rule))
    await put_in_force(session, rule, 1, draft)
    if not await session.scalar(select(func.add_learning_rule(publication, review.id, rule))):
        raise TeamChanged(CHANGED)


async def revert(database: Database, identity: Identity, seen: uuid.UUID) -> None:
    """Nenhuma regra aprendida em vigor. As escritas à mão ficam como estão. Vale com o recurso desligado."""
    async with administering(database, identity, Action.LEARNING_REVERTED, seen, Permission.CURATE) as operation:
        if not await operation.session.scalar(select(func.end_learning_publication(seen))):
            raise TeamChanged(CHANGED)
