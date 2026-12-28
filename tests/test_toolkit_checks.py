"""CI, migrações, dívidas, estado, release gate e hook do toolkit. Testes determinísticos, sem rede."""

import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from tests.toolkit_support import Repository, finding, frozen, review, specialist
from tools.teseu import __main__ as cli
from tools.teseu import checks, gate, hook, scope
from tools.teseu.shell import Unavailable, run

SHA = "a" * 40
VERSIONS = "app/database/migrations/versions"


def runs(**changes):
    states = dict.fromkeys(checks.REQUIRED_JOBS, ("completed", "success")) | changes
    return {
        "check_runs": [
            {"id": n, "name": name, "status": status, "conclusion": conclusion}
            for n, (name, (status, conclusion)) in enumerate(states.items())
        ]
    }


def migration(revision, previous):
    return f'"""x"""\nrevision = "{revision}"\ndown_revision = {json.dumps(previous) if previous else None}\n'


class Ci(unittest.TestCase):
    def state(self, **answer):
        with mock.patch.object(checks, "gh_json", **answer):
            return checks.ci(Path(), SHA)

    def test_only_every_required_job_approved_is_a_success(self):
        first = checks.REQUIRED_JOBS[0]
        for job, expected in (
            (("completed", "success"), "success"),
            (("completed", "failure"), "failure"),
            (("completed", "cancelled"), "failure"),
            (("completed", "skipped"), "failure"),
            (("in_progress", None), "pending"),
        ):
            with self.subTest(job=job):
                self.assertEqual(self.state(return_value=runs(**{first: job}))["state"], expected)

    def test_a_job_that_did_not_run_is_missing(self):
        answer = runs()
        answer["check_runs"].pop()
        self.assertEqual(self.state(return_value=answer)["state"], "missing")
        self.assertEqual(self.state(return_value={"check_runs": []})["state"], "missing")

    def test_the_newest_run_of_a_job_counts(self):
        answer = runs()
        answer["check_runs"].insert(
            0, {"id": 99, "name": checks.REQUIRED_JOBS[0], "status": "completed", "conclusion": "failure"}
        )
        self.assertEqual(self.state(return_value=answer)["state"], "failure")

    def test_a_failure_of_github_is_unavailable(self):
        self.assertEqual(self.state(side_effect=Unavailable("fora do ar"))["state"], "unavailable")
        self.assertEqual(self.state(return_value={"message": "Not Found"})["state"], "unavailable")

    def test_a_short_commit_is_refused(self):
        with self.assertRaises(Unavailable):
            checks.ci(Path(), "abc1234")


class Tools(unittest.TestCase):
    def test_a_missing_program_and_a_slow_one_are_unavailable(self):
        with self.assertRaises(Unavailable):
            run(["programa-que-nao-existe-teseu"], Path())
        with (
            mock.patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("x", 1)),
            self.assertRaises(Unavailable),
        ):
            run(["git"], Path())


