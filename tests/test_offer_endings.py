"""O que se pode afirmar de uma venda depois da sugestão, sem banco: cada caso cai em um lugar só."""

import unittest
import uuid
from datetime import UTC, datetime
from itertools import product
from types import SimpleNamespace

from app.integrations.destination import Refusal
from app.offers.engine import Reason
from app.offers.evaluation import Outcome
from app.offers.results import COMPARABLE, Answer, Ending, Entry, Totals, ending, is_opportunity

BOUGHT = {
    "stage": "finished",
    "doubt": False,
    "followed": True,
    "same_seller": True,
    "added_when": "after",
    "present": True,
    "moved": False,
    "complete": True,
}


def row(**changes) -> SimpleNamespace:
    return SimpleNamespace(**(BOUGHT | changes))


class EndingTests(unittest.TestCase):
    def test_each_case_by_hand(self):
        cases = [
            (Ending.INCLUDED, {}),
            (Ending.REMOVED, {"present": False}),
            (Ending.MISSING, {"present": False, "added_when": None}),
            (Ending.ALREADY, {"added_when": "before"}),
            (Ending.ALREADY, {"added_when": "before", "present": False}),
            (Ending.UNCLEAR, {"added_when": "unclear"}),
            (Ending.UNCLEAR, {"added_when": None}),
            (Ending.OTHER_SELLER, {"same_seller": False}),
            (Ending.CANCELLED, {"stage": "cancelled"}),
            (Ending.CANCELLED, {"stage": "deleted", "doubt": True}),
            (Ending.MOVED, {"moved": True}),
            (Ending.MOVED, {"moved": True, "stage": None, "doubt": None, "same_seller": None, "present": None}),
            (Ending.UNKNOWN, {"present": False, "added_when": None, "complete": False}),
            (Ending.PENDING, {"stage": "open"}),
            (Ending.UNKNOWN, {"stage": "open", "followed": False}),
            (Ending.UNKNOWN, {"stage": "unknown"}),
            (Ending.UNKNOWN, {"stage": None}),
            (Ending.UNKNOWN, {"doubt": True}),
        ]
        for expected, changes in cases:
            with self.subTest(changes=changes):
                self.assertEqual(ending(row(**changes)), expected)

    def test_only_one_combination_counts_as_included(self):
        options = {
            "stage": ("open", "finished", "cancelled", "deleted", "unknown", None),
            "doubt": (True, False),
            "followed": (True, False),
            "same_seller": (True, False),
            "added_when": ("after", "before", "unclear", None),
            "present": (True, False),
        }
        included = [
            values
            for values in product(*options.values())
            if ending(row(**dict(zip(options, values, strict=True)))) is Ending.INCLUDED
        ]
        # A conexão pode ter mudado depois: a venda já tinha terminado.
        self.assertEqual(
            {(*values[:2], *values[3:]) for values in included}, {("finished", False, True, "after", True)}
        )


def entry(end: Ending = Ending.MISSING, *answers: Answer, seen: bool = True) -> Entry:
    known = {"created_at": datetime.now(UTC), "order": "1", "unit": "Norte", "person": "Fábio", "rule": "Regra"}
    return Entry(
        uuid.uuid4(),
        **known,
        trigger="X",
        offer="Y",
        delivered=True,
        received=False,
        seen=seen,
        answers=answers,
        ending=end,
    )


class TotalsTests(unittest.TestCase):
    def test_the_denominator_leaves_out_what_is_not_known(self):
        found = Totals.of(
            [entry(end) for end in Ending]
            + [entry(Ending.INCLUDED, Answer.OFFERED), entry(Ending.MISSING, Answer.OFFERED, Answer.DISMISSED)]
            + [entry(Ending.INCLUDED, seen=False)]  # ninguém viu: não entra em nenhuma conta de venda
            + [entry(Ending.MISSING, Answer.DISMISSED, seen=False)]  # respondeu, mas a venda já tinha andado
        )
        self.assertEqual((found.emitted, found.seen), (len(Ending) + 4, len(Ending) + 2))
        self.assertEqual(found.answered_unseen, 1)
        self.assertEqual((found.included, found.comparable), (2, 5))
        self.assertEqual(found.answers, {Answer.OFFERED: 2, Answer.DISMISSED: 1})
        self.assertEqual(found.unanswered, len(Ending))
        self.assertEqual(sum(found.endings.values()), found.seen)  # cada uma em um lugar só
        self.assertEqual(COMPARABLE, {Ending.INCLUDED, Ending.REMOVED, Ending.MISSING})

    def test_nothing_is_nothing(self):
        found = Totals.of([])
        self.assertEqual((found.emitted, found.comparable, found.included, found.unanswered), (0, 0, 0, 0))

    def test_an_opportunity_is_a_sale_where_a_rule_fitted(self):
        for outcome in (Outcome.OFFERED, Outcome.SILENT, Refusal.NO_COMPUTER, "pessoa_pausou", "venda_mudou"):
            self.assertTrue(is_opportunity(outcome, None), outcome)
        self.assertTrue(is_opportunity(Outcome.NO_RULE, {Reason.STOCK_SHORT: 1}))
        for outcome in (Outcome.NO_RULE, Outcome.ALREADY, Reason.NOT_OPEN, Refusal.OLD_CONNECTION, "atrasada", None):
            self.assertFalse(is_opportunity(outcome, {Reason.WITHOUT_X: 2}), outcome)


if __name__ == "__main__":
    unittest.main()
