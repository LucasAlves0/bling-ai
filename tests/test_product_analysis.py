"""As contas sobre itens vendidos e a leitura deles (#193). Produtos, pedidos e valores são inventados."""

import unittest
import uuid
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from product_support import DONE, SimulatedSold, line

from app.access.permissions import AccessDenied, Permission
from app.business_rules.policy import INITIAL
from app.business_rules.versions import RulesVersion
from app.products import sold
from app.products.analysis import (
    Lasts,
    Metric,
    Unknown,
    changes,
    coverage,
    daily,
    extreme,
    rank,
    shown,
)
from app.products.sold import Period, Sold, SoldPage, sold_of
from app.sales_service import Failure, QueryFailed

FIRST, LAST = date(2026, 12, 1), date(2026, 12, 7)
SPAN = (FIRST, LAST)


def period(start="2026-12-01", end="2026-12-07", gap=None, **products) -> Period:
    """`a="3/30"`: três unidades por 30 reais. `a="3"`: sem o valor."""
    found = {}
    for key, text in products.items():
        quantity, _, amount = text.partition("/")
        found[key] = Sold(key, key.upper(), f"Produto {key}", Decimal(quantity), Decimal(amount) if amount else None)
    return Period(date.fromisoformat(start), date.fromisoformat(end), found, gap)


BEFORE = {"start": "2026-11-24", "end": "2026-11-30"}


class MathTests(unittest.TestCase):
    def test_the_order_is_always_the_same_and_a_tie_at_the_end_is_said(self):
        found = period(c="5/10", a="5/30", b="9/9", d="1/99")
        ranked = rank(found, Metric.QUANTITY, 2)
        self.assertEqual(([one.product_id for one in ranked.products], ranked.tied), (["b", "a"], True))
        self.assertFalse(rank(found, Metric.QUANTITY, 3).tied)
        self.assertEqual([one.product_id for one in rank(found, Metric.AMOUNT, 2).products], ["d", "a"])
        some = rank(found, Metric.QUANTITY, 9, {"c", "d", "z"}).products
        self.assertEqual([one.product_id for one in some], ["c", "d"])
        self.assertEqual(rank(period(), Metric.QUANTITY, 3).products, ())

    def test_two_products_with_the_same_code_are_two_products(self):
        twins = Period(FIRST, LAST, {key: Sold(key, "12", "Peça", Decimal(2), None) for key in ("8", "7")})
        self.assertEqual([one.product_id for one in rank(twins, Metric.QUANTITY, 5).products], ["7", "8"])

    def test_a_missing_amount_is_not_zero(self):
        found = period(a="3/30", b="2")
        with self.assertRaisesRegex(Unknown, "Produto b"):
            rank(found, Metric.AMOUNT, 5)
        self.assertEqual(len(rank(found, Metric.QUANTITY, 5).products), 2)
        with self.assertRaises(Unknown):
            changes(found, period(**BEFORE, b="1/5"), Metric.AMOUNT, ["b"])

    def test_changes_over_the_same_set(self):
        after, before = period(a="4", b="6", new="2"), period(**BEFORE, a="10", b="3", gone="4")
        found = {one.product.product_id: one for one in changes(after, before, Metric.QUANTITY)}
        self.assertEqual(
            {key: (one.difference, one.percent) for key, one in found.items()},
            {
                "a": (Decimal(-6), Decimal("-60.0")),
                "b": (Decimal(3), Decimal("100.0")),
                "new": (Decimal(2), None),  # não existe percentual sobre zero
                "gone": (Decimal(-4), Decimal("-100.0")),
            },
        )
        some = changes(after, before, Metric.QUANTITY, ["b", "never", "b"])
        self.assertEqual([one.product.product_id for one in some], ["b"])

    def test_the_biggest_fall_and_rise(self):
        found = changes(period(a="4", b="6", c="1"), period(**BEFORE, a="10", b="3", c="7"), Metric.QUANTITY)
        self.assertEqual({one.product.product_id for one in extreme(found, fall=True)}, {"a", "c"})  # empate
        self.assertEqual([one.product.product_id for one in extreme(found, fall=False)], ["b"])
        only_up = changes(period(a="2"), period(**BEFORE, a="1"), Metric.QUANTITY)
        self.assertEqual(extreme(only_up, fall=True), ())  # ninguém caiu: a menor alta não é uma queda

    def test_different_lengths_only_by_the_daily_average(self):
        day, week = period("2026-12-08", "2026-12-08", a="2"), period(a="7")
        with self.assertRaisesRegex(Unknown, "1 e 7 dias"):
            changes(day, week, Metric.QUANTITY)
        (one,) = changes(day, week, Metric.QUANTITY, daily=True)
        self.assertEqual((one.before, one.after, one.percent), (Decimal(1), Decimal(2), Decimal("100.0")))

    def test_an_incomplete_period_gives_no_conclusion(self):
        broken = period(gap="A página 2 falhou.", a="4")
        for count in (
            lambda: changes(broken, period(**BEFORE), Metric.QUANTITY),
            lambda: changes(period(), broken, Metric.QUANTITY),
            lambda: daily(broken, "a", Metric.QUANTITY),
            lambda: coverage(Decimal(9), broken, "a", 7),
        ):
            with self.assertRaisesRegex(Unknown, "A página 2 falhou"):
                count()

    def test_coverage_is_exact_and_never_a_guess(self):
        week = period(a="7", third="1")
        for available, horizon, verdict, days in (
            ("7", 7, Lasts.YES, 7),
            ("6.99", 7, Lasts.NO, 6),
            ("0", 1, Lasts.NO, 0),
        ):
            found = coverage(Decimal(available), week, "a", horizon)
            self.assertEqual((found.verdict, found.days, found.needed), (verdict, days, Decimal(horizon)))
        # 1/7 por dia é uma dízima: em 7 dias, uma unidade é exatamente o bastante.
        self.assertIs(coverage(Decimal(1), week, "third", 7).verdict, Lasts.YES)
        self.assertEqual(coverage(Decimal(-3), week, "a", 7).days, 0)
        with self.assertRaisesRegex(Unknown, "saldo"):
            coverage(None, week, "a", 7)
        with self.assertRaisesRegex(Unknown, "Não houve venda"):
            coverage(Decimal(5), week, "other", 7)

    def test_what_is_shown(self):
        for number, text in (
            ("3", "3"),
            ("2.50", "2,5"),
            ("0.3333333", "0,33"),
            ("0", "0"),
            ("100", "100"),
            ("-6", "-6"),
        ):
            self.assertEqual(shown(Decimal(number)), text)


