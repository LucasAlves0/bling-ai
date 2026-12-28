"""O que entra em cada indicador, sem banco."""

import unittest
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

from app.insights.overview import NO_UNIT, Nature, Sale, Sales, _gaps, _groups, _seller, _unit, uncovered
from app.pos.operations import FeedState, SellerState, SellerView
from app.pos.projection import Stage
from app.routers.panel import _of_sales

NOW = datetime(2026, 12, 25, tzinfo=UTC)
WEEK = timedelta(days=7)
NORTE = (uuid.UUID(int=1), "Norte")


def sold(total="10", stage=Stage.FINISHED, doubt=False, unit=NORTE, seller=SellerState.NOBODY, rules=1) -> Sale:
    return Sale(stage, doubt, total and Decimal(total), unit, SellerView(estado=seller), rules)


class SalesTests(unittest.TestCase):
    def test_money_is_exact_and_a_doubt_is_never_summed(self):
        found = Sales.of(
            [sold("0.1"), sold("0.1"), sold("0.1"), sold(None), sold("99", doubt=True), sold("99", Stage.UNKNOWN)]
            + [sold("99", Stage.OPEN), sold("99", Stage.CANCELLED), sold("99", Stage.DELETED)]
        )
        self.assertEqual((found.finished, found.priced, found.total), (4, 3, Decimal("0.3")))
        self.assertEqual((found.ticket, found.cancelled, found.open, found.unsettled), (Decimal("0.10"), 2, 1, 2))
        self.assertEqual(Sales.of([sold("0")]).ticket, Decimal("0.00"))
        self.assertIsNone(Sales.of([sold(None)]).ticket)

    def test_each_sale_is_in_exactly_one_group(self):
        sales = [sold("5"), sold("7", unit=None), sold("1", unit=(uuid.UUID(int=2), "Norte"))]
        units = _groups(sales, _unit)
        self.assertEqual([(one.name, one.sales.total) for one in units],
                         [(NO_UNIT, 7), ("Norte", 5), ("Norte", 1)])  # fmt: skip
        self.assertEqual([one.name for one in _groups(sales, _seller)], ["Sem vendedor"])

    def test_the_nature_follows_what_is_missing(self):
        natures = lambda sales, partial: {one.id: one.natureza for one in _of_sales(sales, partial)}  # noqa: E731
        whole = Sales.of([sold()])
        self.assertEqual(set(natures(whole, False).values()), {Nature.FACT})
        self.assertEqual(natures(whole, True)["total"], Nature.PARTIAL)
        self.assertEqual(natures(Sales.of([sold(), sold(None)]), False)["total"], Nature.PARTIAL)
        self.assertEqual(natures(Sales(), False)["ticket_medio"], Nature.UNCLEAR)
        self.assertEqual(natures(Sales.of([sold(doubt=True)]), True)["sem_confirmacao"], Nature.UNCLEAR)


class GapTests(unittest.TestCase):
    def gaps(
        self, sales=(), cut=False, holes=(), connected=True, feed=FeedState.ON, covered=True, **coverage
    ) -> list[str]:
        known = {"since": NOW - 2 * WEEK, "covered_at": NOW, "covered_whole": True} | coverage
        view = SimpleNamespace(conectada=connected, avisos=feed)
        return _gaps(SimpleNamespace(**known) if covered else None, view, holes, NOW - WEEK, NOW, sales, cut)

    def test_every_reason_is_said_and_nothing_is_said_without_one(self):
        self.assertEqual(self.gaps([sold(), sold(rules=None)]), [])
        for changes, said in (
            ({"covered": False}, "não está conectado"),
            ({"connected": False}, "não está conectado"),
            ({"since": NOW - timedelta(days=1)}, "antes da conexão atual"),
            ({"feed": FeedState.CONFIRM}, "avisos do Bling"),
            ({"covered_at": None}, "não terminou"),
            ({"covered_at": NOW - timedelta(hours=2)}, "não terminou"),
            ({"covered_whole": False}, "Há mais vendas em um dia"),
            ({"sales": [sold(doubt=True)]}, "sem confirmação"),
            ({"sales": [sold(rules=1), sold(rules=2)]}, "regras de negócio mudaram"),
            ({"cut": True}, "Só as mais novas"),
            ({"holes": [(NOW - WEEK, NOW)]}, "não acompanhou a loja o tempo todo"),
        ):
            with self.subTest(said=said):
                [gap] = self.gaps(**changes)
                self.assertIn(said, gap)

    def test_what_no_search_covered_is_named(self):
        """AUD-02-03: uma procura que terminou agora não prova nada sobre os dias de antes."""
        at = lambda hours: NOW - timedelta(hours=hours)  # noqa: E731
        since = at(168)
        for spans, holes in (
            ([], [(since, NOW)]),
            ([(at(200), NOW)], []),
            ([(at(200), at(0.5))], []),  # o último minuto é sempre da procura seguinte
            ([(at(200), at(2))], [(at(2), NOW)]),
            ([(at(30), NOW)], [(since, at(30))]),  # a primeira procura
            ([(at(200), at(90)), (at(40), at(20)), (at(20), NOW)], [(at(90), at(40))]),
            ([(at(150), at(90)), (at(100), at(80))], [(since, at(150)), (at(80), NOW)]),
            ([(at(0.5), NOW)], [(since, at(0.5))]),
        ):
            with self.subTest(spans=spans):
                self.assertEqual(uncovered(spans, since, NOW), holes)

    def test_a_period_nobody_followed_has_no_zero(self):
        found = _of_sales(Sales(), True, seen=False)
        self.assertEqual({(one.valor, one.natureza) for one in found}, {(None, Nature.UNCLEAR)})
        self.assertTrue(all("não quer dizer que não houve vendas" in one.motivo for one in found))


if __name__ == "__main__":
    unittest.main()
