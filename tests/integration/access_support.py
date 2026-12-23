"""Duas empresas fictícias com pessoas de todos os perfis, para os testes de acesso.

    Peças Aurora: Ana (proprietária), Hugo (administrador), Bruno (gerente), Fábio e Carla (vendedores)
    Casa do Reparo: Davi (proprietário), Fábio (gerente), Elisa e Gabi (vendedoras; Gabi, sem unidade)

Carla foi desligada. Fábio está nas duas empresas, com perfis diferentes.
"""

import uuid
from contextlib import asynccontextmanager

from sqlalchemy import text
from support import DatabaseTestCase

from app.access.context import Identity
from app.config import ApiDatabase, MigrationDatabase
from app.database.seed import demo_id, seed

AURORA, REPARO = "Peças Aurora (fictícia)", "Casa do Reparo Exemplo (fictícia)"
A, B = demo_id("empresa", AURORA), demo_id("empresa", REPARO)
ANA, BRUNO, CARLA, DAVI, ELISA, FABIO, GABI, HUGO = (
    demo_id("pessoa", f"{name} Exemplo") for name in ("Ana", "Bruno", "Carla", "Davi", "Elisa", "Fábio", "Gabi", "Hugo")
)
PROTECTED = (
    "companies",
    "users",
    "units",
    "company_memberships",
    "unit_memberships",
    "audit_events",
    "invitations",
    "invitation_units",
)


def unit(company: str, name: str) -> uuid.UUID:
    return demo_id("unidade", company, name)


class AccessTestCase(DatabaseTestCase):
    async def asyncSetUp(self) -> None:
        async with self.open(MigrationDatabase).transaction() as session:
            await seed(session)
        self.database = self.open(ApiDatabase)

    @asynccontextmanager
    async def raw(self, user: uuid.UUID | None, company: uuid.UUID | None, database=None):
        """A API com um contexto qualquer e sem nenhuma conferência no código: só o banco protege."""
        async with (database or self.database).transaction() as session:
            for name, value in (("app.user_id", user), ("app.company_id", company)):
                await session.execute(
                    text("SELECT set_config(:name, :value, true)"), {"name": name, "value": str(value or "")}
                )
            yield session

    async def visible(self, session) -> dict[str, int]:
        return {t: await session.scalar(text(f"SELECT count(*) FROM {t}")) for t in PROTECTED}  # noqa: S608

    def new_person(self, name: str) -> uuid.UUID:
        return self.value(
            "INSERT INTO users (name, email) VALUES (%s, %s) RETURNING id", name, f"{name.lower()}@demo.example"
        )

    def join(self, user: uuid.UUID, company: uuid.UUID, role: str) -> None:
        self.query(
            "INSERT INTO company_memberships (company_id, user_id, role) VALUES (%s, %s, %s)", company, user, role
        )


def identity(user: uuid.UUID, company: uuid.UUID = A) -> Identity:
    return Identity(user, company)