class Use:
    """A empresa da sessão, sem banco: anota o que foi pedido."""

    def __init__(self, *, denied: bool = False, rules: tuple[RulesVersion, ...] = ()) -> None:
        self.asked, self.denied = [], denied
        self.versions = list(rules) or [RulesVersion(INITIAL)]

    async def require(self, permission: Permission) -> None:
        self.asked.append(permission)
        if self.denied:
            raise AccessDenied

    async def rules(self) -> RulesVersion:
        return self.versions.pop(0) if len(self.versions) > 1 else self.versions[0]

    async def run(self, permission, action, *, unit=None):
        await self.require(permission)

        async def verify() -> None: ...

        return await action(SimpleNamespace(verify=verify))


class ReadingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        catalog = SimpleNamespace(statuses=[{"id": DONE, "nome": "Atendido"}, {"id": 12, "nome": "Cancelado"}])

        async def statuses(_):
            return catalog

        patcher = patch.object(sold, "fetch_statuses", statuses)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def read(self, source: SimulatedSold, *spans, use=None, **more) -> tuple[Period, ...]:
        return (await sold_of(use or Use(), source, spans or (SPAN,), **more))[0]

    async def test_only_what_the_rule_counts_is_summed_with_exact_decimals(self):
        source = SimulatedSold(
            line("1", "2026-12-01", "7", "1", "0.1", code="0012"),
            line("1", "2026-12-01", "7", "2", "0.2", code="0012", item="2"),
            line("2", "2026-12-07", "8", "1.5", None),
            line("3", "2026-12-02", "7", "50", "9", status=12),
            line("4", "2026-12-08", "7", "50", "9"),
            per_page=2,
        )
        (found,) = await self.read(source)
        self.assertEqual((found.gap, found.pages, found.lines, found.days), (None, 2, 3, 7))
        self.assertEqual(
            (found.of("7").quantity, found.of("7").amount, found.of("7").code), (3, Decimal("0.3"), "0012")
        )
        self.assertEqual((found.of("8").quantity, found.of("8").amount), (Decimal("1.5"), None))
        self.assertIsNone(found.of("9"))

    async def test_what_cannot_be_read_makes_the_period_incomplete(self):
        good = line("1", "2026-12-01", "7", "1", "5")
        for name, lines, said in (
            ("sem produto", [line("2", "2026-12-01", None, "1")], "sem um produto"),
            ("quantidade zero", [line("2", "2026-12-01", "7", "0")], "que não se entende"),
            ("quantidade negativa", [line("2", "2026-12-01", "7", "-1")], "que não se entende"),
            ("não é um número", [line("2", "2026-12-01", "7", "NaN")], "que não se entende"),
            ("valor infinito", [line("2", "2026-12-01", "7", "1", "Infinity")], "que não se entende"),
            ("fora do período", [line("2", "2025-12-01", "7", "1")], "que não se entende"),
            ("situação desconhecida", [line("2", "2026-12-01", "7", "1", status=99)], "não lista"),
        ):
            with self.subTest(name):
                source = SimulatedSold()
                source.pages = [SoldPage((good, *lines), False)]
                (found,) = await self.read(source)
                self.assertIn(said, found.gap)
                self.assertEqual(found.of("7").quantity, 1)

    async def test_pages_that_do_not_end_or_change_in_the_middle(self):
        one, two = line("1", "2026-12-01", "7", "1"), line("2", "2026-12-01", "7", "1")
        for name, pages, said, count in (
            ("repetida", [SoldPage((one,), True), SoldPage((one, two), False)], None, 2),
            ("mudou", [SoldPage((one,), True), SoldPage((line("1", "2026-12-01", "7", "9"),), False)], "mudou", 1),
            ("sem novos", [SoldPage((one,), True), SoldPage((one,), True)], "nenhum novo", 1),
            ("vazia", [SoldPage((), True)], "nenhum novo", None),
            (
                "não termina",
                [SoldPage((line(str(n), "2026-12-01", "7", "1"),), True) for n in range(sold.MAX_PAGES)],
                "limite de 50 páginas",
                50,
            ),
        ):
            with self.subTest(name):
                source = SimulatedSold()
                source.pages = pages
                (found,) = await self.read(source)
                self.assertEqual(found.of("7") and found.of("7").quantity, count)
                self.assertTrue(said in found.gap if said else found.gap is None, found.gap)

    async def test_a_failure_in_the_middle_is_a_gap_and_at_the_start_an_error(self):
        lines = [line(str(number), "2026-12-01", "7", "1") for number in range(3)]
        for page in (1, 2):
            source = SimulatedSold(*lines, per_page=2)
            source.fail = {page: QueryFailed(Failure.TIMEOUT, "O Bling demorou.")}
            if page == 1:
                with self.assertRaises(QueryFailed):
                    await self.read(source)
            else:
                (found,) = await self.read(source)
                self.assertIn("A página 2 dos itens vendidos falhou. O Bling demorou.", found.gap)

    async def test_the_same_period_is_read_once_and_every_page_is_counted(self):
        source, spent = SimulatedSold(line("1", "2026-12-01", "7", "1")), []

        async def spend() -> None:
            spent.append(1)
            if len(spent) > 2:
                raise QueryFailed(Failure.INVALID, "Limite de consultas.")

        found = await self.read(source, SPAN, (FIRST, FIRST), SPAN, spend=spend)
        self.assertIs(found[0], found[2])
        self.assertEqual((len(source.reads), len(spent)), (2, 2))
        with self.assertRaisesRegex(QueryFailed, "Limite"):
            await self.read(source, (LAST, LAST), spend=spend)

    async def test_who_may_not_see_the_revenue_reads_nothing(self):
        source, use = SimulatedSold(line("1", "2026-12-01", "7", "1")), Use(denied=True)
        with self.assertRaises(AccessDenied):
            await self.read(source, use=use)
        self.assertEqual((source.reads, use.asked), ([], [Permission.VIEW_REVENUE]))

    async def test_a_rule_that_changes_in_the_middle_ends_the_analysis(self):
        old, new = (RulesVersion(INITIAL, number, uuid.UUID(int=number)) for number in (1, 2))
        source = SimulatedSold(line("1", "2026-12-01", "7", "1"))
        with self.assertRaisesRegex(QueryFailed, "regra da empresa mudou"):
            await self.read(source, use=Use(rules=(old, new)))
        with self.assertRaises(QueryFailed):
            await self.read(source, (LAST, FIRST))


if __name__ == "__main__":
    unittest.main()
