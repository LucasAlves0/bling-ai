"""As regras "quem leva X pode precisar de Y" de uma empresa: rascunho, versão em vigor, pausa e história.

O banco decide quem muda, uma mudança por vez, e não deixa uma versão publicada mudar. Os produtos são conferidos no
Bling antes de cada gravação e de cada publicação: uma regra nunca aponta para um código que ninguém encontrou.
"""

import json
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from sqlalchemy import Exists, Row, Select, exists, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.access.actions import Action
from app.access.audit import Subject
from app.access.context import Entrance, Identity, company_transaction
from app.access.permissions import AccessDenied, Permission
from app.access.team import TeamChanged, TeamRefused, administering
from app.bling_mcp import BlingReading
from app.database.engine import Database
from app.database.errors import DatabaseFailure
from app.database.models import BlingConnection, LearningRule, OfferRule, OfferRuleVersion, Unit, User
from app.integrations.codes import Connector
from app.offers.engine import Compatibility, Rule
from app.products.source import Product, ProductSource, SearchBy
from app.sales_service import bling_errors

LIMIT = 200
CHANGED = "A regra mudou depois que a página a carregou. Confira a situação atual e tente de novo."
_REFUSED = {
    "not_confirmed": "Só uma regra com a compatibilidade confirmada pode ser publicada.",
    "over": "O fim da vigência já passou.",
    "old_connection": "A empresa conectou de novo ao Bling. Escolha os produtos outra vez.",
    "closed_unit": "A unidade desta regra foi desativada.",
}
LEARNED = "Esta regra nasceu de uma análise das vendas. Mude a decisão em Aprendizado e publique de novo."
SAME_PAIR_RULE = "uq_offer_rule_versions_pair"
_SAME_PAIR = "Já existe uma regra publicada com os mesmos produtos na mesma unidade."


@dataclass(frozen=True)
class Content:
    """O que a pessoa escreve. Os produtos vêm conferidos, com o nome e o código de agora."""

    title: str
    trigger: Product
    offer: Product
    unit: uuid.UUID | None
    compatibility: Compatibility
    evidence: str | None
    note: str | None
    min_stock: Decimal
    priority: int
    starts_at: datetime | None
    ends_at: datetime | None


@dataclass(frozen=True)
class Saved:
    """Uma versão, como a tela a mostra."""

    row: OfferRuleVersion
    unit: str | None
    author: str | None
    publisher: str | None
    holds: bool


@dataclass(frozen=True)
class KnownRule:
    id: uuid.UUID
    revision: int
    paused_at: datetime | None
    current: Saved | None
    draft: Saved | None
    learned: bool = False  # nasceu de uma análise das vendas (app/learning), e só muda por lá


def as_rule(version: OfferRuleVersion, *, paused: bool, holds: bool) -> Rule:
    return Rule(
        id=version.id,
        rule=version.rule_id,
        title=version.title,
        trigger=version.trigger_product,
        offer=version.offer_product,
        unit=version.unit_id,
        compatibility=Compatibility(version.compatibility),
        min_stock=version.min_stock,
        priority=version.priority,
        starts_at=version.starts_at,
        ends_at=version.ends_at,
        paused=paused,
        holds=holds,
    )


def _holds(version: OfferRuleVersion, connection: BlingConnection | None) -> bool:
    """A mesma regra de `bling_link_holds`, no banco."""
    if connection is None or connection.status != "active":
        return False
    same_account = version.account_id is not None and version.account_id == connection.account_id
    return version.generation == connection.generation or same_account


async def _connections(session: AsyncSession, company: uuid.UUID) -> dict[str, BlingConnection]:
    found = await session.scalars(select(BlingConnection).where(BlingConnection.company_id == company))
    return {connection.connector: connection for connection in found}


def _learned() -> Exists:
    return exists().where(LearningRule.company_id == OfferRule.company_id, LearningRule.rule_id == OfferRule.id)


