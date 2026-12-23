"""O que é de uma empresa não aparece nem muda a partir de outra, conferido no PostgreSQL real."""

import asyncio
import unittest

from access_support import (
    ANA,
    AURORA,
    BRUNO,
    CARLA,
    DAVI,
    ELISA,
    FABIO,
    GABI,
    HUGO,
    PROTECTED,
    REPARO,
    A,
    AccessTestCase,
    B,
    identity,
    unit,
)
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import InvalidRequestError
from support import eventually

from app.access.context import available_companies, company_transaction
from app.access.permissions import AccessDenied, Permission, Role
from app.database.errors import DatabaseFailure
from app.database.models import Company, CompanyMembership, Unit, UnitMembership, User

CONTEXT = "SELECT current_setting('app.user_id', true), current_setting('app.company_id', true)"


class ReadTests(AccessTestCase):
    async def test_each_company_sees_only_its_own_records(self):
        expected = {A: ({ANA, BRUNO, CARLA, FABIO, HUGO}, 3), B: ({DAVI, ELISA, FABIO, GABI}, 2)}
        for actor, company in ((ANA, A), (DAVI, B)):
            people, units = expected[company]
            async with company_transaction(self.database, identity(actor, company)) as operation:
                session = operation.session
                with self.subTest(company=company):
                    self.assertEqual((await session.scalars(select(Company.id))).all(), [company])
                    self.assertEqual(set(await session.scalars(select(User.id))), people)
                    self.assertEqual((await session.scalars(select(Unit.company_id))).all(), [company] * units)
                    for model in (CompanyMembership, UnitMembership):
                        self.assertEqual(set(await session.scalars(select(model.company_id))), {company})

    async def test_without_a_company_there_is_nothing(self):
        async with self.database.transaction() as session:
            self.assertEqual(await self.visible(session), dict.fromkeys(PROTECTED, 0))
        # Só a empresa, sem dizer quem é a pessoa, também não basta.
        async with self.raw(None, A) as session:
            self.assertEqual(await self.visible(session), dict.fromkeys(PROTECTED, 0))

    async def test_known_identifier_of_another_company_is_not_found(self):
        async with company_transaction(self.database, identity(ANA)) as operation:
            for model, key in (
                (Company, B),
                (User, DAVI),
                (Unit, unit(REPARO, "Sul")),
                (CompanyMembership, (B, FABIO)),
                (UnitMembership, (unit(REPARO, "Sul"), FABIO)),
            ):
                with self.subTest(model=model.__name__):
                    self.assertIsNone(await operation.session.get(model, key))

    async def test_company_without_a_link_is_refused_by_code_and_by_the_database(self):
        for actor, company in ((ANA, B), (DAVI, A), (GABI, A)):
            with self.subTest(actor=actor), self.assertRaises(AccessDenied):
                async with company_transaction(self.database, identity(actor, company)):
                    self.fail("a operação não poderia começar")
            async with self.raw(actor, company) as session:
                self.assertEqual(await self.visible(session), dict.fromkeys(PROTECTED, 0))

    async def test_the_filter_cannot_be_turned_off(self):
        with self.assertRaises(DatabaseFailure) as caught:
            async with company_transaction(self.database, identity(ANA)) as operation:
                await operation.session.execute(text("SET LOCAL row_security = off"))
                await operation.session.execute(select(Unit))
        self.assertEqual(caught.exception.sqlstate, "42501")

    def test_no_table_is_left_out(self):
        """Uma tabela nova sem isolamento falha aqui, mesmo que ninguém se lembre dele."""
        open_tables = self.query(
            "SELECT relname FROM pg_class WHERE relnamespace = 'public'::regnamespace AND relkind IN ('r', 'p') "
            "AND NOT relrowsecurity AND relname <> ALL(%s)",
            ["alembic_version", "task_results"],  # sem dados de empresa, e fechadas para a API
        )
        self.assertEqual(open_tables, [])


