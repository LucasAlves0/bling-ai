"""As versões das regras de uma empresa: rascunho, em vigor e antigas. Desenho em docs/RULES.md.

O banco decide quem publica, uma por vez, e não deixa uma versão publicada mudar. Voltar a uma regra antiga é copiar o
conteúdo dela para um rascunho e publicar de novo: a história só cresce.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime

from pydantic import ValidationError
from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import aliased
from sqlalchemy.sql import bindparam

from app.access.actions import Action
from app.access.audit import Subject
from app.access.context import Entrance, Identity, Operation, company_transaction, member_transaction
from app.access.permissions import AccessDenied, Permission
from app.access.team import TeamChanged, administering
from app.business_rules.policy import INITIAL, Policy
from app.database.engine import Database
from app.database.models import BusinessRules, User

CHANGED = "As regras mudaram depois que a página as carregou. Confira a situação atual e tente de novo."


class RulesUnreadable(Exception):
    """A versão gravada não é uma regra que este programa entenda. Usar outra no lugar mudaria os números calado."""

    def __init__(self) -> None:
        super().__init__("As regras gravadas desta empresa não são reconhecidas. Avise quem cuida do sistema.")


@dataclass(frozen=True)
class RulesVersion:
    """`number` 0 é a regra inicial do Teseu, que vale até a empresa publicar a própria."""

    policy: Policy
    number: int = 0
    id: uuid.UUID | None = None
    published_at: datetime | None = None
    ended_at: datetime | None = None
    published_by: str | None = None
    restored_from: int | None = None


@dataclass(frozen=True)
class Draft:
    id: uuid.UUID
    policy: Policy
    version: datetime  # muda a cada gravação
    edited_by: str | None
    restored_from: int | None


@dataclass(frozen=True)
class Overview:
    active: RulesVersion
    draft: Draft | None
    history: tuple[RulesVersion, ...]  # da mais nova para a mais antiga
    may_change: bool


def _policy(content: dict) -> Policy:
    try:
        return Policy.model_validate(content)
    except ValidationError:
        raise RulesUnreadable() from None


def _version(row: BusinessRules, author: str | None = None, source: int | None = None) -> RulesVersion:
    return RulesVersion(_policy(row.content), row.number, row.id, row.published_at, row.ended_at, author, source)


async def current_rules(database: Database, identity: Identity, enter: Entrance = member_transaction) -> RulesVersion:
    """A versão em vigor agora. Leia uma vez por consulta: um total usa uma regra só, do começo ao fim."""
    async with enter(database, identity) as session:
        row = await session.scalar(
            select(BusinessRules).where(
                BusinessRules.company_id == identity.company_id,
                BusinessRules.published_at.is_not(None),
                BusinessRules.ended_at.is_(None),
            )
        )
    return _version(row) if row else RulesVersion(INITIAL)


async def number_in_force(operation: Operation) -> int:
    """O número da regra em vigor, na transação de quem pergunta. Zero é a regra inicial do Teseu."""
    rules = BusinessRules
    found = await operation.session.scalar(
        select(rules.number).where(
            rules.company_id == operation.access.company_id, rules.published_at.is_not(None), rules.ended_at.is_(None)
        )
    )
    return found or 0


async def read_rules(database: Database, identity: Identity) -> Overview:
    rules, editor, publisher, source = BusinessRules, aliased(User), aliased(User), aliased(BusinessRules)
    async with company_transaction(database, identity) as operation:
        operation.access.require(Permission.VIEW_REVENUE)
        rows = await operation.session.execute(
            select(rules, editor.name, publisher.name, source.number)
            .outerjoin(editor, editor.id == rules.edited_by)
            .outerjoin(publisher, publisher.id == rules.published_by)
            .outerjoin(source, source.id == rules.restored_from)
            .where(rules.company_id == identity.company_id)
            .order_by(rules.number.desc())
        )
        active, draft, history = RulesVersion(INITIAL), None, []
        for row, edited_by, published_by, restored_from in rows:
            if row.published_at is None:
                draft = Draft(row.id, _policy(row.content), row.updated_at, edited_by, restored_from)
            elif row.ended_at is None:
                active = _version(row, published_by, restored_from)
            else:
                history.append(_version(row, published_by, restored_from))
        return Overview(active, draft, tuple(history), operation.access.allows(Permission.MANAGE_RULES))


async def read_draft(database: Database, identity: Identity) -> Draft:
    found = (await read_rules(database, identity)).draft
    if found is None:
        raise TeamChanged(CHANGED)
    return found


async def _save(
    operation: Operation, subject: Subject, seen: datetime | None, policy: Policy, source: uuid.UUID | None
):
    call = text("SELECT * FROM save_business_rules(:seen, :content, :source)").bindparams(
        bindparam("content", type_=JSONB)
    )
    values = {"seen": seen, "content": policy.model_dump(mode="json"), "source": source}
    outcome, subject.id = (await operation.session.execute(call, values)).one()
    if outcome == "unknown":
        raise AccessDenied()
    if outcome != "saved":
        raise TeamChanged(CHANGED)


async def save_draft(database: Database, identity: Identity, seen: datetime | None, policy: Policy) -> uuid.UUID:
    """Cria ou substitui o único rascunho. `seen` é a versão que a página mostrava."""
    subject = Subject()
    async with administering(database, identity, Action.RULES_SAVED, subject, Permission.MANAGE_RULES) as operation:
        await _save(operation, subject, seen, policy, None)
    return subject.id


async def restore(database: Database, identity: Identity, seen: datetime | None, version: uuid.UUID) -> uuid.UUID:
    """Copia uma versão publicada para o rascunho. Ela só volta a valer com outra publicação, e outro número."""
    subject = Subject()
    async with administering(database, identity, Action.RULES_SAVED, subject, Permission.MANAGE_RULES) as operation:
        content = await operation.session.scalar(
            select(BusinessRules.content).where(
                BusinessRules.company_id == identity.company_id,
                BusinessRules.id == version,
                BusinessRules.published_at.is_not(None),
            )
        )
        if content is None:
            raise AccessDenied()
        await _save(operation, subject, seen, _policy(content), version)
    return subject.id


async def discard(database: Database, identity: Identity, draft: uuid.UUID, seen: datetime) -> None:
    async with administering(database, identity, Action.RULES_DISCARDED, draft, Permission.MANAGE_RULES) as operation:
        if not await operation.session.scalar(select(func.discard_business_rules(draft, seen))):
            raise TeamChanged(CHANGED)


async def publish(
    database: Database, identity: Identity, draft: uuid.UUID, seen: datetime, active: uuid.UUID | None
) -> None:
    """Só depois de conferir o rascunho com as situações da conta: quem chama faz isso, porque depende do Bling."""
    async with administering(database, identity, Action.RULES_PUBLISHED, draft, Permission.MANAGE_RULES) as operation:
        if not await operation.session.scalar(select(func.publish_business_rules(draft, seen, active))):
            raise TeamChanged(CHANGED)