class Repo(unittest.TestCase):
    def setUp(self):
        self.repo = Repository(self)
        self.first = self.repo.commit(
            {
                f"{VERSIONS}/0001_a.py": migration("0001", None),
                f"{VERSIONS}/0002_b.py": migration("0002", "0001"),
                checks.DEBTS: "| ID | Descrição | Entrega |\n| --- | --- | --- |\n| DT-27 | Backup | 16 |\n",
            }
        )

    def migrations(self, files):
        return checks.migrations(self.repo.path, self.first, self.repo.commit(files))

    def test_a_new_migration_at_the_end_is_right(self):
        found = self.migrations({f"{VERSIONS}/0003_c.py": migration("0003", "0002")})
        self.assertEqual((found["ok"], found["tip"], len(found["added"])), (True, "0003", 1))

    def test_a_broken_chain_is_found(self):
        for text, expected in (
            (migration("0003", "0001"), "duas migrações partem"),
            (migration("0003", "0009"), "não existe"),
            (migration("0002", "0001"), "se repete"),
            ("x = 1\n", "não encontrada"),
        ):
            with self.subTest(expected=expected):
                found = self.migrations({f"{VERSIONS}/0003_c.py": text})
                self.assertIn(expected, " ".join(found["problems"]))

    def test_a_published_migration_is_not_edited_or_deleted(self):
        edited = self.migrations({f"{VERSIONS}/0002_b.py": migration("0002", "0001") + "x = 1\n"})
        self.assertIn("publicada editada", " ".join(edited["problems"]))
        deleted = self.migrations({f"{VERSIONS}/0002_b.py": None})
        self.assertIn("publicada apagada", " ".join(deleted["problems"]))

    def test_a_debt_that_left_the_table_is_not_called_solved(self):
        found = checks.debts(self.repo.path, self.first, ["DT-27", "DT-52"])
        self.assertEqual((found["DT-27"]["state"], found["DT-52"]["state"]), ("open", "absent"))
        without = self.repo.commit({checks.DEBTS: None})
        self.assertEqual(checks.debts(self.repo.path, without, ["DT-27"])["DT-27"]["state"], "unknown")

    def test_any_change_in_the_repository_is_noticed(self):
        self.repo.write({"notes.txt": "a"})
        before = checks.state(self.repo.path)
        self.assertEqual(checks.compare(before, checks.state(self.repo.path)), [])
        self.repo.write({"notes.txt": "b"})  # a mesma lista de arquivos, com outro conteúdo
        self.assertEqual(checks.compare(before, checks.state(self.repo.path)), ["o conteúdo de arquivos mudou"])
        self.repo.commit({"notes.txt": "a"})
        self.assertIn("o commit aberto mudou", checks.compare(before, checks.state(self.repo.path)))

    def test_reading_the_state_does_not_touch_the_repository(self):
        index = self.repo.path / ".git/index"
        before = index.stat().st_mtime_ns
        checks.state(self.repo.path)
        self.assertEqual(index.stat().st_mtime_ns, before)

    def test_the_command_line_tells_approved_refused_and_unknown_apart(self):
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as folder, redirect_stdout(out):
            saved = str(Path(folder) / "state.json")
            repo = ["--repo", str(self.repo.path)]
            self.assertEqual(cli.main([*repo, "state", "save", saved]), 0)
            self.assertEqual(cli.main([*repo, "state", "compare", saved]), 0)
            self.repo.write({"x.txt": "x"})
            self.assertEqual(cli.main([*repo, "state", "compare", saved]), 1)
            self.assertEqual(cli.main([*repo, "state", "compare", str(Path(folder) / "none.json")]), 2)
            self.assertEqual(cli.main([*repo, "state", "save", str(self.repo.path / "state.json")]), 2)
            self.assertEqual(cli.main([*repo, "scope", "quick", "--base", "nao-existe"]), 2)


