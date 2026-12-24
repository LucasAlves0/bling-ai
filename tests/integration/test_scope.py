"""O alcance por unidade no banco de verdade, com um recurso que só existe aqui.

Os pedidos do Bling ainda não dizem a unidade, e o estoque chega em outra entrega. Esta tabela imita os dois: tem
empresa, unidade, quantidade e custo. Assim a regra é provada nos dois sentidos: o que aparece e o que não aparece.
"""

import unittest

from access_support import ANA, AURORA, BRUNO, DAVI, FABIO, GABI, HUGO, REPARO, A, AccessTestCase, B, identity, unit
from invitation_support import SETTINGS
from session_support import SessionTestCase
from sqlalchemy import column, func, select, table

from app.access.context import company_transaction, within_reach
from app.access.permissions import AccessDenied, Permission
from app.access.sessions import current_access

ITEMS = table("synthetic_items", *(column(name) for name in ("id", "company_id", "unit_id", "quantity", "cost")))
STOCK, COSTS = Permission.VIEW_STOCK, Permission.VIEW_COSTS


class ScopeTests(AccessTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.query(
            "CREATE TABLE synthetic_items (id integer PRIMARY KEY, company_id uuid NOT NULL, unit_id uuid NOT NULL, "
            "quantity integer NOT NULL, cost numeric NOT NULL); GRANT SELECT ON synthetic_items TO bling_ai_api"
        )
        self.addCleanup(self.query, "DROP TABLE synthetic_items")
        self.units = {
            company: [row[0] for row in self.query("SELECT id FROM units WHERE company_id = %s ORDER BY name", company)]
            for company in (A, B)
        }
        number = 0
        for company, units in self.units.items():
            for weight, place in enumerate(units, start=1):
                for _ in range(3):
                    number += 1
                    self.query(
                        "INSERT INTO synthetic_items VALUES (%s, %s, %s, %s, 10)", number, company, place, weight
                    )

    def own_units(self, person, company) -> set:
        rows = self.query(
            "SELECT m.unit_id FROM unit_memberships m JOIN units u ON u.id = m.unit_id WHERE m.user_id = %s "
            "AND m.company_id = %s AND m.deactivated_at IS NULL AND u.deactivated_at IS NULL",
            person,
            company,
        )
        return {row[0] for row in rows}

    async def seen(self, person, company, permission=STOCK, limit=None) -> list:
        async with company_transaction(self.database, identity(person, company)) as operation:
            allowed = within_reach(operation.access, permission, ITEMS.c.unit_id)
            rows = await operation.session.execute(
                select(ITEMS).where(ITEMS.c.company_id == company, allowed).order_by(ITEMS.c.id).limit(limit)
            )
            return rows.all()

    async def test_each_profile_reads_exactly_its_reach(self):
        for person, company, whole in (
            (ANA, A, True),
            (HUGO, A, True),
            (DAVI, B, True),
            (BRUNO, A, False),
            (FABIO, A, False),
            (FABIO, B, False),
        ):
            with self.subTest(person=person, company=company):
                expected = set(self.units[company]) if whole else self.own_units(person, company)
                rows = await self.seen(person, company)
                self.assertTrue(expected)  # sem isto, uma recusa geral pareceria isolamento
                self.assertEqual({row.unit_id for row in rows}, expected)
                self.assertEqual(len(rows), 3 * len(expected))
                self.assertEqual({row.company_id for row in rows}, {company})
        self.assertLess(len(self.own_units(BRUNO, A)), len(self.units[A]))  # há mesmo o que esconder
        self.assertEqual(await self.seen(GABI, B), [])  # vendedora sem nenhuma unidade

    async def test_identifier_count_sum_and_pages_follow_the_same_reach(self):
        mine = self.own_units(BRUNO, A)
        hidden = self.value(
            "SELECT min(id) FROM synthetic_items WHERE company_id = %s AND unit_id <> ALL(%s)", A, list(mine)
        )
        shown = self.value("SELECT min(id) FROM synthetic_items WHERE unit_id = ANY(%s)", list(mine))
        expected = self.query("SELECT count(*), sum(quantity) FROM synthetic_items WHERE unit_id = ANY(%s)", list(mine))
        async with company_transaction(self.database, identity(BRUNO)) as operation:
            reach = within_reach(operation.access, STOCK, ITEMS.c.unit_id)
            for number, found in ((shown, 1), (hidden, 0)):
                query = select(func.count()).select_from(ITEMS).where(ITEMS.c.id == number, reach)
                self.assertEqual(await operation.session.scalar(query), found)
            total = await operation.session.execute(select(func.count(), func.sum(ITEMS.c.quantity)).where(reach))
            self.assertEqual([tuple(total.one())], [tuple(row) for row in expected])
        # A primeira página vem cheia: o filtro entra antes do limite.
        self.assertEqual(len(await self.seen(BRUNO, A, limit=2)), 2)

    async def test_moving_to_another_unit_changes_the_next_query(self):
        (first, *_), other = self.own_units(BRUNO, A), None
        other = next(place for place in self.units[A] if place not in self.own_units(BRUNO, A))
        self.query(
            "UPDATE unit_memberships SET deactivated_at = now() WHERE user_id = %s AND unit_id = %s", BRUNO, first
        )
        self.assertNotIn(first, {row.unit_id for row in await self.seen(BRUNO, A)})
        self.query("INSERT INTO unit_memberships (company_id, user_id, unit_id) VALUES (%s, %s, %s)", A, BRUNO, other)
        self.assertIn(other, {row.unit_id for row in await self.seen(BRUNO, A)})
        self.query("UPDATE units SET deactivated_at = now() WHERE id = %s", other)
        self.assertNotIn(other, {row.unit_id for row in await self.seen(BRUNO, A)})

    async def test_costs_need_the_extra_permission_and_never_reach_a_seller(self):
        self.assertEqual(len(await self.seen(ANA, A, COSTS)), 3 * len(self.units[A]))
        for person, company in ((HUGO, A), (BRUNO, A), (FABIO, A)):
            with self.subTest(person=person), self.assertRaises(AccessDenied):
                await self.seen(person, company, COSTS)
        self.query(
            "UPDATE company_memberships SET can_view_costs = true WHERE company_id = %s AND user_id = ANY(%s)",
            A,
            [HUGO, BRUNO],
        )
        self.assertEqual(len(await self.seen(HUGO, A, COSTS)), 3 * len(self.units[A]))
        self.assertEqual({row.unit_id for row in await self.seen(BRUNO, A, COSTS)}, self.own_units(BRUNO, A))
        with self.assertRaises(AccessDenied):
            await self.seen(FABIO, A, COSTS)


class SessionAccessTests(SessionTestCase):
    async def test_the_session_answers_the_same_as_the_company_transaction(self):
        """Duas leituras do mesmo acesso, uma pela sessão e outra pela empresa, não podem discordar."""
        self.query("UPDATE company_memberships SET can_view_costs = true, can_curate = true WHERE user_id = %s", BRUNO)
        self.query("UPDATE company_memberships SET can_curate = true WHERE user_id = %s", HUGO)
        self.query("UPDATE units SET deactivated_at = now() WHERE id = %s", unit(REPARO, "Centro"))
        self.backdate_links()
        for person, company in ((ANA, A), (HUGO, A), (BRUNO, A), (FABIO, A), (FABIO, B), (DAVI, B), (GABI, B)):
            with self.subTest(person=person, company=company):
                current = await self.read(await self.enter(person, company))
                async with company_transaction(self.database, identity(person, company)) as operation:
                    self.assertEqual(await current_access(self.database, SETTINGS, current), operation.access)
        self.assertTrue(self.value("SELECT count(*) FROM units WHERE company_id = %s", A), AURORA)

    async def test_nothing_for_a_session_that_is_not_ready(self):
        choosing = await self.read(await self.enter(FABIO))
        self.assertIsNone(await current_access(self.database, SETTINGS, choosing))
        token = await self.enter(ANA)
        current = await self.read(token)
        self.age(token, idle=31)
        self.assertIsNone(await current_access(self.database, SETTINGS, current))


if __name__ == "__main__":
    unittest.main()