class SeveralCompaniesTests(AccessTestCase):
    async def test_person_chooses_between_their_own_companies(self):
        names = [name for _, name in await available_companies(self.database, FABIO)]
        self.assertEqual(names, [REPARO, AURORA])
        self.assertEqual([row.id for row in await available_companies(self.database, ANA)], [A])

    async def test_before_choosing_only_the_person_is_visible(self):
        async with self.raw(FABIO, None) as session:
            self.assertEqual((await session.scalars(select(User.id))).all(), [FABIO])
            self.assertEqual(set(await session.scalars(select(CompanyMembership.user_id))), {FABIO})
            seen = await self.visible(session)
        self.assertEqual((seen["units"], seen["unit_memberships"], seen["audit_events"]), (0, 0, 0))

    async def test_role_and_units_belong_to_the_chosen_company(self):
        for company, role, units in (
            (A, Role.SELLER, {unit(AURORA, "Depósito")}),
            (B, Role.MANAGER, {unit(REPARO, "Sul")}),
        ):
            async with company_transaction(self.database, identity(FABIO, company)) as operation:
                self.assertEqual((operation.access.role, operation.access.units), (role, units))
                # O vínculo com a outra empresa não aparece enquanto ele está nesta.
                links = select(CompanyMembership.company_id).where(CompanyMembership.user_id == FABIO)
                self.assertEqual((await operation.session.scalars(links)).all(), [company])

    async def test_person_without_a_unit_reaches_none(self):
        async with company_transaction(self.database, identity(GABI, B)) as operation:
            self.assertEqual(operation.access.units, frozenset())
            self.assertFalse(operation.access.allows(Permission.VIEW_ORDERS, unit(REPARO, "Sul")))
            self.assertTrue(operation.access.allows(Permission.USE_CHAT))


class WriteTests(AccessTestCase):
    async def refused(self, actor, company, *statements) -> None:
        for statement in statements:
            with self.subTest(statement=str(statement)), self.assertRaises(DatabaseFailure) as caught:
                async with self.raw(actor, company) as session:
                    if hasattr(statement, "__table__"):
                        session.add(statement)
                        await session.flush()
                    else:
                        await session.execute(statement)
            self.assertEqual(caught.exception.sqlstate, "42501")

    async def test_owner_writes_in_the_own_company(self):
        async with company_transaction(self.database, identity(ANA)) as operation:
            created = Unit(company_id=A, name="Loja Nova")
            operation.session.add(created)
            await operation.session.flush()
            operation.session.add(UnitMembership(unit_id=created.id, user_id=BRUNO, company_id=A))
        self.assertEqual(self.value("SELECT count(*) FROM unit_memberships WHERE user_id = %s", BRUNO), 3)

    async def test_other_company_cannot_receive_records(self):
        newcomer = self.new_person("Iara")
        await self.refused(
            ANA,
            A,
            Unit(company_id=B, name="Invasora"),
            CompanyMembership(company_id=B, user_id=newcomer, role="seller"),
            UnitMembership(unit_id=unit(REPARO, "Centro"), user_id=ELISA, company_id=B),
        )
        for actor, company in ((None, None), (ANA, None), (ANA, B)):
            await self.refused(actor, company, Unit(company_id=A, name="Sem contexto"))

    async def test_changes_do_not_reach_the_other_company(self):
        """Sem WHERE de propósito: é o esquecimento contra o qual o banco protege."""
        async with self.raw(ANA, A) as session:
            result = await session.execute(update(Unit).values(name=Unit.name + " (alterada)"))
            self.assertEqual(result.rowcount, 3)
            result = await session.execute(update(Unit).where(Unit.company_id == B).values(name="Invadida"))
            self.assertEqual(result.rowcount, 0)
        self.assertEqual(
            self.value("SELECT count(*) FROM units WHERE name LIKE '%%alterada%%' AND company_id = %s", B), 0
        )

    async def test_only_administrators_change_the_organization(self):
        for actor in (HUGO, BRUNO, FABIO):  # nem o administrador cria unidades: isso é do proprietário
            await self.refused(actor, A, Unit(company_id=A, name="Não autorizada"))
        for actor in (BRUNO, FABIO):
            async with self.raw(actor, A) as session:
                changed = await session.execute(update(CompanyMembership).values(role="owner"))
                self.assertEqual(changed.rowcount, 0)
            await self.refused(actor, A, UnitMembership(unit_id=unit(AURORA, "Norte"), user_id=FABIO, company_id=A))

    async def test_administrator_reads_units_and_assigns_people_to_them(self):
        """Quem atua onde é gestão de pessoas; a unidade em si é só do proprietário."""
        async with company_transaction(self.database, identity(HUGO)) as operation:
            self.assertEqual(len((await operation.session.scalars(select(Unit.id))).all()), 3)
            self.assertTrue(operation.access.allows(Permission.VIEW_STOCK, unit(AURORA, "Norte")))
            missing = select(UnitMembership.unit_id).where(UnitMembership.user_id == FABIO)
            north = unit(AURORA, "Norte")
            self.assertNotIn(north, (await operation.session.scalars(missing)).all())
            operation.session.add(UnitMembership(unit_id=north, user_id=FABIO, company_id=A))  # vendedor
            await operation.session.flush()
            for person in (FABIO, BRUNO):  # vendedor e gerente
                leave = update(UnitMembership).where(UnitMembership.user_id == person, UnitMembership.unit_id == north)
                self.assertEqual((await operation.session.execute(leave.values(deactivated_at=func.now()))).rowcount, 1)

    async def test_administrator_does_not_change_units_or_peers(self):
        self.join(peer := self.new_person("Iara"), A, "admin")
        north = unit(AURORA, "Norte")
        await self.refused(
            HUGO,
            A,
            Unit(company_id=A, name="Loja do administrador"),
            *(UnitMembership(unit_id=north, user_id=person, company_id=A) for person in (ANA, HUGO, peer)),
            UnitMembership(unit_id=unit(REPARO, "Sul"), user_id=FABIO, company_id=B),
        )
        async with self.raw(HUGO, A) as session:
            for change in ({"name": "Outro nome"}, {"deactivated_at": func.now()}):
                self.assertEqual((await session.execute(update(Unit).values(**change))).rowcount, 0)
            for change in ({"role": "owner"}, {"can_view_costs": True}, {"can_curate": True}):
                own = update(CompanyMembership).where(CompanyMembership.user_id == HUGO)
                self.assertEqual((await session.execute(own.values(**change))).rowcount, 0)


