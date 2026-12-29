"""As contas das recomendações aprendidas (Issue 216), com valores feitos à mão. Sem banco, rede ou IA."""

import random
import unittest
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from unittest.mock import patch

from app.learning import experiment, pairs
from app.learning.baskets import Basket, Refusal, Refused, build
from app.learning.curation import window
from app.learning.experiment import Group, Opportunity, Shop, Verdict, analyse, group_of, simulate
from app.learning.history import Coverage, PastLine, PastOrder
from app.learning.pairs import Counts, Criteria, Pair, discover, split

DONE, CANCELLED = 9, 12
START, END = date(2026, 1, 1), date(2026, 4, 10)  # 100 dias
A, B, C = "0012", "12", "A-1"  # as identidades são texto: um zero a mais é outra peça
SMALL = Criteria(days=100, min_baskets=8, min_together=2, min_weeks=1, fresh_days=100)


def learned(*given) -> list[Pair]:
    return discover(*given)[0]


def item(product: str | None, quantity="1", returned: str | None = "0", *, line: str | None = None) -> PastLine:
    back = None if returned is None else Decimal(returned)
    return PastLine(line or f"i-{product}", product, product, f"Peça fictícia {product}", Decimal(quantity), back)


def order(number: int, *products: str | PastLine | None, day: date = START, status: int = DONE, store="1") -> PastOrder:
    lines = tuple(one if isinstance(one, PastLine) else item(one) for one in products)
    return PastOrder(f"p-{number}", day, status, store, lines)


def built(orders, **changes):
    values = {
        "start": START, "end": END, "included": {DONE}, "known": {DONE, CANCELLED}, "stores": None, "max_items": 30,
        "max_doubt": Fraction(1, 20),
    } | changes  # fmt: skip
    return build(orders, **values)


def baskets(*groups: tuple[int, str], day: date = START) -> list[Basket]:
    """`(3, "ab")`: três cestas com a e b."""
    return [Basket(day, frozenset(products)) for times, products in groups for _ in range(times)]


class Refusing(unittest.TestCase):
    def refused(self, reason: Refusal):
        test = self

        class Expected:
            def __enter__(self) -> None: ...

            def __exit__(self, kind, exc, _) -> bool:
                test.assertIsInstance(exc, Refused)
                test.assertIs(exc.reason, reason)
                return True

        return Expected()


class BasketTests(Refusing):
    def test_a_basket_is_what_stayed_with_the_customer(self):
        found = built([
            order(1, A, B),
            order(2, item(A, "2", "1"), item(B, "1", "1")),  # um voltou de dois; o outro voltou inteiro
            order(3, item(A, "1", "1")),
            order(4, A, status=CANCELLED),
        ])  # fmt: skip
        self.assertEqual([one.products for one in found.kept], [{A, B}, {A}])
        self.assertEqual((found.read, found.left_out), (4, {"devolvido": 1, "nao_conta": 1}))
        self.assertEqual(found.names[A].code, "0012")

    def test_repeated_events_and_items_count_once(self):
        again = order(1, A, B)
        twice = order(2, item(A, line="1"), item(A, line="1"), item(A, line="2"))
        found = built([again, again, twice])
        self.assertEqual([len(one.products) for one in found.kept], [2, 1])
        with self.refused(Refusal.CHANGED):
            built([again, order(1, A)])

    def test_what_is_doubtful_leaves_and_too_much_of_it_refuses(self):
        good = [order(number, A) for number in range(100, 197)]
        cases = {
            "item_sem_produto": order(1, A, None),
            "situacao_desconhecida": order(1, A, status=77),
            "dados_estranhos": order(1, item(A, returned=None)),
        }
        for why, one in cases.items():
            with self.subTest(why=why):
                self.assertEqual(built([*good, one]).left_out, {why: 1})
        for strange in (item(A, "0"), item(A, "-1"), item(A, "NaN"), item(A, "1", "2")):
            self.assertEqual(built([*good, order(1, strange)]).left_out, {"dados_estranhos": 1})
        self.assertEqual(built([*good, order(1, A, day=END + timedelta(1))]).left_out, {"dados_estranhos": 1})
        self.assertEqual(built([*good, order(1)]).left_out, {"dados_estranhos": 1})  # um pedido sem itens
        with self.refused(Refusal.UNCERTAIN):
            built([*good, *(order(number, None) for number in range(6))])  # 6 de 103

    def test_a_unit_only_uses_orders_with_a_proven_store(self):
        good = [order(number, A) for number in range(100, 140)]
        found = built([*good, order(1, B, store="2"), order(2, B, store=None)], stores={"1"})
        self.assertEqual((found.read, found.left_out), (41, {"sem_loja": 1}))
        self.assertNotIn(B, found.names)

    def test_a_huge_order_is_left_out(self):
        found = built([order(1, *map(str, range(31))), order(2, *map(str, range(30)))])
        self.assertEqual((len(found.kept), found.left_out), (1, {"itens_demais": 1}))

    def test_coverage_needs_the_whole_window(self):
        self.assertTrue(Coverage(START, END, True).holds(START, END))
        for one in (
            Coverage(START, END, False),
            Coverage(START + timedelta(1), END, True),
            Coverage(START, END - timedelta(1), True),
        ):
            self.assertFalse(one.holds(START, END))


