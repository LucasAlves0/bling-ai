"""O motor das sugestões: cada condição reprova sozinha, o que não se sabe reprova, e a escolha é sempre a mesma."""

import random
import unittest
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.offers.engine import Compatibility, Line, Reason, Rule, SaleFacts, in_order, judge, winner

NOW = datetime(2026, 12, 24, 12, tzinfo=UTC)
UNIT, OTHER = uuid.uuid4(), uuid.uuid4()
RULE = Rule(
    id=uuid.uuid4(),
    rule=uuid.uuid4(),
    title="Borracha com cola",
    trigger="31",
    offer="32",
    unit=None,
    compatibility=Compatibility.CONFIRMED,
    min_stock=Decimal(2),
    priority=50,
)
SALE = SaleFacts(open=True, doubt=False, unit=UNIT, lines=(Line("31", Decimal(1)), Line("99", Decimal(3))))


class ReasonTests(unittest.TestCase):
    def refused(self, rule=RULE, sale=SALE, stock=Decimal(5)):
        return judge(rule, sale, stock, NOW).refused

    def test_everything_known_and_right_is_the_only_way_to_a_suggestion(self):
        self.assertIsNone(self.refused())
        self.assertIsNone(self.refused(replace(RULE, unit=UNIT, starts_at=NOW, ends_at=NOW + timedelta(seconds=1))))
        self.assertIsNone(self.refused(stock=Decimal(2)))

    def test_each_condition_refuses_alone(self):
        lines = lambda *found: replace(SALE, lines=found)  # noqa: E731
        x = Line("31", Decimal(1))
        for reason, changes in {
            Reason.DOUBT: {"sale": replace(SALE, doubt=True)},
            Reason.NOT_OPEN: {"sale": replace(SALE, open=False)},
            Reason.NO_UNIT: {"sale": replace(SALE, unit=None)},
            Reason.INCOMPLETE: {"sale": lines(x, Line(None, Decimal(1)))},
            Reason.PAUSED: {"rule": replace(RULE, paused=True)},
            Reason.PERIOD: {"rule": replace(RULE, starts_at=NOW + timedelta(seconds=1))},
            Reason.OLD_CONNECTION: {"rule": replace(RULE, holds=False)},
            Reason.OTHER_UNIT: {"rule": replace(RULE, unit=OTHER)},
            Reason.COMPATIBILITY: {"rule": replace(RULE, compatibility=Compatibility.UNKNOWN)},
            Reason.WITHOUT_X: {"sale": lines(Line("99", Decimal(1)))},
            Reason.WITH_Y: {"sale": lines(x, Line("32", Decimal(1)))},
            Reason.STOCK_UNKNOWN: {"stock": None},
            Reason.STOCK_SHORT: {"stock": Decimal("1.9999")},
        }.items():
            with self.subTest(reason=reason):
                rule, sale, stock = changes.get("rule", RULE), changes.get("sale", SALE), changes.get("stock", 5)
                verdict = judge(rule, sale, stock if stock is None else Decimal(stock), NOW)
                failed = [check.reason for check in verdict.checks if not check.passed]
                expected = [reason, Reason.STOCK_SHORT] if reason is Reason.STOCK_UNKNOWN else [reason]
                self.assertEqual(failed, expected)
                self.assertEqual(verdict.refused, reason)
        self.assertEqual({check.reason for check in judge(RULE, SALE, None, NOW).checks}, set(Reason))

    def test_what_is_not_known_never_helps(self):
        self.assertEqual(self.refused(sale=replace(SALE, lines=())), Reason.INCOMPLETE)
        for quantity in (None, Decimal(0)):
            alone = replace(SALE, lines=(Line("31", quantity),))
            self.assertEqual(self.refused(sale=alone), Reason.WITHOUT_X)
            with_y = replace(SALE, lines=(Line("31", Decimal(1)), Line("32", quantity)))
            self.assertEqual(self.refused(sale=with_y), Reason.WITH_Y)
        for stock in (Decimal(0), Decimal(-3)):
            self.assertEqual(self.refused(stock=stock), Reason.STOCK_SHORT)
        self.assertEqual(self.refused(replace(RULE, ends_at=NOW)), Reason.PERIOD)
        self.assertEqual(self.refused(replace(RULE, compatibility=Compatibility.INCOMPATIBLE)), Reason.COMPATIBILITY)

    def test_codes_are_compared_as_text(self):
        self.assertEqual(self.refused(replace(RULE, trigger="031")), Reason.WITHOUT_X)


class ChoiceTests(unittest.TestCase):
    def test_one_suggestion_and_always_the_same_whatever_the_order(self):
        first, second = sorted((uuid.uuid4(), uuid.uuid4()))
        rules = [
            replace(RULE, id=uuid.uuid4(), rule=second, priority=10),
            replace(RULE, id=uuid.uuid4(), rule=first, priority=10),
            replace(RULE, id=uuid.uuid4(), rule=uuid.uuid4(), priority=10, unit=UNIT),  # a da unidade vem antes
            replace(RULE, id=uuid.uuid4(), rule=uuid.uuid4(), priority=1, paused=True),
            replace(RULE, id=uuid.uuid4(), rule=uuid.uuid4(), priority=90),
        ]
        expected = [rules[3], rules[2], rules[1], rules[0], rules[4]]
        for seed in range(20):
            shuffled = random.Random(seed).sample(rules, len(rules))  # noqa: S311 (só embaralha o teste)
            self.assertEqual(in_order(shuffled), expected)
            verdicts = [judge(rule, SALE, Decimal(5), NOW) for rule in shuffled]
            self.assertEqual(winner(verdicts).rule, rules[2])
        self.assertIsNone(winner([judge(rules[3], SALE, Decimal(5), NOW)]))
        self.assertIsNone(winner([]))


if __name__ == "__main__":
    unittest.main()