class RevocationTests(AccessTestCase):
    async def denied(self, user, company) -> None:
        with self.assertRaises(AccessDenied):
            async with company_transaction(self.database, identity(user, company)):
                pass

    async def test_former_member_is_out(self):
        await self.denied(CARLA, A)
        self.assertEqual(await available_companies(self.database, CARLA), [])

    async def test_revocation_is_immediate_even_inside_a_transaction(self):
        async with company_transaction(self.database, identity(BRUNO)) as operation:
            self.assertEqual(len((await operation.session.scalars(select(Unit.id))).all()), 3)
            self.query("UPDATE company_memberships SET deactivated_at = now() WHERE user_id = %s", BRUNO)
            self.assertEqual((await operation.session.scalars(select(Unit.id))).all(), [])
        await self.denied(BRUNO, A)

    async def test_deactivated_person_unit_or_company(self):
        self.query("UPDATE units SET deactivated_at = now() WHERE id = %s", unit(REPARO, "Sul"))
        async with company_transaction(self.database, identity(FABIO, B)) as operation:
            self.assertEqual(operation.access.units, frozenset())
        self.query("UPDATE users SET deactivated_at = now() WHERE id = %s", FABIO)
        await self.denied(FABIO, B)
        self.query("UPDATE companies SET deactivated_at = now() WHERE id = %s", A)
        await self.denied(ANA, A)
        self.assertEqual(await available_companies(self.database, ANA), [])

    async def test_role_and_extra_permissions_change_in_the_next_operation(self):
        async def costs() -> bool:
            async with company_transaction(self.database, identity(BRUNO)) as operation:
                return operation.access.allows(Permission.VIEW_COSTS, unit(AURORA, "Norte"))

        self.assertFalse(await costs())
        change = update(CompanyMembership).where(CompanyMembership.user_id == BRUNO)
        async with company_transaction(self.database, identity(ANA)) as operation:
            await operation.session.execute(change.values(can_view_costs=True))
        self.assertTrue(await costs())
        async with company_transaction(self.database, identity(ANA)) as operation:
            await operation.session.execute(change.values(role="seller", can_view_costs=False))
        async with company_transaction(self.database, identity(BRUNO)) as operation:
            self.assertEqual((operation.access.role, operation.access.extras), (Role.SELLER, frozenset()))


