"""Formato, cobertura, evidência, consolidação e coerência do parecer. Testes determinísticos, sem rede."""

import copy
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from tests.toolkit_support import Repository, finding, frozen, review, specialist
from tools.teseu import __main__ as cli
from tools.teseu import report


class Format(unittest.TestCase):
    def test_a_complete_report_passes(self):
        self.assertEqual(report.validate(review()), [])
        self.assertEqual(report.validate(review(findings=[finding()], state="blocked")), [])

    def test_each_missing_part_is_named(self):
        for key in report._TEXTS:
            found = report.validate(review(findings=[finding(**{key: " "})], state="blocked"))
            self.assertEqual(found, [f"SEC-01: {key}: ausente"])
        for part in ("identification", "coverage", "validation", "verdict"):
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

    def test_no_malformed_report_becomes_an_exception(self):
        """Troca cada valor do relatório por lixo, um de cada vez. O validador recusa ou aceita, mas não quebra."""
        merged = finding(consolidated=[{"finding": finding(id="QUA-01"), "reason": "x", "confirmed_by": "y"}])
        whole = review(findings=[merged], state="blocked")
        self.assertEqual(report.validate(whole), [])

        def places(value, path=()):
            yield path
            for key in value if isinstance(value, dict) else range(len(value)) if isinstance(value, list) else ():
                yield from places(value[key], (*path, key))

        for path in places(whole):
            for junk in (None, 7, "", "x", [], [None], ["x"], {}, {"a": 1}, [[]], [{}]):
                broken = copy.deepcopy(whole) if path else junk
                if path:
                    at = broken
                    for key in path[:-1]:
                        at = at[key]
                    at[path[-1]] = junk
                with self.subTest(path=path, junk=junk):
                    self.assertIsInstance(report.validate(broken), list)

    def test_the_text_has_every_section_and_does_not_authorize(self):
        text = report.render(review(findings=[finding(regression=True, evidence="visto por @alguem")], state="blocked"))
        for part in ("## Identificação", "## Achados (1)", "Regressão", "## Cobertura", "Parecer: Bloqueado"):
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

    def test_the_gate_never_says_favorable(self):
        given = review(mode="release-gate", coverage={"specialists": []})
        self.assertNotIn("favorable", self.allowed(given))

    def test_what_was_not_tested_becomes_a_reservation(self):
        self.assertNotIn("favorable", self.allowed(review(tests_not_run=["integração com o banco"])))


