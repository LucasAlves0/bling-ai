"""O que resta de um limite e de que tabela veio cada estimativa. Sem banco."""

import unittest
from types import SimpleNamespace

from app.assistant.catalog import CATALOG
from app.insights.spending import Ceiling, Room, tariffs_of


class CeilingTests(unittest.TestCase):
    def test_the_room_that_is_left(self):
        for limit, used, room, left in (
            (100, 0, Room.FREE, 100),
            (100, 79, Room.FREE, 21),
            (100, 80, Room.NEAR, 20),
            (100, 100, Room.FULL, 0),
            (100, 130, Room.FULL, 0),  # o limite baixou depois do uso
            (None, 130, Room.NONE, None),
        ):
            with self.subTest(limit=limit, used=used):
                found = Ceiling("x", limit, used)
                self.assertEqual((found.room(80), found.left), (room, left))


class TariffTests(unittest.TestCase):
    def test_each_estimate_says_its_source(self):
        row = lambda model, version, simulated: SimpleNamespace(  # noqa: E731
            model=model, price_version=version, simulated=simulated
        )
        known = CATALOG["simulado"].price
        found = tariffs_of(
            [
                row("simulado", known.version, True),
                row("simulado-reserva", known.version, True),
                row("simulado", "antiga", False),
                row("sumiu", "antiga", False),
            ]
        )
        self.assertEqual([(one.version, one.source, one.simulated) for one in found],
                         [(known.version, known.source, True), ("antiga", None, False)])  # fmt: skip
        self.assertEqual(found[0].models, ("Simulado", "Simulado de reserva"))
        self.assertEqual(found[1].models, ("Simulado", "sumiu"))


if __name__ == "__main__":
    unittest.main()
