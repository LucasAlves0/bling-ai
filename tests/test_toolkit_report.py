"""Formato do relatório, evidência conferida, junção de repetidos e coerência do parecer. Sem rede."""

import copy
import unittest

from tests.toolkit_support import Repository, finding, review
from tools.teseu import report


class Format(unittest.TestCase):
    def test_a_complete_report_passes(self):
        self.assertEqual(report.validate(review()), [])
        self.assertEqual(report.validate(review(findings=[finding()], state="blocked")), [])

    def test_each_missing_part_is_named(self):
        for key in report._TEXTS:
            found = report.validate(review(findings=[finding(**{key: " "})], state="blocked"))
            self.assertEqual(found, [f"SEC-01: {key}: ausente"])
        for part in ("identification", "validation", "verdict"):
            broken = review()
            broken[part] = {}
            self.assertTrue(report.validate(broken), part)
        self.assertIn("findings: precisa ser uma lista, mesmo vazia", report.validate(review() | {"findings": None}))

    def test_values_outside_the_scales_are_refused(self):
        for changes in (
            {"severity": "urgent"},
            {"confidence": "sure"},
            {"status": "maybe"},
            {"locations": []},
            {"id": "1"},
            {"status": "hypothesis", "confidence": "high"},
        ):
            with self.subTest(changes=changes):
                self.assertTrue(report.validate(review(findings=[finding(**changes)], state="blocked")))

    def test_repeated_identifiers_are_refused(self):
        found = report.validate(review(findings=[finding(), finding()], state="blocked"))
        self.assertTrue(any("repetido" in text for text in found))

    def test_the_text_has_every_section_and_does_not_authorize(self):
        text = report.render(review(findings=[finding(regression=True, evidence="visto por @alguem")], state="blocked"))
        for part in ("## Identificação", "## Achados (1)", "Regressão", "## Validação", "Parecer: Bloqueado"):
            self.assertIn(part, text)
        self.assertIn("não autoriza merge", text)
        self.assertNotIn("@alguem", text)  # uma menção colada notificaria a pessoa


class Verdict(unittest.TestCase):
    def allowed(self, given):
        return [
            state
            for state in report.VERDICTS
            if not report.validate({**copy.deepcopy(given), "verdict": {"state": state, "reason": "x"}})
        ]

    def test_the_verdict_is_never_better_than_the_findings(self):
        serious = finding()
        guess = finding(status="hypothesis", confidence="low")
        medium = finding(severity="medium")
        low = finding(severity="low")
        for findings, expected in (
            ([serious], ["blocked", "insufficient_evidence"]),
            ([guess], ["favorable_with_reservations", "blocked", "insufficient_evidence"]),
            ([medium], ["favorable_with_reservations", "insufficient_evidence"]),
            ([low], ["favorable", "favorable_with_reservations", "insufficient_evidence"]),
            ([], ["favorable", "favorable_with_reservations", "insufficient_evidence"]),
        ):
            with self.subTest(expected=expected):
                self.assertEqual(self.allowed(review(findings=findings)), expected)

    def test_what_was_not_tested_becomes_a_reservation(self):
        self.assertNotIn("favorable", self.allowed(review(tests_not_run=["integração com o banco"])))


class Evidence(unittest.TestCase):
    def setUp(self):
        self.repo = Repository(self)
        self.head = self.repo.commit({"app/x.py": "def read(rows):\n    return rows\n" + "\n" * 30 + "end = 1\n"})

    def problems(self, **place):
        location = {"file": "app/x.py", "line": 2, "quote": "return rows", **place}
        given = review(self.head, [finding(locations=[location])], "blocked")
        return report.validate(given, self.repo.path)

    def test_a_real_line_passes(self):
        self.assertEqual(self.problems(), [])
        self.assertEqual(self.problems(line=1, quote="def read(rows):\n  return   rows"), [])

    def test_an_invented_place_is_refused(self):
        for place, expected in (
            ({"file": "app/nada.py"}, "não existe"),
            ({"line": 900}, "fora do arquivo"),
            ({"line": 0}, "fora do arquivo"),
            ({"line": "2"}, "fora do arquivo"),
            ({"quote": "return everything"}, "não contém"),
            ({"quote": "end = 1"}, "não contém"),
            ({"quote": ""}, "sem o trecho"),
            ({"file": "../../etc/passwd"}, ""),
        ):
            with self.subTest(place=place):
                self.assertTrue(any(expected in text for text in self.problems(**place)))

    def test_what_changed_after_the_commit_does_not_count(self):
        self.repo.write({"app/x.py": "outra coisa\n"})
        self.assertEqual(self.problems(), [])


class Merge(unittest.TestCase):
    def test_the_same_defect_from_two_reviewers_becomes_one(self):
        other = finding(
            id="QUA-01",
            severity="medium",
            title="Consulta não filtra a empresa",
            locations=[{"file": "app/x.py", "line": 5, "quote": "x"}],
            reported_by=["quality"],
        )
        kept, maybe = report.merge([other, finding()])
        self.assertEqual(len(kept), 1)
        self.assertEqual((kept[0]["id"], kept[0]["severity"]), ("SEC-01", "high"))
        self.assertEqual(kept[0]["reported_by"], ["quality", "security"])
        self.assertEqual(len(kept[0]["locations"]), 2)
        self.assertEqual(maybe, [])

    def test_two_defects_in_the_same_place_stay_apart(self):
        other = finding(id="QUA-01", title="Laço infinito", root_cause="Nunca termina quando chega vazio")
        self.assertEqual(len(report.merge([finding(), other])[0]), 2)

    def test_a_far_but_similar_one_is_only_suggested(self):
        other = finding(id="QUA-01", locations=[{"file": "app/x.py", "line": 200, "quote": "x"}])
        kept, maybe = report.merge([finding(), other])
        self.assertEqual((len(kept), maybe), (2, [["SEC-01", "QUA-01"]]))

    def test_merging_does_not_change_what_was_given(self):
        given = [finding(), finding(id="QUA-01", reported_by=["quality"])]
        before = copy.deepcopy(given)
        report.merge(given)
        self.assertEqual(given, before)


if __name__ == "__main__":
    unittest.main()