class Coverage(unittest.TestCase):
    """Quem precisava olhar, quem olhou e o que ficou sem ler (Issue 166)."""

    @classmethod
    def setUpClass(cls):
        cls.repo = Repository(cls)
        cls.base = cls.repo.commit({"docs/a.md": "a\n"})
        cls.head = cls.repo.commit({"app/access/x.py": "a = 1\n", "docs/a.md": "b\n"})  # exige segurança
        cls.repo.git("switch", "-q", "-c", "docs", cls.base)
        cls.document = cls.repo.commit({"docs/a.md": "c\n"})
        frozen(cls)

    def problems(self, state="favorable_with_reservations", head=None, mode="deep", **coverage):
        read = ("app/access/x.py",)
        both = [specialist(read=read), specialist("quality", read=read)]
        given = {"specialists": both, "read": ["docs/a.md"], **coverage}
        return report.validate(
            review(head or self.head, state=state, base=self.base, mode=mode, coverage=given), self.repo.path
        )

    def test_a_complete_review_can_be_favorable(self):
        self.assertEqual(self.problems("favorable"), [])
        one = [specialist(read=("app/access/x.py",))]
        self.assertEqual(self.problems(mode="standard", specialists=one), [])

    def test_a_required_specialist_that_did_not_deliver_blocks_a_favorable_verdict(self):
        for state in ("failed", "timeout", "unavailable", "no_evidence", "not_run"):
            absent = [specialist(state=state), specialist("quality", read=("app/access/x.py",))]
            with self.subTest(state=state):
                for verdict in ("favorable", "favorable_with_reservations"):
                    self.assertIn("insufficient_evidence", " ".join(self.problems(verdict, specialists=absent)))
                self.assertEqual(self.problems("insufficient_evidence", specialists=absent), [])

    def test_what_is_required_is_calculated_and_not_believed(self):
        for listed in ([], [specialist("quality")], [specialist(required=False), specialist("quality")]):
            with self.subTest(listed=listed):
                found = " ".join(self.problems(specialists=listed, read=["docs/a.md", "app/access/x.py"]))
                self.assertIn("a triagem exige `security`", found)

    def test_each_mode_asks_for_its_own(self):
        read = ["app/access/x.py", "docs/a.md"]
        # `quick` não chama ninguém: em um risco alto, a falta fica dita e o parecer não é favorável.
        waiting = [specialist(state="not_run")]
        self.assertTrue(self.problems(mode="quick", specialists=waiting, read=read))
        self.assertEqual(self.problems("insufficient_evidence", mode="quick", specialists=waiting, read=read), [])
        self.assertIn("quick não chama", " ".join(self.problems(mode="quick")))
        document = {"head": self.document, "read": ["docs/a.md"], "specialists": []}
        for mode in ("quick", "standard"):
            self.assertEqual(self.problems("favorable", mode=mode, **document), [])
        self.assertIn("exige `quality`", " ".join(self.problems(mode="deep", **document)))

    def test_a_review_shallower_than_the_risk_has_a_reservation(self):
        one = [specialist(read=("app/access/x.py",))]
        self.assertIn(
            "favorable_with_reservations", " ".join(self.problems("favorable", mode="standard", specialists=one))
        )

    def test_an_optional_specialist_does_not_block_and_its_failure_is_a_reservation(self):
        read = ("app/access/x.py",)
        for state, best in (("completed", "favorable"), ("not_run", "favorable"), ("timeout", None)):
            extra = [
                specialist(read=read),
                specialist("quality", read=read),
                specialist("ai", state=state, required=False, read=read),
            ]
            with self.subTest(state=state):
                self.assertEqual(self.problems("favorable", specialists=extra) == [], best == "favorable")
                self.assertEqual(self.problems(specialists=extra), [])

    def test_a_file_nobody_mentions_is_noticed(self):
        self.assertIn("docs/a.md", " ".join(self.problems(read=[])))
        self.assertEqual(self.problems(read=["docs/"]), [])
        self.assertEqual(self.problems(read=[], not_read=["docs/a.md"]), [])
        self.assertTrue(self.problems("favorable", read=[], not_read=["docs/a.md"]))

    def test_incomplete_declarations_are_refused(self):
        for item in (
            specialist("marketing"),
            {**specialist(), "required": "sim"},
            {**specialist(), "state": "ok"},
            {**specialist(), "read": []},
            {**specialist(state="failed"), "detail": " "},
        ):
            with self.subTest(item=item):
                self.assertTrue(
                    report.validate(review(coverage={"specialists": [item]}, state="insufficient_evidence"))
                )
        self.assertTrue(report.validate(review(coverage={"specialists": [specialist(), specialist()]})))

    def test_free_text_does_not_replace_the_structure(self):
        given = review(limitations=["teseu-security-reviewer não respondeu"])
        del given["coverage"]
        self.assertTrue(report.validate(given))


