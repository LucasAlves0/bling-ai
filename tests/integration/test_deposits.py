"""Depósitos do Bling e unidades, com PostgreSQL real. As regras são as das lojas; aqui, o que é próprio do estoque."""

import asyncio
import unittest

from access_support import BRUNO, DAVI, HUGO, identity
from session_support import ANA, FABIO, A, B
from sqlalchemy import text
from test_links import DEPOSITO, NORTE, SUL, LinkTestCase

from app.access import links
from app.access.links import PlaceKind, deposit_scope
from app.access.permissions import AccessDenied, Permission
from app.access.team import TeamChanged, TeamRefused
from app.database.errors import DatabaseFailure


class DepositTests(LinkTestCase):
    async def deposit(self, external="10", place=DEPOSITO, **options):
        return await self.store(external, place, kind=PlaceKind.DEPOSIT, **options)

    async def scope(self, actor=ANA, company=A, place=None):
        return await deposit_scope(self.database, identity(actor, company), Permission.VIEW_STOCK, unit=place)

    async def test_a_deposit_is_not_a_store(self):
        await self.store("10", NORTE)
        link = await self.deposit("10", DEPOSITO)  # o mesmo código, em outro cadastro do Bling
        found = await self.read()
        self.assertEqual([(one.external_id, one.unit.id) for one in found.stores], [("10", NORTE)])
        self.assertEqual([(one.external_id, one.unit.id) for one in found.deposits], [("10", DEPOSITO)])
        await links.unlink_place(self.database, identity(ANA), PlaceKind.DEPOSIT, link)
        found = await self.read()
        self.assertEqual((len(found.stores), found.deposits), (1, []))
        self.assertEqual(
            self.trail_of(),
            [
                ("store_link.confirmed", "succeeded"),
                ("deposit_link.confirmed", "succeeded"),
                ("deposit_link.removed", "succeeded"),
            ],
        )

    async def test_one_deposit_never_counts_in_two_units(self):
        await self.deposit()
        await self.refused(self.deposit(place=NORTE), TeamRefused)
        both = [self.deposit("11", place) for place in (DEPOSITO, NORTE)]
        with self.assertLogs("app.access", "WARNING"):
            results = await asyncio.gather(*both, return_exceptions=True)
        self.assertEqual(sum(isinstance(result, TeamRefused) for result in results), 1)

    async def test_only_the_owner_and_only_inside_the_company(self):
        for actor in (HUGO, BRUNO, FABIO):
            await self.refused(self.deposit(actor=actor))
        await self.refused(self.deposit(place=SUL), TeamRefused)
        theirs = await self.deposit(place=SUL, actor=DAVI, company=B)
        await self.refused(links.unlink_place(self.database, identity(ANA), PlaceKind.DEPOSIT, theirs))
        self.assertEqual([one.external_id for one in (await self.read(DAVI, B)).deposits], ["10"])

    async def test_each_person_reaches_only_the_deposits_of_the_own_units(self):
        await self.deposit("10", DEPOSITO)
        await self.deposit("20", NORTE)
        await self.deposit("10", SUL, actor=DAVI, company=B)
        self.assertEqual(set((await self.scope()).units), {"10", "20"})
        self.assertEqual(set((await self.scope(HUGO)).units), {"10", "20"})
        manager, seller = await self.scope(BRUNO), await self.scope(FABIO)
        self.assertEqual((set(manager.units), manager.whole_company), ({"20"}, False))
        self.assertEqual((set(seller.units), seller.whole_company), ({"10"}, False))
        # Escolher uma unidade alheia, de outra empresa ou inexistente recebe a mesma recusa.
        for actor, place in ((FABIO, NORTE), (FABIO, SUL), (ANA, SUL), (BRUNO, DEPOSITO)):
            with self.subTest(actor=actor, place=place), self.assertRaises(AccessDenied):
                await self.scope(actor, place=place)
        self.assertEqual(set((await self.scope(FABIO, place=DEPOSITO)).units), {"10"})

    async def test_the_database_alone_limits_units_and_writing(self):
        await self.deposit("10", DEPOSITO)
        await self.deposit("20", NORTE)
        rows = {}
        for who, company in ((ANA, A), (BRUNO, A), (FABIO, A), (DAVI, B), (None, None)):
            async with self.raw(who, company) as session:
                rows[who] = list(await session.scalars(text("SELECT external_id FROM bling_deposit_links ORDER BY 1")))
        self.assertEqual(rows, {ANA: ["10", "20"], BRUNO: ["20"], FABIO: ["10"], DAVI: [], None: []})
        for statement in ("UPDATE bling_deposit_links SET unit_id = unit_id", "DELETE FROM bling_deposit_links"):
            with self.subTest(statement=statement), self.assertRaises(DatabaseFailure):
                async with self.raw(ANA, A) as session:
                    await session.execute(text(statement))

    async def test_a_link_lasts_as_long_as_the_connection_and_the_unit(self):
        link = await self.deposit("20", NORTE)
        await self.deposit("10", DEPOSITO)
        self.reconnect()
        scope = await self.scope()
        self.assertEqual((scope.generation, scope.units), (2, {}))
        await self.refused(self.deposit("20", NORTE), TeamChanged)
        self.assertEqual(await self.deposit("20", NORTE, generation=2), link)
        self.assertEqual(set((await self.scope()).units), {"20"})
        self.query("UPDATE units SET deactivated_at = now() WHERE id = %s", NORTE)
        self.assertEqual((await self.scope()).units, {})
        reason = "SELECT end_reason FROM bling_deposit_links WHERE id = %s"
        self.assertEqual(self.value(reason, link), "unit_closed")


if __name__ == "__main__":
    unittest.main()
