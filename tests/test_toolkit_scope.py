"""Escopo, risco e escolha de especialistas do toolkit (tools/teseu). Testes determinísticos, sem rede."""

import unittest
from pathlib import Path
from unittest import mock

from tests.toolkit_support import Repository
from tools.teseu import risk, scope
from tools.teseu.shell import Unavailable, commit, outside


def pulled(number, base, head, **changes):
    return {
        "number": number,
        "state": "open",
        "draft": True,
        "base": {"ref": base[0], "sha": base[1]},
        "head": {"ref": head[0], "sha": head[1]},
        "body": "Refs #1",
        **changes,
    }


class Choice(unittest.TestCase):
    def specialists(self, files, mode="standard", diff=""):
        return risk.choose(risk.classify(files, diff), mode)

    def test_each_subject_goes_to_who_knows_it(self):
        for files, expected in (
            (["app/access/sessions.py"], ["security"]),
            (["app/route_rules.py"], ["security"]),
            (["app/integrations/storage.py"], ["security"]),
            (["app/chat_model.py"], ["ai"]),
            (["app/assistant/memory.py"], ["ai"]),
            (["app/jobs/queue.py"], ["quality"]),
            (["app/insights/overview.py"], ["quality"]),
            (["app/database/migrations/versions/0099_x.py"], ["security", "quality"]),
            (["app/static/sales.js"], ["quality"]),
        ):
            with self.subTest(files=files):
                self.assertEqual(self.specialists(files), expected)

    def test_a_change_that_crosses_subjects_calls_all_of_them(self):
        files = ["app/access/sessions.py", "app/assistant/tools.py", "app/jobs/queue.py"]
        self.assertEqual(set(self.specialists(files)), {"security", "ai", "quality"})

    def test_a_document_calls_nobody_except_in_a_deep_review(self):
        self.assertEqual(self.specialists(["docs/SALES.md", "README.md"]), [])
        self.assertEqual(self.specialists(["docs/SALES.md"], "deep"), ["quality"])

    def test_quick_never_starts_a_subagent(self):
        self.assertEqual(self.specialists(["app/access/sessions.py", "app/jobs/queue.py"], "quick"), [])

    def test_deep_always_checks_quality(self):
        self.assertEqual(self.specialists(["app/access/sessions.py"], "deep"), ["security", "quality"])

    def test_a_removed_lock_or_policy_is_a_signal_too(self):
        diff = "--- a/app/thing.py\n+++ b/app/thing.py\n-    rows.with_for_update()\n-CREATE POLICY only_mine\n"
        triage = risk.classify(["app/thing.py"], diff)
        self.assertEqual(triage.level, "alto")
        self.assertIn("security", risk.choose(triage, "standard"))
        self.assertEqual(triage.signals, ["travas", "RLS"])

    def test_words_in_a_document_or_test_are_not_a_signal(self):
        for name in ("docs/DATABASE.md", "tests/test_x.py"):
            diff = f"--- a/{name}\n+++ b/{name}\n+CREATE POLICY only_mine\n"
            self.assertEqual(risk.classify([name], diff).signals, [])

    def test_many_low_risk_files_do_not_become_a_high_risk(self):
        self.assertEqual(risk.classify([f"tests/test_{n}.py" for n in range(100)]).level, "baixo")

    def test_the_cheapest_mode_that_still_serves_is_recommended(self):
        """A política da Issue 173: o risco decide, e não o tamanho da entrega."""
        for files, lines, expected in (
            (["docs/SALES.md"], 5000, "quick"),
            (["app/x.py", "tests/test_x.py"], 40, "quick"),
            (["app/x.py"], risk.SMALL_DIFF + 1, "standard"),
            (["app/static/sales.js"], 10, "standard"),
            (["app/routers/sales.py"], 10, "standard"),
            (["app/jobs/queue.py"], 10, "standard"),
            (["app/access/sessions.py"], 1, "deep"),
            (["app/route_rules.py"], 1, "deep"),
            (["app/database/migrations/versions/0099_x.py"], 1, "deep"),
            (["app/assistant/tools.py"], 1, "deep"),
            (["app/integrations/storage.py"], 1, "deep"),
        ):
            with self.subTest(files=files, lines=lines):
                self.assertEqual(risk.recommend(risk.classify(files), lines), expected)

    def test_saving_does_not_drop_who_is_required(self):
        triage = risk.classify(["app/access/sessions.py", "app/x.py"])
        for mode in risk.MODES:
            self.assertIn("security", risk.required(triage, mode))
        self.assertEqual((risk.choose(triage, "quick"), risk.optional(triage, "standard")), ([], ["quality"]))
        self.assertEqual(risk.optional(triage, "quick"), [])

    def test_a_weak_signal_does_not_call_another_specialist(self):
        triage = risk.classify(["app/jobs/queue.py", "requirements.txt"])
        self.assertEqual(risk.choose(triage, "standard"), ["quality"])
        self.assertEqual(risk.optional(triage, "standard"), ["security"])

    def test_no_file_is_lost_between_the_parts(self):
        files = ["app/access/x.py", "app/jobs/q.py", "docs/a.md", "tests/test_q.py"]
        found = risk.parts(files, "", ["security", "quality"])
        self.assertEqual(found["security"], ["app/access/x.py"])
        self.assertEqual(found["session"], ["docs/a.md"])
        self.assertEqual({name for names in found.values() for name in names}, set(files))

    def test_an_unknown_mode_is_refused(self):
        with self.assertRaises(ValueError):
            risk.choose(risk.classify(["app/x.py"]), "ultra")

    def test_only_the_documents_of_the_subject_are_listed(self):
        self.assertEqual(risk.documents(["app/insights/alerts.py"]), ["docs/PANEL.md"])
        everything = [pattern.replace("*", "x.py") for pattern, _, _ in risk._PATHS]
        self.assertLessEqual(len(risk.documents(everything)), risk.MAX_DOCS)


