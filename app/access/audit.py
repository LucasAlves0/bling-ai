"""Registro das ações administrativas: quem fez o quê, em qual empresa e com qual resultado.

Só identificadores e ações de um catálogo fechado (app/access/actions.py).
Não há onde escrever uma senha, um token ou um nome de pessoa.
"""

import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from enum import StrEnum

from sqlalchemy import insert

from app.access.actions import Action, require_known
from app.access.context import Identity, Operation, company_transaction
from app.access.permissions import AccessDenied
from app.database.engine import Database
from app.database.errors import DatabaseError
from app.database.models import AuditEvent

logger = logging.getLogger("app.access")


class Outcome(StrEnum):
    SUCCEEDED = "succeeded"
    DENIED = "denied"
    FAILED = "failed"


@dataclass
class Subject:
    """O registro de que a ação trata, quando só o banco sabe qual é. Quem age o preenche antes de terminar."""

    id: uuid.UUID | None = None


async def record(
    operation: Operation,
    action: Action,
    resource_id: uuid.UUID | None = None,
    *,
    unit_id: uuid.UUID | None = None,
    outcome: Outcome = Outcome.SUCCEEDED,
) -> None:
    """Na transação da própria ação: ou as duas ficam gravadas, ou nenhuma."""
    require_known(action)
    # Sem pedir a linha de volta (`inline`): quem não pode ler a trilha ainda precisa registrar nela.
    statement = insert(AuditEvent).inline()
    await operation.session.execute(
        statement.values(
            company_id=operation.access.company_id,
            actor_id=operation.access.user_id,
            unit_id=unit_id,
            action=action.value,
            resource_type=action.resource.value,
            resource_id=resource_id,
            outcome=outcome.value,
            correlation_id=operation.correlation_id,
        )
    )


@asynccontextmanager
async def audited(
    database: Database,
    identity: Identity,
    action: Action,
    resource: uuid.UUID | Subject | None = None,
    *,
    unit_id: uuid.UUID | None = None,
) -> AsyncIterator[Operation]:
    """Uma operação administrativa com o resultado registrado, qualquer que seja ele.

    A recusa e a falha desfazem a transação, então são registradas em outra. Um cancelamento também
    desfaz tudo, mas não deixa registro: não há resultado a contar.
    """
    require_known(action)  # antes de tudo, porque a ação vai para o log
    subject = resource if isinstance(resource, Subject) else Subject(resource)
    try:
        async with company_transaction(database, identity) as operation:
            yield operation
            await record(operation, action, subject.id, unit_id=unit_id)
    except Exception as exc:
        outcome = Outcome.DENIED if isinstance(exc, AccessDenied) else Outcome.FAILED
        logger.warning("Operação %s: %s correlacao=%s", outcome, action, identity.correlation_id)
        try:
            async with company_transaction(database, identity.settling()) as operation:
                # Sem a unidade: em uma recusa ela pode ser de outra empresa, e o banco não aceitaria nem o registro.
                await record(operation, action, subject.id, outcome=outcome)
        except (AccessDenied, DatabaseError):
            # Quem não tem vínculo ativo não grava na empresa, e o banco pode ter caído: resta o log acima.
            logger.warning("Resultado sem registro na trilha: correlacao=%s", identity.correlation_id)
        raise