class Gate(unittest.TestCase):
    GOOD = {"app/jobs/queue.py": "a = 1\n", "tests/test_queue.py": "b = 1\n", "docs/WORKER.md": "c\n"}

    @classmethod
    def setUpClass(cls):
        cls.repo = Repository(cls)
        cls.built = {}
        debt = "| ID | Descrição | Entrega |\n| --- | --- | --- |\n| DT-27 | Backup | 16 |\n"
        cls.first = cls.repo.commit({f"{VERSIONS}/0001_a.py": migration("0001", None), checks.DEBTS: debt})
        cls.other = cls.repo.commit({"docs/z.md": "z"})

    def deliver(self, files):
        """Uma entrega sobre a base. A mesma entrega é montada uma vez só, e o escopo dela não muda."""
        key = json.dumps(files, sort_keys=True)
        if key not in self.built:
            self.repo.git("switch", "-q", "-C", "feat/x", self.first)
            self.built[key] = scope.resolve(self.repo.path, base=self.first, head=self.repo.commit(files))
        return self.built[key]

    def gate(self, files, *, ci="success", draft=True, body="Refs #1", report="same", base_moved=False):
        found = self.deliver(files)
        answer = {
            "number": 7,
            "state": "open",
            "draft": draft,
            "body": body,
            "base": {"ref": "main", "sha": self.first},
            "head": {"ref": "feat/x", "sha": found["head_sha"]},
        }
        real, tip = gate.git, self.other if base_moved else self.first

        def fake_git(repo, *arguments):
            return f"{tip}\trefs/heads/main\n" if arguments[0] == "ls-remote" else real(repo, *arguments)

        who = [specialist(name, read=("app/jobs/queue.py",)) for name in ("security", "quality")]
        readers = {"specialists": who, "read": list(files)}
        same = review(found["head_sha"], (), "favorable_with_reservations", base=self.first, prs=[7], coverage=readers)
        given = {"same": same, "old": {**same, "identification": {**same["identification"], "head_sha": self.first}}}
        given = given.get(report)
        with (
            mock.patch.object(scope, "gh_json", return_value=answer),
            mock.patch.object(scope, "resolve", return_value={**found, "prs": [7]}),
            mock.patch.object(gate, "git", fake_git),
            mock.patch.object(checks, "ci", return_value={"state": ci, "jobs": {}, "detail": ""}),
        ):
            return gate.evaluate(self.repo.path, pulls=[7], review=given)

    def test_the_best_result_still_waits_for_people(self):
        found = self.gate(self.GOOD)
        self.assertEqual([c for c in found["checks"] if c["state"] in ("fail", "unknown")], [])
        self.assertEqual(found["ceiling"], "favorable_with_reservations")
        self.assertEqual(found["authorizes"], [])
        self.assertLessEqual({"DT-27", "DT-52", "DT-54", "DT-55"}, {c["id"] for c in found["checks"]})

    def test_each_problem_blocks(self):
        for name, options in (
            ("ci", {"ci": "failure"}),
            ("pr-7", {"draft": False}),
            ("pr-7", {"body": "Closes #1"}),
            ("pr-7", {"base_moved": True}),
            ("review", {"report": "old"}),
        ):
            with self.subTest(options=options):
                found = self.gate(self.GOOD, **options)
                self.assertEqual(found["ceiling"], "blocked")
                self.assertIn(name, [c["id"] for c in found["checks"] if c["state"] == "fail"])
        for name, files in (
            ("tests", {"app/jobs/queue.py": "a = 1\n"}),
            ("tree", {**self.GOOD, "docs/a.md": "<<<<<<< HEAD\n"}),
            ("tree", {**self.GOOD, "sub/.env": "X=1\n"}),
            ("migrations", {**self.GOOD, f"{VERSIONS}/0001_a.py": migration("0001", None) + "#\n"}),
        ):
            with self.subTest(files=name):
                found = self.gate(files)
                self.assertEqual([c["id"] for c in found["checks"] if c["state"] == "fail"], [name])

    def test_what_is_not_known_is_not_approved(self):
        for options in ({"ci": "pending"}, {"ci": "missing"}, {"ci": "unavailable"}, {"report": "none"}):
            with self.subTest(options=options):
                self.assertEqual(self.gate(self.GOOD, **options)["ceiling"], "insufficient_evidence")

    def reviewed(self, change):
        """Só a conferência do relatório: o resto do gate é o mesmo em todos os casos, e já foi conferido acima."""
        found = {**self.deliver(self.GOOD), "prs": [7]}
        readers = {"specialists": [specialist("quality", read=("app/jobs/queue.py",))], "read": list(self.GOOD)}
        item = gate._report(
            self.repo.path, change(review(found["head_sha"], base=self.first, prs=[7], coverage=readers)), found
        )
        return item["state"], item["evidence"], gate.ceiling([item, {"state": "human"}])

    def test_a_report_that_is_not_valid_never_helps(self):
        """Os seis casos da auditoria (Issue 165). Nenhum era recusado antes."""

        def changed(part, **values):
            return lambda same: {**same, part: {**same[part], **values}}

        self.deliver(self.GOOD)
        frozen(self)
        serious = finding(severity="critical", locations=[{"file": "app/jobs/queue.py", "line": 1, "quote": "a = 1"}])
        for name, change in (
            ("só o SHA", lambda same: {"identification": {"head_sha": same["identification"]["head_sha"]}}),
            ("sem parecer", lambda same: {**same, "verdict": {}}),
            ("parecer inexistente", changed("verdict", state="ótimo")),
            ("favorável com crítico confirmado", lambda same: {**same, "findings": [serious]}),
            ("outro commit", changed("identification", head_sha=self.first)),
            ("outra base", changed("identification", base_sha=self.other)),
            ("outro PR", changed("identification", prs=[8])),
            ("sem o especialista", changed("coverage", specialists=[])),
            ("arquivo que ninguém leu", changed("coverage", read=[])),
            ("o parecer do gate", changed("identification", mode="release-gate")),
            ("achados que não são lista", lambda same: {**same, "findings": "x"}),
            ("uma lista", lambda same: [same]),
            ("um texto", lambda same: "favorable"),
        ):
            with self.subTest(report=name):
                self.assertEqual(self.reviewed(change), ("fail", "invalid", "blocked"))

    def test_invalid_insufficient_and_valid_are_told_apart(self):
        self.deliver(self.GOOD)
        frozen(self)
        absent = [specialist("quality", state="timeout")]
        serious = finding(locations=[{"file": "app/jobs/queue.py", "line": 1, "quote": "a = 1"}])

        def verdict(state, **changes):
            return lambda same: {**same, **changes, "verdict": {"state": state, "reason": "x"}}

        def waiting(same):
            coverage = {**same["coverage"], "specialists": absent}
            return {**same, "coverage": coverage, "verdict": {"state": "insufficient_evidence", "reason": "x"}}

        for change, expected in (
            (lambda same: same, ("ok", "valid", "favorable_with_reservations")),
            (verdict("favorable_with_reservations"), ("ok", "valid", "favorable_with_reservations")),
            (waiting, ("unknown", "insufficient", "insufficient_evidence")),
            (verdict("blocked", findings=[serious]), ("fail", "valid", "blocked")),
            # Quem escreveu preferiu não concluir, mas o defeito grave está confirmado.
            (verdict("insufficient_evidence", findings=[serious]), ("fail", "valid", "blocked")),
            (lambda same: None, ("unknown", "absent", "insufficient_evidence")),
        ):
            with self.subTest(expected=expected):
                self.assertEqual(self.reviewed(change), expected)

    def test_a_well_formed_report_that_proves_nothing_is_not_ok(self):
        """O relatório da auditoria (Issue 179): `quick`, nada lido, ninguém chamado e nenhum achado."""
        low = {"app/util.py": "a = 1\n", "tests/test_util.py": "b = 1\n", "docs/a.md": "c\n"}
        found = {**self.deliver(low), "prs": [7]}
        frozen(self)
        nothing = {"specialists": [], "read": [], "not_read": list(low)}
        everything = {"specialists": [], "read": list(low), "not_read": []}
        for coverage, state, expected in (
            (nothing, "favorable", ("fail", "insufficient")),
            (nothing, "favorable_with_reservations", ("fail", "insufficient")),
            (nothing, "insufficient_evidence", ("unknown", "insufficient")),
            (everything, "favorable", ("ok", "valid")),
        ):
            with self.subTest(state=state, read=coverage["read"]):
                given = review(found["head_sha"], (), state, base=self.first, prs=[7], mode="quick", coverage=coverage)
                item = gate._report(self.repo.path, given, found)
                self.assertEqual((item["state"], item["evidence"]), expected)

    def test_a_repository_that_does_not_answer_is_not_a_wrong_report(self):
        with mock.patch.object(gate.report, "planned", side_effect=Unavailable("git: fora do ar")):
            self.assertEqual(self.reviewed(lambda same: same), ("unknown", "insufficient", "insufficient_evidence"))

    def test_the_command_refuses_the_same_reports(self):
        """De ponta a ponta, pelo arquivo e pelo código de saída. Só o CI, que exigiria rede, é simulado."""
        head = self.deliver(self.GOOD)["head_sha"]
        readers = {"specialists": [specialist("quality", read=("app/jobs/queue.py",))], "read": list(self.GOOD)}
        good = review(head, base=self.first, coverage=readers)
        arguments = ["--repo", str(self.repo.path), "gate", "--base", self.first, "--head", head, "--report"]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "report.json"
            for given, state in (
                (good, "ok"),
                ({"identification": {"head_sha": head}}, "fail"),
                ({**good, "verdict": {"state": "ótimo", "reason": "x"}}, "fail"),
            ):
                path.write_text(json.dumps(given), encoding="utf-8")
                out = io.StringIO()
                answer = {"state": "success", "jobs": {}, "detail": ""}
                with (
                    self.subTest(state=state),
                    redirect_stdout(out),
                    mock.patch.object(checks, "ci", return_value=answer),
                ):
                    code = cli.main([*arguments, str(path)])
                found = json.loads(out.getvalue())
                self.assertEqual([c["state"] for c in found["checks"] if c["id"] == "review"], [state])
                # Sem PR informado, o melhor é "não dá para saber" (2). Um relatório ruim reprova (1).
                self.assertEqual(code, 2 if state == "ok" else 1)


