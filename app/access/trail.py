"""Consulta da trilha administrativa de uma empresa.

Só `audit_events`. O que é da pessoa, como entrar e trocar a senha, fica em `account_events`, que quem administra
não lê. O banco repete as duas regras: a empresa atual e o perfil de quem pergunta.
"""

import uuid
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import Row, and_, func, select, tuple_
from sqlalchemy.orm import aliased

from app.access.actions import Action
from app.access.audit import Outcome
from app.access.context import Identity, company_transaction
from app.access.permissions import Permission
from app.database.engine import Database
from app.database.models import AuditEvent, Invitation, Unit, User

PAGE = 30


async def list_events(
    database: Database,
    identity: Identity,
    *,
    since: datetime | None = None,
    until: datetime | None = None,
    action: Action | None = None,
    outcome: Outcome | None = None,
    before: uuid.UUID | None = None,
) -> tuple[Sequence[Row], bool]:
    """As mais recentes primeiro, e se há mais. `before` é a última já vista: registros novos não repetem linhas."""
    event, actor, person = AuditEvent, aliased(User), aliased(User)
    # O alvo só tem nome se quem pergunta puder vê-lo. Um convite de um perfil acima do dele aparece sem e-mail.
    target = func.coalesce(person.name, Unit.name, Invitation.email)
    query = (
        select(
            event.id,
            event.occurred_at,
            event.action,
            event.outcome,
            event.correlation_id,
            actor.name.label("actor"),
            target.label("target"),
        )
        .outerjoin(actor, actor.id == event.actor_id)
        .outerjoin(person, and_(event.resource_type == "membership", person.id == event.resource_id))
        .outerjoin(Unit, and_(event.resource_type == "unit", Unit.id == event.resource_id))
        .outerjoin(
            Invitation,
            and_(event.resource_type.in_(("invitation", "activation")), Invitation.id == event.resource_id),
        )
        .where(event.company_id == identity.company_id)
        .order_by(event.occurred_at.desc(), event.id.desc())
        .limit(PAGE + 1)
    )
    if since is not None:
        query = query.where(event.occurred_at >= since)
    if until is not None:
        query = query.where(event.occurred_at < until)
    if action is not None:
        query = query.where(event.action == action.value)
    if outcome is not None:
        query = query.where(event.outcome == outcome.value)
    if before is not None:
        last = aliased(AuditEvent)
        seen = select(last.occurred_at, last.id).where(last.id == before, last.company_id == identity.company_id)
        query = query.where(tuple_(event.occurred_at, event.id) < seen.scalar_subquery())
    async with company_transaction(database, identity) as operation:
        operation.access.require(Permission.VIEW_AUDIT)
        rows = (await operation.session.execute(query)).all()
    return rows[:PAGE], len(rows) > PAGE