class Scope(unittest.TestCase):
    def setUp(self):
        self.repo = Repository(self)
        self.first = self.repo.commit({"app/x.py": "a = 1\n", "docs/a.md": "a\n"})
        self.repo.git("switch", "-q", "-c", "feat/x")
        self.second = self.repo.commit({"app/jobs/queue.py": "b = 1\n"})

    def resolve(self, **options):
        return scope.resolve(self.repo.path, **options)

    def test_names_become_full_commits(self):
        found = self.resolve(base="main", head="feat/x")
        self.assertEqual((found["base_sha"], found["head_sha"]), (self.first, self.second))
        self.assertEqual(found["files"], ["app/jobs/queue.py"])
        self.assertEqual(found["agents"], ["teseu-quality-reviewer"])
        self.assertTrue(found["head_is_checked_out"])

    def test_what_was_inferred_is_said(self):
        notes = " ".join(self.resolve()["notes"])
        self.assertIn("head não informado", notes)
        self.assertIn("base não informada", notes)

    def test_the_review_stops_when_the_scope_cannot_be_proven(self):
        for options in (
            {"base": "nao-existe"},
            {"base": "main", "head": "nao-existe"},
            {"base": "--output=x"},
            {"base": "feat/x"},
            {"mode": "ultra"},
        ):
            with self.subTest(options=options), self.assertRaises(scope.Unclear):
                self.resolve(**options)

    def test_without_a_base_branch_it_asks(self):
        self.repo.git("branch", "-m", "main", "trunk")
        with self.assertRaisesRegex(scope.Unclear, "sem base"):
            self.resolve()

    def test_a_base_that_moved_does_not_show_its_own_changes(self):
        self.repo.git("switch", "-q", "main")
        self.repo.commit({"app/other.py": "c = 1\n"})
        found = self.resolve(base="main", head="feat/x")
        self.assertEqual(found["files"], ["app/jobs/queue.py"])
        self.assertFalse(found["head_is_checked_out"])
        self.assertIn("a base andou", " ".join(found["notes"]))

    def test_uncommitted_work_is_said_and_left_out(self):
        self.repo.write({"app/x.py": "a = 2\n"})
        found = self.resolve(base="main")
        self.assertTrue(found["dirty"])
        self.assertNotIn("app/x.py", found["files"])

    def test_a_name_with_accents_and_spaces_survives(self):
        self.repo.commit({"docs/relatório de vendas.md": "x\n"})
        self.assertIn("docs/relatório de vendas.md", self.resolve(base="main")["files"])

    def test_the_copy_has_the_head_and_no_history(self):
        found = self.resolve(base="main")
        target = self.repo.path.parent / "copy"
        scope.export(self.repo.path, found, target)
        self.assertTrue((target / "head/app/jobs/queue.py").is_file())
        self.assertFalse((target / "head/.git").exists())
        self.assertIn("+b = 1", (target / "change.diff").read_text(encoding="utf-8"))
        with self.assertRaises(FileExistsError):
            scope.export(self.repo.path, found, target)

    def test_each_specialist_gets_only_its_part_of_the_diff(self):
        self.repo.commit({"docs/a.md": "b\n"})
        found = self.resolve(base="main")
        target = self.repo.path.parent / "parts"
        given = scope.export(self.repo.path, found, target)["parts"]
        quality, session = (Path(given[name]).read_text(encoding="utf-8") for name in ("quality", "session"))
        self.assertIn("+b = 1", quality)
        self.assertNotIn("docs/a.md", quality)
        self.assertIn("docs/a.md", session)

    def test_a_file_that_leaves_a_sensitive_folder_is_still_a_risk(self):
        self.repo.commit({"app/access/x.py": "a = 1\n" * 30})
        before = self.repo.git("rev-parse", "HEAD")
        self.repo.commit({"app/access/x.py": None, "app/other.py": "a = 1\n" * 30})
        found = self.resolve(base=before)
        self.assertEqual(found["files"], ["app/access/x.py", "app/other.py"])
        self.assertIn("security", found["required"])

    def test_a_review_shallower_than_the_risk_is_said(self):
        self.repo.commit({"app/access/x.py": "a = 1\n"})
        self.assertIn("o risco pede `deep`", " ".join(self.resolve(base="main", mode="quick")["notes"]))

    def test_nothing_is_written_inside_the_repository(self):
        with self.assertRaises(Unavailable):
            outside(self.repo.path, self.repo.path / "docs/report.md")

    def test_pull_requests_give_the_commits(self):
        answer = pulled(7, ("main", self.first), ("feat/x", self.second))
        with mock.patch.object(scope, "gh_json", return_value=answer):
            found = self.resolve(pulls=[7])
            self.assertEqual((found["base_sha"], found["head_sha"], found["prs"]), (self.first, self.second, [7]))
            with self.assertRaisesRegex(scope.Unclear, "difere do PR"):
                self.resolve(pulls=[7], head=self.first)

    def test_a_stack_out_of_order_is_refused(self):
        answers = [
            pulled(8, ("feat/x", self.second), ("feat/y", self.second)),
            pulled(7, ("main", self.first), ("feat/x", self.second)),
        ]
        with mock.patch.object(scope, "gh_json", side_effect=answers), self.assertRaisesRegex(scope.Unclear, "ordem"):
            self.resolve(pulls=[8, 7])

    def test_a_commit_that_was_not_fetched_is_said(self):
        answer = pulled(7, ("main", self.first), ("feat/x", "1" * 40))
        with (
            mock.patch.object(scope, "gh_json", return_value=answer),
            self.assertRaisesRegex(scope.Unclear, "git fetch"),
        ):
            self.resolve(pulls=[7])

    def test_a_failure_of_github_is_not_an_empty_scope(self):
        for problem in ({"side_effect": Unavailable("gh: fora do ar")}, {"return_value": {"message": "Not Found"}}):
            with mock.patch.object(scope, "gh_json", **problem), self.assertRaises(scope.Unclear):
                self.resolve(pulls=[7])

    def test_words_that_close_an_issue_are_found(self):
        body = "Refs #1. Fixes #2 e closes dono/repo#3; o prefixo #4 não fecha"
        answer = pulled(7, ("main", self.first), ("feat/x", self.second), body=body)
        with mock.patch.object(scope, "gh_json", return_value=answer):
            self.assertEqual(scope.pull(self.repo.path, 7)["closes"], [2, 3])

    def test_gates_follow_the_files(self):
        self.assertEqual(scope.gates(["app/pos/intake.py"]), ["DT-27"])
        self.assertEqual(scope.gates(["app/attachments/store.py"]), ["DT-27", "DT-52"])
        self.assertEqual(scope.gates(["app/assistant/engine.py"]), ["DT-27", "DT-54", "DT-55"])

    def test_an_option_is_never_read_as_a_reference(self):
        for name in ("", "-h", "--all"):
            with self.assertRaises(Unavailable):
                commit(self.repo.path, name)


if __name__ == "__main__":
    unittest.main()