class PairTests(Refusing):
    def test_the_measures_by_hand(self):
        """20 cestas: A em 5, B em 8, os dois em 4. Ao acaso, B estaria em 2 das 5 com A; está em 4."""
        found = Counts(baskets=20, trigger=5, offer=8, together=4)
        self.assertEqual(found.support, Fraction(1, 5))
        self.assertEqual(found.confidence, Fraction(4, 5))
        self.assertEqual(found.popularity, Fraction(2, 5))
        self.assertEqual(found.lift, 2)
        other = Counts(20, 8, 5, 4)  # B → A: a confiança muda, e o lift não
        self.assertEqual((other.confidence, other.lift), (Fraction(1, 2), 2))

    def test_zero_never_divides(self):
        empty = Counts(0, 0, 0, 0)
        self.assertEqual((empty.support, empty.confidence, empty.popularity, empty.lift), (0, None, None, None))
        self.assertIsNone(Counts(10, 3, 0, 0).lift)

    def test_the_two_directions_are_judged_apart(self):
        # 4 cestas ab, 1 a, 4 b, 11 c: a→b tem 4/5 de confiança, e b→a, 4/8.
        given = baskets((4, "ab"), (1, "a"), (4, "b"), (11, "c"))
        strict = replace(SMALL, min_confidence=Fraction(3, 5))
        (only,) = learned(given, START, END, strict)
        self.assertEqual((only.trigger, only.offer, only.found), ("a", "b", Counts(20, 5, 8, 4)))
        self.assertEqual(len(learned(given, START, END, SMALL)), 2)

    def test_a_popular_product_is_not_a_recommendation(self):
        """Quase todos levam b: com a ou sem a, dá no mesmo."""
        given = baskets((9, "ab"), (81, "b"), (1, "a"), (9, "c"))
        self.assertEqual(learned(given, START, END, SMALL), [])

    def test_the_minimums(self):
        given = baskets((2, "ab"), (18, "c"))
        self.assertEqual(len(learned(given, START, END, SMALL)), 2)
        self.assertEqual(learned(given, START, END, replace(SMALL, min_together=3)), [])
        self.assertEqual(learned(given, START, END, replace(SMALL, min_weeks=2)), [])
        with self.refused(Refusal.FEW):
            learned(given, START, END, replace(SMALL, min_baskets=21))
        with self.refused(Refusal.FEW):
            learned([], START, END, SMALL)

    def test_a_cut_list_says_how_many_passed(self):
        given = baskets((5, "ab"), (4, "cd"), (11, "e"))
        shown, passed = discover(given, START, END, replace(SMALL, max_pairs=3))
        self.assertEqual((len(shown), passed), (3, 4))

    def test_the_window_ends_two_days_ago_even_at_night_in_brazil(self):
        night = datetime(2026, 12, 29, 1, 0, tzinfo=UTC)  # 22h do dia 28 em São Paulo
        self.assertEqual(window(Criteria(), night)[1], date(2026, 12, 26))

    def test_the_end_of_the_window_only_confirms(self):
        self.assertEqual(split(START, END, SMALL), START + timedelta(74))  # 75 dias descobrem, 25 conferem
        late = split(START, END, SMALL) + timedelta(1)
        base = baskets((3, "ab"), (17, "c"))
        only_late = baskets((5, "de"), (1, "a"), (2, "ab"), day=late)
        found = learned([*base, *only_late], START, END, SMALL)
        self.assertEqual({one.trigger for one in found}, {"a", "b"})  # d e e só venderam depois: não são descobertos
        first = next(one for one in found if one.trigger == "a")
        self.assertEqual((first.found, first.later), (Counts(20, 3, 3, 3), Counts(8, 3, 2, 2)))

    def test_a_product_that_stopped_selling_is_not_suggested(self):
        given = [*baskets((3, "ab"), (17, "c")), *baskets((1, "a"), day=END)]
        self.assertEqual(learned(given, START, END, replace(SMALL, fresh_days=30)), [])
        self.assertEqual(len(learned([*given, *baskets((1, "b"), day=END)], START, END,
                                      replace(SMALL, fresh_days=30))), 2)  # fmt: skip

    def test_a_season_is_not_a_habit(self):
        season = baskets((30, "ab"), day=START)
        spread = [one for week in range(4) for one in baskets((8, "cd"), (30, "e"), day=START + timedelta(7 * week))]
        found = learned([*season, *spread], START, END, replace(SMALL, min_weeks=4))
        self.assertEqual({one.trigger for one in found}, {"c", "d"})

    def test_the_order_of_the_source_and_ties_never_matter(self):
        given = baskets((3, "ab"), (3, "cd"), (3, "ef"), (30, "g"))
        expected = learned(given, START, END, SMALL)
        self.assertEqual([one.trigger for one in expected], list("abcdef"))  # empatados: pela identidade
        for seed in range(5):
            mixed = random.Random(seed).sample(given, len(given))  # noqa: S311
            self.assertEqual(learned(mixed, START, END, SMALL), expected)
        self.assertEqual(learned(given, START, END, replace(SMALL, max_pairs=3)), expected[:3])

    def test_the_work_has_a_limit(self):
        given = baskets((10, "abcd"))  # 6 pares em cada uma
        with patch.object(pairs, "MAX_COMBINATIONS", 60):
            self.assertEqual(len(learned(given, START, END, replace(SMALL, min_lift=Fraction(1)))), 12)
        with patch.object(pairs, "MAX_COMBINATIONS", 59), self.refused(Refusal.TOO_BIG):
            learned(given, START, END, SMALL)