class Hook(unittest.TestCase):
    def refused(self, command, tool="Bash"):
        return hook.refusal({"tool_name": tool, "tool_input": {"command": command}})

    def test_what_a_review_never_does_is_refused(self):
        for command in (
            "git push --force",
            "git push -f origin x",
            "git push origin +x",
            "git push --force-with-lease",
            "git push origin main",
            "git push origin HEAD:main",
            "git push origin --delete x",
            "git -C /tmp/x push --force",
            "git reset --hard HEAD~1",
            "git clean -fd",
            "git rebase main",
            "git stash",
            "git worktree prune",
            "git worktree remove x",
            "git branch -D x",
            "git config --global user.name x",
            "gh pr merge 1",
            "gh pr ready 1",
            "gh pr comment 1 -b x",
            "gh issue close 1",
            "gh issue comment 1 -b x",
            "gh api -X DELETE repos/x",
            "gh api repos/x/issues -f title=x",
            "echo ok && gh pr merge 1",
            "git push \\\n --force",
            "docker compose -p bling-ai-test down",
            "alembic upgrade head",
        ):
            with self.subTest(command=command):
                self.assertIsNotNone(self.refused(command))
                self.assertIsNotNone(self.refused(command, "PowerShell"))

    def test_reading_goes_through(self):
        for command in (
            "git status --short",
            "git diff main...HEAD",
            "git log --oneline -5",
            "git worktree list",
            "git show main:app/x.py",
            "gh pr view 1 --json state",
            "gh pr checks 1",
            "gh api repos/{owner}/{repo}/pulls/1",
            "python -m tools.teseu scope quick",
            "docker ps",
        ):
            with self.subTest(command=command):
                self.assertIsNone(self.refused(command))

    def test_files_are_not_written(self):
        for tool in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
            self.assertIsNotNone(hook.refusal({"tool_name": tool, "tool_input": {"file_path": "x"}}))
        self.assertIsNone(hook.refusal({"tool_name": "Read", "tool_input": {"file_path": "x"}}))

    def test_a_script_goes_around_it(self):
        """O limite documentado: o hook lê o comando, e não o que ele faz. Não é uma cela."""
        self.assertIsNone(self.refused("python publicar.py"))

    def test_the_real_process_blocks_with_exit_code_two(self):
        # O Claude Code só bloqueia com a saída 2. Um erro comum do Python sairia com 1 e deixaria passar.
        program = str(Path(hook.__file__))
        for given, expected in (
            (json.dumps({"tool_name": "Bash", "tool_input": {"command": "git push --force"}}), 2),
            (json.dumps({"tool_name": "Bash", "tool_input": {"command": "git status"}}), 0),
            (json.dumps({"tool_name": "Bash", "tool_input": {}}), 2),
            ("isto não é JSON", 2),
            ("[]", 2),
            ("", 2),
        ):
            with self.subTest(given=given):
                done = subprocess.run([sys.executable, program], input=given.encode(), capture_output=True)  # noqa: S603
                self.assertEqual(done.returncode, expected)

    def test_the_example_is_not_active(self):
        root = Path(__file__).resolve().parents[1]
        self.assertFalse((root / ".claude/settings.json").exists())
        example = json.loads((root / "tools/teseu/hooks.example.json").read_text(encoding="utf-8"))
        self.assertEqual(list(example["hooks"]), ["PreToolUse"])


if __name__ == "__main__":
    unittest.main()