async def published_rules(
    database: Database, identity: Identity, enter: Entrance, *, learned: bool = False
) -> list[Rule]:
    """As versões em vigor, para decidir. As pausadas e as de outra conexão vêm junto, com o motivo de não valerem.

    `learned` é a chave do servidor. Sem ela, as que nasceram de uma análise são como se não existissem.
    """
    async with enter(database, identity) as session:
        connections = await _connections(session, identity.company_id)
        rows = await session.execute(
            select(OfferRuleVersion, OfferRule.paused_at)
            .join(OfferRule, OfferRule.id == OfferRuleVersion.rule_id)
            .where(
                OfferRuleVersion.company_id == identity.company_id,
                OfferRuleVersion.published_at.is_not(None),
                OfferRuleVersion.ended_at.is_(None),
                *(() if learned else (~_learned(),)),
            )
        )
        return [
            as_rule(version, paused=paused is not None, holds=_holds(version, connections.get(version.connector)))
            for version, paused in rows
        ]


def _versions() -> Select:
    author, publisher = aliased(User), aliased(User)
    return (
        select(OfferRuleVersion, Unit.name, author.name, publisher.name)
        .outerjoin(Unit, Unit.id == OfferRuleVersion.unit_id)
        .outerjoin(author, author.id == OfferRuleVersion.created_by)
        .outerjoin(publisher, publisher.id == OfferRuleVersion.published_by)
    )


async def _saved(session: AsyncSession, company: uuid.UUID, rows: Iterable[Row]) -> list[Saved]:
    connections = await _connections(session, company)
    return [Saved(row[0], row[1], row[2], row[3], _holds(row[0], connections.get(row[0].connector))) for row in rows]


async def read_rules(database: Database, identity: Identity) -> list[KnownRule]:
    """As regras da empresa, sem as arquivadas. As mais novas primeiro."""
    async with company_transaction(database, identity) as operation:
        operation.access.require(Permission.CURATE)
        session, company = operation.session, identity.company_id
        rules = (
            await session.scalars(
                select(OfferRule)
                .where(OfferRule.company_id == company, OfferRule.archived_at.is_(None))
                .order_by(OfferRule.id.desc())
                .limit(LIMIT)
            )
        ).all()
        open_ones = _versions().where(
            OfferRuleVersion.company_id == company,
            OfferRuleVersion.rule_id.in_([rule.id for rule in rules]),
            OfferRuleVersion.ended_at.is_(None),
        )
        found = await _saved(session, company, await session.execute(open_ones))
        learned = set(await session.scalars(select(LearningRule.rule_id).where(LearningRule.company_id == company)))
    known = {(one.row.rule_id, one.row.published_at is not None): one for one in found}
    return [
        KnownRule(
            rule.id,
            rule.revision,
            rule.paused_at,
            known.get((rule.id, True)),
            known.get((rule.id, False)),
            rule.id in learned,
        )
        for rule in rules
    ]


async def read_history(database: Database, identity: Identity, rule: uuid.UUID) -> list[Saved]:
    """Todas as versões publicadas de uma regra, da mais nova para a mais antiga."""
    async with company_transaction(database, identity) as operation:
        operation.access.require(Permission.CURATE)
        published = _versions().where(
            OfferRuleVersion.company_id == identity.company_id,
            OfferRuleVersion.rule_id == rule,
            OfferRuleVersion.published_at.is_not(None),
        )
        rows = await operation.session.execute(published.order_by(OfferRuleVersion.number.desc()).limit(LIMIT))
        return await _saved(operation.session, identity.company_id, rows)


class ProductGone(TeamRefused):
    def __init__(self, code: str) -> None:
        super().__init__(f"O produto {code} não foi encontrado no Bling, ou está inativo. Escolha outro.")


async def find_product(bling: BlingReading, source: ProductSource, code: str) -> Product:
    """O produto com este ID, exatamente. Um parecido, um repetido ou um inativo não servem."""
    with bling_errors("A consulta de produtos"):
        page = await source.search(bling, SearchBy.ID, code, 1, 20)
    same = [product for product in page.products if product.id == code]
    if len(same) != 1 or same[0].active is False:
        raise ProductGone(code)
    return same[0]


async def write_draft(
    session: AsyncSession, generation: int, rule: uuid.UUID | None, revision: int, content: Content
) -> uuid.UUID | None:
    """Na transação de quem chama, que já conferiu a permissão. None: a regra ou a conexão mudou."""
    values = {
        "conector": Connector.BLING_MCP.value,
        "titulo": content.title,
        "unidade": content.unit and str(content.unit),
        "compatibilidade": content.compatibility,
        "evidencia": content.evidence,
        "observacao": content.note,
        "estoque_minimo": str(content.min_stock),
        "prioridade": content.priority,
        "inicio": content.starts_at and content.starts_at.isoformat(),
        "fim": content.ends_at and content.ends_at.isoformat(),
    }
    for letter, product in (("x", content.trigger), ("y", content.offer)):
        values |= {
            f"produto_{letter}": product.id,
            f"codigo_{letter}": product.code and product.code[:64],
            f"nome_{letter}": product.description[:200],
        }
    return await session.scalar(
        text("SELECT save_offer_draft(:rule, :revision, :generation, CAST(:content AS jsonb))"),
        {"rule": rule, "revision": revision, "generation": generation, "content": json.dumps(values)},
    )


