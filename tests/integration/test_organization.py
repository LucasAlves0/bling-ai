"""Regras de empresas, unidades, usuários e vínculos, conferidas no próprio banco."""

import unittest

from psycopg.errors import RestrictViolation
from sqlalchemy import select, update
from support import DatabaseTestCase

from app.config import MigrationDatabase
from app.database.errors import DatabaseFailure
from app.database.models import Company, CompanyMembership, Unit, UnitMembership, User
from app.database.seed import SeedRefused, demo_id, seed

AURORA, REPARO = "Peças Aurora (fictícia)", "Casa do Reparo Exemplo (fictícia)"


class SeededTestCase(DatabaseTestCase):
    async def asyncSetUp(self) -> None:
        self.database = self.open(MigrationDatabase)
        async with self.database.transaction() as session:
            self.created = await seed(session)

    async def rejected(self, constraint: str, *records, statement=None) -> None:
        with self.assertRaises(DatabaseFailure) as caught:
            async with self.database.transaction() as session:
                session.add_all(records)
                await session.flush()
                if statement is not None:
                    await session.execute(statement)
        self.assertEqual(caught.exception.constraint, constraint)


class IntegrityTests(SeededTestCase):
    async def test_unit_name_is_unique_only_inside_the_company(self):
        await self.rejected(
            "uq_units_company_id_lower_name", Unit(company_id=demo_id("empresa", AURORA), name="CENTRO")
        )
        self.assertEqual(self.value("SELECT count(*) FROM units WHERE name = 'Centro'"), 2)

    async def test_email_is_unique_and_normalized(self):
        await self.rejected("uq_users_email", User(name="Outra Ana", email="ana@demo.example"))
        for email in ("ANA@demo.example", " ana@demo.example", "sem-arroba", "@demo.example"):
            with self.subTest(email=email):
                await self.rejected("ck_users_email_normalized", User(name="Ana", email=email))

    async def test_names_are_required(self):
        await self.rejected("ck_companies_name_filled", Company(name="  "))
        await self.rejected("ck_users_name_filled", User(name="", email="vazio@demo.example"))
        await self.rejected("ck_units_name_filled", Unit(company_id=demo_id("empresa", AURORA), name=" "))

    async def test_person_cannot_join_a_unit_of_another_company(self):
        ana, other_unit = demo_id("pessoa", "Ana Exemplo"), demo_id("unidade", REPARO, "Sul")
        # Declarando a empresa da pessoa, a unidade não confere; declarando a da unidade, a pessoa não confere.
        for company, constraint in (
            (AURORA, "fk_unit_memberships_units"),
            (REPARO, "fk_unit_memberships_company_memberships"),
        ):
            with self.subTest(company=company):
                link = UnitMembership(unit_id=other_unit, user_id=ana, company_id=demo_id("empresa", company))
                await self.rejected(constraint, link)

    async def test_unit_with_people_cannot_move_to_another_company(self):
        move = update(Unit).where(Unit.id == demo_id("unidade", AURORA, "Norte"))
        await self.rejected("fk_unit_memberships_units", statement=move.values(company_id=demo_id("empresa", REPARO)))

    async def test_records_in_use_cannot_be_deleted(self):
        for table in ("companies", "users", "units", "company_memberships"):
            with self.subTest(table=table), self.assertRaises(RestrictViolation):
                self.query(f"DELETE FROM {table}")  # noqa: S608

    async def test_person_can_work_in_two_units_and_two_companies(self):
        async with self.database.transaction() as session:
            units = select(UnitMembership.unit_id).where(UnitMembership.user_id == demo_id("pessoa", "Bruno Exemplo"))
            self.assertEqual(len((await session.scalars(units)).all()), 2)
            fabio = CompanyMembership.user_id == demo_id("pessoa", "Fábio Exemplo")
            companies = set(await session.scalars(select(CompanyMembership.company_id).where(fabio)))
        self.assertEqual(companies, {demo_id("empresa", AURORA), demo_id("empresa", REPARO)})

    async def test_deactivation_keeps_the_record_and_updates_the_date(self):
        async with self.database.transaction() as session:
            company = await session.get(Company, demo_id("empresa", AURORA))
            before = company.updated_at
            company.name = "Peças Aurora 2 (fictícia)"
        self.assertGreater(self.value("SELECT max(updated_at) FROM companies"), before)
        self.assertEqual(self.value("SELECT count(*) FROM users WHERE deactivated_at IS NOT NULL"), 1)


class SeedTests(SeededTestCase):
    async def test_repeating_creates_nothing_and_keeps_edits(self):
        self.assertEqual(self.created, 34)
        self.query("UPDATE users SET name = 'Ana Editada' WHERE email = 'ana@demo.example'")
        async with self.database.transaction() as session:
            self.assertEqual(await seed(session), 0)
        self.assertEqual(self.value("SELECT name FROM users WHERE email = 'ana@demo.example'"), "Ana Editada")

    async def test_database_with_other_records_is_refused(self):
        for statement in (
            "INSERT INTO companies (name) VALUES ('Outra empresa')",
            "INSERT INTO users (name, email) VALUES ('Outra', 'outra@demo.example')",
        ):
            self.query(statement)
            with self.subTest(statement=statement), self.assertRaises(SeedRefused):
                async with self.database.transaction() as session:
                    await seed(session)
            self.query("DELETE FROM companies WHERE name = 'Outra empresa'")


if __name__ == "__main__":
    unittest.main()
