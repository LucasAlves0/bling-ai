"""De que unidade e de que conexão é o lote do catálogo, com o PostgreSQL de verdade. O Bling não é consultado."""

import unittest

from access_support import DAVI
from session_support import A, B
from support import test_settings
from test_links import DEPOSITO, NORTE, SUL, LinkTestCase

from app.access.links import PlaceKind
from app.config import MigrationDatabase
from ops.catalog_lot import place_of
from ops.server import OpsError, connect

READ = frozenset({"bling:read", "offline_access"})


class PlaceTests(LinkTestCase):
    def place(self, company=A, unit=DEPOSITO, accepted=READ):
        with connect(test_settings(MigrationDatabase, self.name)) as connection:
            return place_of(connection, company, unit, accepted)

    def nowhere(self, **where) -> None:
        with self.assertRaises(OpsError):
            self.place(**where)

    async def test_only_a_unit_tied_to_this_connection(self):
        self.nowhere()  # conectada, e nenhum depósito diz de quem é
        await self.store("10", DEPOSITO, kind=PlaceKind.DEPOSIT)
        await self.store("10", SUL, kind=PlaceKind.DEPOSIT, actor=DAVI, company=B)
        found = self.place()
        self.assertEqual((found.company, found.unit, found.generation), (A, DEPOSITO, 1))
        self.assertLessEqual({"bling:read"}, found.scopes)
        self.nowhere(unit=NORTE)  # sem depósito
        self.nowhere(unit=SUL)  # de outra empresa
        self.nowhere(company=B)
        self.nowhere(accepted=frozenset())

    async def test_what_ends_the_link_ends_the_lot(self):
        await self.store("10", DEPOSITO, kind=PlaceKind.DEPOSIT)
        self.reconnect()
        self.nowhere()  # conectou de novo, e ninguém confirmou o depósito
        await self.store("10", DEPOSITO, kind=PlaceKind.DEPOSIT, generation=2)
        self.assertEqual(self.place().generation, 2)
        self.query("UPDATE units SET deactivated_at = now() WHERE id = %s", DEPOSITO)
        self.nowhere()


if __name__ == "__main__":
    unittest.main()