class Sufficiency(unittest.TestCase):
    """Um relatório bem formado ainda pode não provar nada: sem leitura não há parecer favorável (Issue 179)."""

    LOW = ("app/util.py", "docs/a.md", "tests/test_util.py")
    MEDIUM = ("app/jobs/queue.py", "docs/WORKER.md", "tests/test_queue.py")

    @classmethod
    def setUpClass(cls):
        cls.repo = Repository(cls)
        cls.base = cls.repo.commit({"docs/z.md": "z\n", "app/old.py": "a = 1\n"})
        cls.heads = {}
        for name, files in {
            "low": dict.fromkeys(cls.LOW, "a = 1\n"),
            "medium": dict.fromkeys(cls.MEDIUM, "a = 1\n"),
            "docs": {"docs/a.md": "a\n", "docs/b.md": "b\n"},
            "unknown": {"scripts/x.sh": "ls\n", "docs/a.md": "a\n"},
            "deleted": {"app/old.py": None},
        }.items():
            cls.repo.git("switch", "-q", "-C", name, cls.base)
            cls.heads[name] = cls.repo.commit(files)
        cls.heads["empty"] = cls.base
        frozen(cls)

    def examine(self, head="low", mode="quick", specialists=(), state="favorable_with_reservations", **coverage):
        coverage = {"specialists": list(specialists), **coverage}
        given = review(self.heads[head], state=state, base=self.base, mode=mode, coverage=coverage)
        return report.examine(given, self.repo.path)

    def outcome(self, *arguments, **options):
        """O melhor parecer que o validador aceita para a mesma cobertura; `None` se o relatório está errado."""
        found = [
            state
            for state in ("favorable", "favorable_with_reservations", "insufficient_evidence")
            if self.examine(*arguments, state=state, **options).ok
        ]
        return found[0] if found else None

    def quality(self, *read, **options):
        return [specialist("quality", read=read, **options)]

    def test_the_report_of_the_audit(self):
        """Nada lido, tudo em `not_read`, ninguém chamado, nenhum achado, em `quick`."""
        found = self.examine(read=[], not_read=list(self.LOW))
        self.assertEqual(found.problems, [])  # a forma está certa
        self.assertIn("nenhum arquivo da mudança foi lido", " ".join(found.lacking))
        self.assertIn("insufficient_evidence", " ".join(found.verdict))
        self.assertEqual(self.outcome(read=[], not_read=list(self.LOW)), "insufficient_evidence")

    def test_no_mode_is_favorable_without_reading(self):
        every = list(self.MEDIUM)
        for mode in report.REVIEWS:
            waiting = self.quality(state="not_run")
            with self.subTest(mode=mode):
                self.assertEqual(
                    self.outcome("medium", mode, waiting, read=[], not_read=every), "insufficient_evidence"
                )
        self.assertEqual(self.outcome(mode="release-gate", read=[], not_read=list(self.LOW)), "insufficient_evidence")
        self.assertEqual(self.outcome(mode="release-gate", read=["docs/z.md"]), "insufficient_evidence")
        self.assertEqual(self.outcome(mode="release-gate", read=["app/util.py"]), "favorable_with_reservations")
        # Sem repositório não dá para refazer a conta, mas não ler nada continua não provando nada.
        nothing = review(coverage={"specialists": []})
        self.assertIn("nenhum arquivo", " ".join(report.examine(nothing).lacking))

    def test_a_complete_reading_is_enough_in_each_mode(self):
        self.assertEqual(self.outcome(read=list(self.LOW)), "favorable")
        self.assertEqual(self.outcome("deleted", read=["app/old.py"]), "favorable")
        one = self.quality("app/jobs/queue.py")
        rest = list(self.MEDIUM[1:])
        for mode in ("standard", "deep"):
            with self.subTest(mode=mode):
                self.assertEqual(self.outcome("medium", mode, one, read=rest), "favorable")

    def test_quick_reads_the_whole_diff(self):
        for name in self.LOW:
            rest = [other for other in self.LOW if other != name]
            with self.subTest(unread=name):
                self.assertEqual(self.outcome(read=rest, not_read=[name]), "insufficient_evidence")

    def test_a_partial_reading_depends_on_the_risk_of_what_is_missing(self):
        code, document, test = self.MEDIUM
        for mode, read, unread, best in (
            ("standard", [code, document], [test], "favorable_with_reservations"),
            ("standard", [document, test], [code], "insufficient_evidence"),
            ("deep", [code, test], [document], "favorable_with_reservations"),
            ("deep", [code, document], [test], "insufficient_evidence"),
        ):
            with self.subTest(mode=mode, unread=unread):
                self.assertEqual(self.outcome("medium", mode, self.quality(*read), read=[], not_read=unread), best)
        # O que a triagem não conhece não é tratado como documento.
        one = self.quality("docs/a.md")
        self.assertEqual(self.outcome("unknown", "deep", one, not_read=["scripts/x.sh"]), "insufficient_evidence")
        self.assertEqual(
            self.outcome("docs", "standard", read=["docs/a.md"], not_read=["docs/b.md"]), "favorable_with_reservations"
        )

    def test_an_exclusion_needs_a_reason_and_leaves_a_reservation(self):
        def without(*names, reason="Gerado por ferramenta"):
            return [{"file": name, "reason": reason} for name in names]

        document = "docs/a.md"
        rest = [name for name in self.LOW if name != document]
        self.assertEqual(self.outcome(read=rest, excluded=without(document)), "favorable_with_reservations")
        self.assertIsNone(self.outcome(read=rest, excluded=without(document, reason=" ")))
        self.assertIsNone(self.outcome(read=list(self.LOW), excluded=without("docs/z.md")))  # não está no diff
        self.assertIsNone(self.outcome(read=list(self.LOW), excluded=without(document)))  # lido e excluído
        for junk in (None, "x", ["docs/a.md"], [{}], [{"file": 7, "reason": "x"}]):
            with self.subTest(junk=junk):
                self.assertIsNone(self.outcome(read=rest, excluded=junk))
        # Um motivo não substitui a leitura: nem de tudo, nem do que tem risco.
        self.assertEqual(self.outcome(read=[], excluded=without(*self.LOW)), "insufficient_evidence")
        code, *others = self.MEDIUM
        for mode in ("standard", "deep"):
            one = self.quality(*others)
            self.assertEqual(self.outcome("medium", mode, one, excluded=without(code)), "insufficient_evidence")

    def test_an_empty_diff_is_said_and_never_favorable(self):
        for mode in report.REVIEWS:
            everyone = [specialist("quality", state="not_run")] if mode == "deep" else []
            with self.subTest(mode=mode):
                self.assertEqual(self.outcome("empty", mode, everyone), "insufficient_evidence")
                found = self.examine("empty", mode, specialists=everyone)
                self.assertEqual(
                    (found.problems, found.lacking[:1]), ([], ["nenhum arquivo mudou entre a base e o head"])
                )

    def test_contradictory_or_impossible_declarations_are_refused(self):
        every = list(self.LOW)
        for expected, coverage in (
            ("lido e não lido", {"read": every, "not_read": ["app/util.py"]}),
            ("lido e não lido", {"read": [*every, "docs/z.md"], "not_read": ["docs/z.md"]}),
            ("não existe", {"read": [*every, "app/inventado.py"]}),
            ("não existe", {"read": [*every, "inventada/"]}),
            ("não existe", {"read": every, "not_read": ["app/inventado.py"]}),
        ):
            with self.subTest(coverage=coverage):
                self.assertIn(expected, " ".join(self.examine(**coverage).problems))
        contradiction = self.examine(
            "medium", "standard", specialists=self.quality(*self.MEDIUM), not_read=[self.MEDIUM[0]]
        )
        self.assertIn("lido e não lido", " ".join(contradiction.problems))
        # Uma pasta e a exceção dela não se contradizem: vale o nome mais exato.
        self.assertEqual(self.outcome(read=["app/", "tests/"], not_read=["docs/a.md"]), "insufficient_evidence")
        found = self.examine("medium", "standard", specialists=self.quality("app/", "docs/"), not_read=["tests/"])
        self.assertTrue(found.ok)
        found = self.examine(
            "medium", "standard", specialists=self.quality("app/", "docs/", "tests/"), not_read=["app/jobs/queue.py"]
        )
        self.assertEqual(found.problems, [])
        self.assertIn("app/jobs/queue.py", " ".join(found.lacking))

    def test_a_required_specialist_has_to_read_the_change(self):
        elsewhere = self.quality("docs/z.md")
        for mode in ("standard", "deep"):
            with self.subTest(mode=mode):
                self.assertEqual(
                    self.outcome("medium", mode, elsewhere, read=list(self.MEDIUM)), "insufficient_evidence"
                )

    def test_quick_does_not_start_asking_for_specialists(self):
        self.assertEqual(self.examine(read=list(self.LOW)).lacking, [])

    def test_the_text_says_what_was_read_and_that_it_is_a_declaration(self):
        given = review(
            self.heads["low"],
            base=self.base,
            mode="quick",
            state="favorable_with_reservations",
            coverage={
                "specialists": [],
                "read": ["app/util.py"],
                "excluded": [{"file": "docs/a.md", "reason": "Só texto"}],
            },
        )
        text = report.render(given)
        for part in ("Lidos pela sessão: app/util.py", "docs/a.md (Só texto)", "declarou"):
            self.assertIn(part, text)