class ConnectionReuseTests(AccessTestCase):
    """Uma só conexão no pool: tudo passa por ela, então qualquer sobra apareceria."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.single = self.open(pool_size=1)
        async with self.single.transaction() as session:
            self.pid = await session.scalar(text("SELECT pg_backend_pid()"))

    async def assert_clean(self, same_connection: bool = True) -> None:
        async with self.single.transaction() as session:
            if same_connection:
                self.assertEqual(await session.scalar(text("SELECT pg_backend_pid()")), self.pid)
            self.assertIn(tuple((await session.execute(text(CONTEXT))).one()), {("", ""), (None, None)})
            self.assertEqual(await self.visible(session), dict.fromkeys(PROTECTED, 0))

    async def test_after_commit_and_after_errors(self):
        async with company_transaction(self.single, identity(ANA)):
            pass
        await self.assert_clean()

        with self.assertRaisesRegex(ValueError, "no meio"):
            async with company_transaction(self.single, identity(ANA)):
                raise ValueError("no meio")
        await self.assert_clean()

        with self.assertRaises(DatabaseFailure):
            async with company_transaction(self.single, identity(ANA)) as operation:
                await operation.session.execute(text("SELECT * FROM inexistente"))
        await self.assert_clean()

        with self.assertRaises(AccessDenied):
            async with company_transaction(self.single, identity(ANA, B)):
                pass
        await self.assert_clean()

    async def test_after_an_explicit_rollback(self):
        async with company_transaction(self.single, identity(ANA)) as operation:
            await operation.session.rollback()
            # O bloco terminou antes: o que vier depois não herda a empresa.
            with self.assertRaises(InvalidRequestError):
                await self.visible(operation.session)
        await self.assert_clean()

    async def test_after_a_cancellation(self):
        async def interrupted() -> None:
            async with company_transaction(self.single, identity(ANA)) as operation:
                operation.session.add(Unit(company_id=A, name="Interrompida"))
                await operation.session.flush()
                await operation.session.execute(text("SELECT pg_sleep(30)"))

        request = asyncio.create_task(interrupted())
        sleeping = "SELECT count(*) FROM pg_stat_activity WHERE datname = %s AND wait_event = 'PgSleep'"
        await eventually(lambda: self.value(sleeping, self.name) == 1)
        request.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await request
        await self.assert_clean(same_connection=False)  # o driver pode trocar a conexão interrompida
        self.assertEqual(self.value("SELECT count(*) FROM units WHERE name = 'Interrompida'"), 0)

    async def test_companies_alternate_in_the_same_connection(self):
        for actor, company in ((ANA, A), (DAVI, B), (FABIO, A), (FABIO, B)):
            async with company_transaction(self.single, identity(actor, company)) as operation:
                self.assertEqual(await operation.session.scalar(text("SELECT pg_backend_pid()")), self.pid)
                self.assertEqual(set(await operation.session.scalars(select(Unit.company_id))), {company})

    async def test_simultaneous_requests_of_different_companies(self):
        database, inside = self.open(pool_size=4), {A: 0, B: 0}
        together = asyncio.Event()

        async def request(number: int) -> None:
            actor, company = ((ANA, A), (DAVI, B))[number % 2]
            async with company_transaction(database, identity(actor, company)) as operation:
                inside[company] += 1
                if all(inside.values()):
                    together.set()
                await asyncio.wait_for(together.wait(), 30)  # as duas empresas ficam abertas ao mesmo tempo
                operation.session.add(Unit(company_id=company, name=f"Loja {number}"))
                await operation.session.flush()
                self.assertEqual(set(await operation.session.scalars(select(Unit.company_id))), {company})
                inside[company] -= 1

        await asyncio.gather(*(request(number) for number in range(40)))
        created = "SELECT company_id, count(*) FROM units WHERE name LIKE %s GROUP BY 1"
        self.assertEqual(dict(self.query(created, "Loja %")), {A: 20, B: 20})


if __name__ == "__main__":
    unittest.main()