async def put_in_force(session: AsyncSession, rule: uuid.UUID, revision: int, draft: uuid.UUID) -> None:
    outcome = await session.scalar(select(func.publish_offer_rule(rule, revision, draft)))
    if outcome in _REFUSED:
        raise TeamRefused(_REFUSED[outcome])
    if outcome != "published":
        raise TeamChanged(CHANGED)


async def save_draft(
    database: Database,
    identity: Identity,
    generation: int,
    rule: uuid.UUID | None,
    revision: int,
    content: Content,
) -> uuid.UUID:
    """Cria a regra ou troca o rascunho dela. `generation` é a da conexão em que os produtos foram encontrados."""
    subject = Subject(rule)
    async with administering(
        database, identity, Action.OFFER_RULE_SAVED, subject, Permission.CURATE, unit=content.unit
    ) as operation:
        if content.unit is not None:
            await open_unit(operation.session, identity.company_id, content.unit)
        if rule is not None and await operation.session.get(LearningRule, rule) is not None:
            raise TeamRefused(LEARNED)
        subject.id = await write_draft(operation.session, generation, rule, revision, content)
        if subject.id is None:
            subject.id = rule
            raise TeamChanged(CHANGED)
    return subject.id


async def open_unit(session: AsyncSession, company: uuid.UUID, unit: uuid.UUID) -> None:
    open_unit = select(Unit.id).where(Unit.company_id == company, Unit.id == unit, Unit.deactivated_at.is_(None))
    if await session.scalar(open_unit) is None:
        raise AccessDenied()


async def read_draft(database: Database, identity: Identity, rule: uuid.UUID, revision: int) -> OfferRuleVersion:
    async with company_transaction(database, identity) as operation:
        operation.access.require(Permission.CURATE)
        found = await operation.session.scalar(
            select(OfferRuleVersion)
            .join(OfferRule, OfferRule.id == OfferRuleVersion.rule_id)
            .where(
                OfferRuleVersion.company_id == identity.company_id,
                OfferRuleVersion.rule_id == rule,
                OfferRuleVersion.published_at.is_(None),
                OfferRule.revision == revision,
            )
        )
    if found is None:
        raise TeamChanged(CHANGED)
    return found


async def publish(database: Database, identity: Identity, rule: uuid.UUID, revision: int, draft: uuid.UUID) -> None:
    """Só depois de conferir os dois produtos no Bling: quem chama faz isso, fora da transação."""
    try:
        async with administering(database, identity, Action.OFFER_RULE_PUBLISHED, rule, Permission.CURATE) as operation:
            await put_in_force(operation.session, rule, revision, draft)
    except DatabaseFailure as exc:
        if exc.constraint == SAME_PAIR_RULE:
            raise TeamRefused(_SAME_PAIR) from None
        if exc.constraint == "ck_offer_rule_versions_published_with_evidence":
            raise TeamRefused("Escreva a evidência da compatibilidade antes de publicar.") from None
        raise


async def pause(database: Database, identity: Identity, rule: uuid.UUID, revision: int, paused: bool) -> None:
    action = Action.OFFER_RULE_PAUSED if paused else Action.OFFER_RULE_RESUMED
    async with administering(database, identity, action, rule, Permission.CURATE) as operation:
        if not await operation.session.scalar(select(func.pause_offer_rule(rule, revision, paused))):
            raise TeamChanged(CHANGED)


async def archive(database: Database, identity: Identity, rule: uuid.UUID, revision: int) -> None:
    """A regra deixa de valer e sai da tela. As versões publicadas ficam: sugestões antigas apontam para elas."""
    async with administering(database, identity, Action.OFFER_RULE_ARCHIVED, rule, Permission.CURATE) as operation:
        if not await operation.session.scalar(select(func.archive_offer_rule(rule, revision))):
            raise TeamChanged(CHANGED)