class Evidence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.repo = Repository(cls)
        cls.base = cls.repo.commit({"docs/a.md": "a"})
        cls.head = cls.repo.commit({"app/x.py": "def read(rows):\n    return rows\n" + "\n" * 30 + "end = 1\n"})
        cls.repo.write({"app/x.py": "outra coisa\n"})  # no disco, e fora do commit: não pode contar
        frozen(cls)

    def problems(self, **place):
        location = {"file": "app/x.py", "line": 2, "quote": "return rows", **place}
        reader = [specialist("quality")]
        given = review(
            self.head, [finding(locations=[location])], "blocked", base=self.base, coverage={"specialists": reader}
        )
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
            ({"file": "../../etc/passwd"}, "dentro do repositório"),
            ({"file": "/etc/passwd"}, "dentro do repositório"),
            ({"file": "C:/x"}, "dentro do repositório"),
            ({"file": ":(top)app/x.py"}, "dentro do repositório"),
            ({"file": "app/../app/x.py"}, "dentro do repositório"),
        ):
            with self.subTest(place=place):
                self.assertTrue(any(expected in text for text in self.problems(**place)))

    def test_what_changed_after_the_commit_does_not_count(self):
        self.assertEqual((self.repo.path / "app/x.py").read_text(encoding="utf-8"), "outra coisa\n")
        self.assertEqual(self.problems(), [])
        self.assertIn("não contém", " ".join(self.problems(line=1, quote="outra coisa")))


