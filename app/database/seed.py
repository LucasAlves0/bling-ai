"""Dados fictícios de demonstração: python -m app.database.seed

Sempre os mesmos registros, com os mesmos identificadores, então repetir não duplica nada e o
que alguém editou na demonstração é preservado. Recusa bancos com cadastros de verdade.

Usa o papel de migração: a API não cria empresas nem pessoas, e não enxergaria as de outra origem.
"""

import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.access.permissions import Role
from app.config import DatabaseConfigurationError, MigrationDatabase, require_database_settings
from app.database.engine import Database
from app.database.errors import DatabaseError, DatabaseFailure
from app.database.models import Company, CompanyMembership, Unit, UnitMembership, User
from app.runtime import run

_NAMESPACE = uuid.UUID("6f0a4c1e-5d0b-4c55-9a57-3b1f0f8f2a10")

# Empresa → unidades. ".example" é um domínio reservado: nenhum e-mail sai daqui.
_COMPANIES = {
    "Peças Aurora (fictícia)": ["Centro", "Norte", "Depósito"],
    "Casa do Reparo Exemplo (fictícia)": ["Centro", "Sul"],  # o mesmo nome de unidade em outra empresa
}
# Pessoa → (empresa, perfil, unidades) de cada vínculo. Cobre os casos que o acesso precisa separar.
_AURORA, _REPARO = _COMPANIES
_PEOPLE: dict[str, list[tuple[str, Role, list[str]]]] = {
    "Ana Exemplo": [(_AURORA, Role.OWNER, ["Centro", "Norte", "Depósito"])],
    "Bruno Exemplo": [(_AURORA, Role.MANAGER, ["Centro", "Norte"])],  # duas unidades
    "Carla Exemplo": [(_AURORA, Role.SELLER, ["Norte"])],
    "Davi Exemplo": [(_REPARO, Role.OWNER, ["Centro"])],
    "Elisa Exemplo": [(_REPARO, Role.SELLER, ["Sul"])],
    "Fábio Exemplo": [  # duas empresas, com perfis diferentes
        (_AURORA, Role.SELLER, ["Depósito"]),
        (_REPARO, Role.MANAGER, ["Sul"]),
    ],
    "Gabi Exemplo": [(_REPARO, Role.SELLER, [])],  # vinculada à empresa, ainda sem unidade
    "Hugo Exemplo": [(_AURORA, Role.ADMIN, [])],  # administra a empresa sem atuar em loja
}
_FORMER = "Carla Exemplo"  # saiu: continua no histórico, desativada
_LEFT_AT = datetime(2026, 12, 1, 12, tzinfo=UTC)


class SeedRefused(Exception):
    """O banco não parece ser de demonstração."""


def demo_id(*parts: str) -> uuid.UUID:
    return uuid.uuid5(_NAMESPACE, "/".join(parts))


def _email(person: str) -> str:
    return person.split()[0].lower().replace("á", "a") + "@demo.example"


async def seed(session: AsyncSession) -> int:
    """Quantidade de registros criados; zero na segunda vez."""
    known = {demo_id("empresa", name) for name in _COMPANIES} | {demo_id("pessoa", name) for name in _PEOPLE}
    found = set(await session.scalars(select(Company.id))) | set(await session.scalars(select(User.id)))
    if found - known:
        raise SeedRefused("Há empresas ou pessoas que não são da demonstração. Nada foi criado.")

    rows: list[tuple[type[Company | Unit | User | CompanyMembership | UnitMembership], dict]] = []
    for company, units in _COMPANIES.items():
        rows.append((Company, {"id": demo_id("empresa", company), "name": company}))
        rows += [
            (Unit, {"id": demo_id("unidade", company, u), "company_id": demo_id("empresa", company), "name": u})
            for u in units
        ]
    for person, links in _PEOPLE.items():
        user, left = demo_id("pessoa", person), _LEFT_AT if person == _FORMER else None
        rows.append((User, {"id": user, "email": _email(person), "name": person, "deactivated_at": left}))
        for company, role, units in links:
            link = {"company_id": demo_id("empresa", company), "user_id": user, "deactivated_at": left}
            rows.append((CompanyMembership, {**link, "role": role.value}))
            rows += [(UnitMembership, {**link, "unit_id": demo_id("unidade", company, unit)}) for unit in units]

    created = 0
    for model, values in rows:
        statement = insert(model).values(**values).on_conflict_do_nothing().returning(model.created_at)
        created += await session.scalar(statement) is not None
    return created


async def _main() -> None:
    settings = require_database_settings(MigrationDatabase)
    if not settings.is_local:
        # O endereço também conta: esquecer APP_ENV em um servidor não pode liberar o comando.
        raise SeedRefused("Dados de demonstração só são criados em um banco local, nunca em produção.")
    database = Database(settings)
    try:
        async with database.transaction() as session:
            created = await seed(session)
    except DatabaseFailure as exc:
        if exc.needs_setup:
            raise SeedRefused("Faltam tabelas ou permissões. Execute: python -m alembic upgrade head") from None
        raise
    finally:
        await database.close()
    print(f"{created} registros fictícios criados." if created else "Os dados de demonstração já existiam.")


def main() -> None:
    try:
        run(_main())
    except (DatabaseConfigurationError, DatabaseError, SeedRefused) as exc:
        raise SystemExit(str(exc)) from None


if __name__ == "__main__":
    main()