class ExperimentTests(unittest.TestCase):
    SALT = "ensaio"

    def test_the_group_is_always_the_same_and_close_to_half(self):
        blocks = [f"bloco-{number}" for number in range(4000)]
        groups = [group_of(self.SALT, one) for one in blocks]
        self.assertEqual(groups, [group_of(self.SALT, one) for one in blocks])
        self.assertNotEqual(groups, [group_of("outro", one) for one in blocks])
        self.assertAlmostEqual(groups.count(Group.OFFER) / 4000, 0.5, delta=0.03)

    def test_it_finds_an_effect_that_exists_and_doubts_one_that_does_not(self):
        big = Shop(sellers=30, weeks=20, effect=0.08)
        found = analyse(self.SALT, simulate(big, self.SALT, 1), simulated=True)
        self.assertIs(found.verdict, Verdict.MORE)
        self.assertLess(found.low, 0.08 * big.seen * (1 - big.undone))
        self.assertGreater(found.high, 0.08 * big.seen * (1 - big.undone))
        self.assertEqual((found.leaked, found.simulated, found.margin), (0, True, None))
        # Sem efeito nenhum, perto de 1 em 20 sorteios ainda pareceria ter um. Nunca muito mais do que isso.
        same = Shop(sellers=10, weeks=10, sales=20, effect=0)
        wrong = sum(
            analyse(str(seed), simulate(same, str(seed), seed), simulated=True).verdict is not Verdict.UNCLEAR
            for seed in range(60)
        )
        self.assertLessEqual(wrong, 8)

    def test_a_small_shop_has_no_answer(self):
        found = analyse(self.SALT, simulate(Shop(sellers=3, weeks=4, effect=0.5), self.SALT, 1), simulated=True)
        self.assertEqual((found.verdict, found.difference, found.low), (Verdict.FEW, None, None))
        self.assertIs(analyse(self.SALT, [], simulated=True).verdict, Verdict.FEW)
        self.assertIsNone(analyse(self.SALT, [], simulated=True).offer.rate)

    def test_a_sale_counts_once_and_stays_in_its_group(self):
        given = simulate(Shop(sellers=30, weeks=20), self.SALT, 1)
        control = next(one for one in given if group_of(self.SALT, one.block) is Group.CONTROL)
        found = analyse(self.SALT, [*given, given[0], given[1]], simulated=True)
        self.assertEqual((found.repeated, found.offer.opportunities + found.control.opportunities), (2, len(given)))
        leaked = [replace(one, shown=True) if one == control else one for one in given]
        self.assertEqual(analyse(self.SALT, leaked, simulated=True).leaked, 1)
        with self.assertRaises(ValueError):
            analyse(self.SALT, [control, replace(control, kept=not control.kept)], simulated=True)

    def test_what_was_undone_and_the_margin(self):
        """Um bloco por venda, com contas que cabem no papel."""
        blocks = {group: [] for group in Group}
        number = 0
        while min(map(len, blocks.values())) < 100:
            number += 1
            blocks[group_of(self.SALT, str(number))].append(str(number))
        given = []
        for group, buys in ((Group.OFFER, 60), (Group.CONTROL, 20)):
            for place, block in enumerate(blocks[group][:100]):
                kept = place < buys
                undone = place >= 90  # comprou e devolveu: não conta como mantido
                given.append(Opportunity(block, block, group is Group.OFFER, kept or undone, kept, Decimal(5)))
        found = analyse(self.SALT, given, simulated=True)
        self.assertEqual((found.offer.bought, found.offer.kept, found.control.kept), (70, 60, 20))
        self.assertEqual((found.offer.rate, found.margin), (0.6, Decimal("2")))
        self.assertAlmostEqual(found.difference, 0.4)
        self.assertIs(found.verdict, Verdict.MORE)
        without = [replace(one, margin=None) if one.sale == given[0].sale else one for one in given]
        self.assertIsNone(analyse(self.SALT, without, simulated=True).margin)

    def test_the_minimums_are_written(self):
        self.assertGreaterEqual(experiment.MIN_BLOCKS, 30)


if __name__ == "__main__":
    unittest.main()