class Merge(unittest.TestCase):
    """Reunir não é concluir: a semelhança sugere, e só uma decisão escrita consolida (Issue 168)."""

    READ = finding(
        title="Leitura de vendas sem filtro de empresa",
        root_cause="A consulta de vendas não usa a empresa da sessão",
        evidence="E1",
    )
    WRITE = finding(
        id="QUA-01",
        severity="medium",
        title="Gravação de vendas sem filtro de empresa",
        root_cause="A gravação de vendas não usa a empresa da sessão",
        evidence="E2",
        locations=[{"file": "app/x.py", "line": 9, "quote": "y"}],
        reported_by=["quality"],
    )

    def merge(self, *findings, decisions=()):
        return report.merge({f"r{number}.json": [one] for number, one in enumerate(findings)}, decisions)

    def decision(self, **changes):
        return {
            "keep": "SEC-01",
            "merge": ["QUA-01"],
            "reason": "A mesma consulta",
            "confirmed_by": "revisão",
        } | changes

    def test_similar_words_on_near_lines_do_not_erase_a_defect(self):
        found = self.merge(self.READ, self.WRITE)
        self.assertEqual([one["id"] for one in found["findings"]], ["SEC-01", "QUA-01"])
        self.assertEqual([one["evidence"] for one in found["findings"]], ["E1", "E2"])
        pair = found["possible_duplicates"][0]
        self.assertEqual((pair["ids"], pair["lines_apart"]), (["SEC-01", "QUA-01"], 7))

    def test_a_duplicate_is_joined_by_a_decision_and_keeps_everything(self):
        found = self.merge(self.READ, self.WRITE, decisions=[self.decision()])
        (kept,) = found["findings"]
        (inside,) = kept["consolidated"]
        self.assertEqual((inside["reason"], inside["confirmed_by"]), ("A mesma consulta", "revisão"))
        for key, value in self.WRITE.items():
            self.assertEqual(inside["finding"][key], value)
        self.assertEqual(inside["finding"]["origin"], {"source": "r1.json", "id": "QUA-01"})
        self.assertEqual(found["possible_duplicates"], [])
        text = report.render(review(findings=[kept], state="blocked"))
        for part in ("Consolida QUA-01", "app/x.py:9", "A mesma consulta", "Confirmado por revisão"):
            self.assertIn(part, text)

    def test_joining_does_not_hide_the_severity(self):
        kept = self.merge(self.READ, self.WRITE, decisions=[self.decision(keep="QUA-01", merge=["SEC-01"])])["findings"]
        self.assertEqual(kept[0]["severity"], "medium")
        self.assertEqual(report.strongest(review(findings=kept)), "blocked")
        self.assertTrue(report.validate(review(findings=kept, state="favorable_with_reservations")))

    def test_a_decision_that_cannot_be_traced_is_refused(self):
        for changes in (
            {"reason": " "},
            {"confirmed_by": None},
            {"merge": []},
            {"merge": ["SEC-01"]},
            {"merge": ["QUA-09"]},
            {"keep": "SEC-09"},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.merge(self.READ, self.WRITE, decisions=[self.decision(**changes)])
        with self.assertRaises(ValueError):
            self.merge(self.READ, self.WRITE, decisions=[self.decision(), self.decision()])
        kept = self.merge(self.READ, self.WRITE, decisions=[self.decision()])["findings"]
        del kept[0]["consolidated"][0]["reason"]
        self.assertIn("sem `reason`", " ".join(report.validate(review(findings=kept, state="blocked"))))

    def test_two_reviewers_may_use_the_same_number(self):
        found = self.merge(self.READ, {**self.WRITE, "id": "SEC-01"}, {**self.WRITE, "id": "SEC-02"})["findings"]
        self.assertEqual(len({one["id"] for one in found}), 3)
        self.assertEqual(sorted(one["origin"]["id"] for one in found), ["SEC-01", "SEC-01", "SEC-02"])

    def test_what_has_nothing_in_common_is_not_suggested(self):
        other = finding(id="QUA-01", title="Laço infinito", root_cause="Nunca termina quando chega vazio")
        self.assertEqual(self.merge(self.READ, other)["possible_duplicates"], [])

    def test_merging_does_not_change_what_was_given(self):
        before = copy.deepcopy([self.READ, self.WRITE])
        self.merge(self.READ, self.WRITE, decisions=[self.decision()])
        self.assertEqual([self.READ, self.WRITE], before)

    def test_the_command_reads_everything_from_the_standard_input(self):
        """A revisão não pode gravar arquivos: é assim que ela junta o que os especialistas devolveram."""
        whole = {"sources": {"security": {"findings": [self.READ]}, "quality": [self.WRITE]}}
        for given, code, count in (
            (whole, 0, 2),
            ({**whole, "decisions": [self.decision()]}, 0, 1),
            ({**whole, "decisions": [self.decision(reason="")]}, 1, 0),
            ([self.READ], 2, 0),
            ({"sources": {"security": "nada"}}, 2, 0),
        ):
            out = io.StringIO()
            entry = mock.Mock(buffer=io.BytesIO(json.dumps(given).encode()))
            with self.subTest(code=code, count=count), redirect_stdout(out), mock.patch("sys.stdin", entry):
                self.assertEqual(cli.main(["merge", "-"]), code)
            found = json.loads(out.getvalue()).get("findings", [])
            self.assertEqual(len(found), count)
            self.assertLessEqual({one["origin"]["source"] for one in found}, {"security", "quality"})

    def test_the_command_reads_the_decisions(self):
        with tempfile.TemporaryDirectory() as folder:
            names = [str(Path(folder) / name) for name in ("a.json", "b.json", "decisions.json", "bad.json")]
            for name, value in zip(
                names,
                ({"findings": [self.READ]}, [self.WRITE], [self.decision()], [self.decision(reason="")]),
                strict=True,
            ):
                Path(name).write_text(json.dumps(value), encoding="utf-8")
            for more, code, count in (([], 0, 2), (["--confirm", names[2]], 0, 1), (["--confirm", names[3]], 1, None)):
                out = io.StringIO()
                with self.subTest(more=more), redirect_stdout(out):
                    self.assertEqual(cli.main(["merge", *names[:2], *more]), code)
                self.assertEqual(len(json.loads(out.getvalue()).get("findings", [])), count or 0)


if __name__ == "__main__":
    unittest.main()
