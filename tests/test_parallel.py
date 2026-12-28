"""O executor dos testes com banco: nada fica de fora, e uma queda não passa por aprovação."""

import unittest
from collections import Counter

from tests.parallel import divide, judge


class ParallelTests(unittest.TestCase):
    def test_every_module_goes_to_one_group_and_the_groups_are_balanced(self):
        tests = Counter({f"m{number}": number for number in range(1, 21)})
        groups = divide(tests, 4)
        self.assertEqual(sorted(name for group in groups for name in group), sorted(tests))
        sizes = [sum(tests[name] for name in group) for group in groups]
        self.assertLessEqual(max(sizes) - min(sizes), 5)
        self.assertEqual(divide(tests, 4), groups)  # a mesma divisão sempre, para repetir uma falha
        self.assertEqual(divide(Counter(um=3), 4), [["um"]])

    def test_a_process_that_fell_or_ran_less_is_a_failure(self):
        ran = "Ran 3 tests in 1.0s\n\nOK\n"
        self.assertIsNone(judge(4, [(0, ran), (0, "Ran 1 test in 0.1s\n\nOK\n")]))
        self.assertIn("1 de 2", judge(6, [(0, ran), (1, ran)]))
        self.assertIn("3 testes, e existem 4", judge(4, [(0, ran)]))
        self.assertIn("0 testes", judge(3, [(0, "saiu cedo, com código zero")]))


if __name__ == "__main__":
    unittest.main()
