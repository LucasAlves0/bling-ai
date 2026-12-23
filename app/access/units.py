"""Criação de unidades. As telas de gestão são da entrega 4.4."""

import uuid

from app.access.actions import Action
from app.access.audit import audited
from app.access.context import Identity
from app.access.permissions import Permission
from app.database.engine import Database
from app.database.errors import DatabaseFailure
from app.database.models import Unit


class UnitRefused(Exception):
    """Diz o que corrigir."""


async def create_unit(database: Database, identity: Identity, name: str) -> uuid.UUID:
    unit_id, name = uuid.uuid4(), name.strip()
    if not 0 < len(name) <= 120 or not name.isprintable():
        raise UnitRefused("O nome da unidade precisa ter de 1 a 120 caracteres.")
    try:
        async with audited(database, identity, Action.UNIT_CREATED, unit_id) as operation:
            operation.access.require(Permission.MANAGE_UNITS)
            operation.session.add(Unit(id=unit_id, company_id=identity.company_id, name=name))
    except DatabaseFailure as exc:
        if exc.constraint == "uq_units_company_id_lower_name":
            raise UnitRefused("Já existe uma unidade com esse nome nesta empresa.") from None
        raise
    return unit_id
