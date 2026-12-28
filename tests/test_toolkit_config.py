"""Configuração das skills e dos subagentes, e o harness da avaliação. Nenhum modelo é chamado aqui."""

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from tests.toolkit_support import finding
from tools.teseu import config, risk
from tools.teseu.bench import build, measure

ROOT = Path(__file__).resolve().parents[1]


class Configuration(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        for name in (".claude/skills", ".claude/agents", ".github/workflows"):
            shutil.copytree(ROOT / name, self.root / name)
        for name in ("docs", "tools", "app", "ops"):  # só para as referências; nada é copiado
            (self.root / name).mkdir()

    def change(self, name, old, new):
        path = self.root / ".claude" / name
        text = path.read_text(encoding="utf-8")
        self.assertIn(old, text)
        path.write_text(text.replace(old, new, 1), encoding="utf-8")

    def problems(self):
        return " | ".join(p for p in config.validate(self.root) if "arquivo citado" not in p)

    def test_what_is_versioned_is_valid(self):
        self.assertEqual(config.validate(ROOT), [])

    def test_the_five_skills_and_the_three_reviewers_exist(self):
        self.assertEqual({p.parent.name for p in (ROOT / ".claude/skills").glob("*/SKILL.md")}, set(config.SKILLS))
        self.assertEqual({p.stem for p in (ROOT / ".claude/agents").glob("*.md")}, set(risk.AGENTS.values()))

    def test_reviewers_only_read(self):
        for name in config.METHOD:
            fields, _ = config.frontmatter((ROOT / f".claude/agents/{name}.md").read_text(encoding="utf-8"))
            self.assertEqual({t.strip() for t in fields["tools"].split(",")}, {"Read", "Grep", "Glob"})

    def test_each_mistake_that_claude_code_hides_is_found(self):
        agent, method, orchestrator = (
            "agents/teseu-security-reviewer.md",
            "skills/teseu-security/SKILL.md",
            "skills/teseu-review/SKILL.md",
        )
        for name, old, new, expected in (
            (agent, "tools: Read, Grep, Glob\n", "", "ferramentas"),
            (agent, "Read, Grep, Glob", "Read, Grep, Glob, Bash", "ferramentas"),
            (agent, "  - teseu-security", "  - teseu-quality", "não carrega"),
            (agent, "maxTurns", "max-turns", "campo desconhecido"),
            (agent, "não confiáve", "confiáve", "não confiável"),
            (method, "name: teseu-security", "name: outra", "o nome difere"),
            (method, "---\n\n", "disable-model-invocation: true\n---\n\n", "não chega ao subagente"),
            (method, "description: Metodologia", "description: Metodologia: ", "dois-pontos"),
            (orchestrator, "disable-model-invocation: true\n", "", "só uma pessoa inicia"),
            (orchestrator, "allowed-tools: Read", "allowed-tools: Bash, Read", "libera"),
            (orchestrator, "references/report-format.md", "references/nada.md", "link quebrado"),
        ):
            with self.subTest(expected=expected, new=new):
                path = self.root / ".claude" / name
                before = path.read_text(encoding="utf-8")
                self.change(name, old, new)
                self.assertIn(expected, self.problems())
                path.write_text(before, encoding="utf-8")
        self.assertEqual(self.problems(), "")

    def test_a_missing_file_and_a_shared_setting_are_found(self):
        (self.root / ".claude/agents/teseu-ai-reviewer.md").unlink()
        (self.root / ".claude/settings.json").write_text("{}", encoding="utf-8")
        self.assertIn("subagente ausente", self.problems())
        self.assertIn("settings.json", self.problems())

    def test_a_job_renamed_in_the_ci_is_noticed(self):
        path = self.root / ".github/workflows/tests.yml"
        path.write_text(path.read_text(encoding="utf-8").replace("Vulnerabilidades", "Riscos"), encoding="utf-8")
        self.assertIn("trabalho do CI", self.problems())

    def test_the_method_keeps_what_the_project_requires(self):
        texts = {n: (ROOT / f".claude/skills/{n}/SKILL.md").read_text(encoding="utf-8") for n in config.SKILLS}
        for name, text in texts.items():
            self.assertIn("não confiáve", text, name)
        for mode in risk.MODES:
            self.assertIn(f"`{mode}`", texts["teseu-review"])
        for debt in ("DT-27", "DT-52", "DT-54", "DT-55"):
            self.assertIn(debt, texts["teseu-release-gate"])
        self.assertIn("Nenhum parecer autoriza", texts["teseu-release-gate"])


class Harness(unittest.TestCase):
    def folder(self, findings=()):
        made = tempfile.TemporaryDirectory()
        self.addCleanup(made.cleanup)
        root = Path(made.name).resolve()
        (root / "head/app").mkdir(parents=True)
        (root / "head/app/x.py").write_text("a = 1\nreturn rows\n", encoding="utf-8")
        (root / "result.json").write_text(json.dumps({"findings": list(findings)}), encoding="utf-8")
        return root

    def test_labels_that_reveal_the_answer_are_removed(self):
        for text, expected in (
            ("some a cobrança (D11-02 e D11-03).", "some a cobrança."),
            ("ver AUD-02-04 e DT-27", "ver  e "),
            ("Issue #142 e PR 138", " e "),
            ("hash d41d8cd9 e D2 ficam", "hash d41d8cd9 e D2 ficam"),
        ):
            self.assertEqual(build.scrub(text), expected)

    def test_the_prompt_does_not_reveal_the_answer(self):
        answers = json.loads((build.HERE / "answers.json").read_text(encoding="utf-8"))
        known = build.cases()
        self.assertEqual({case["id"] for case in known}, set(answers))
        for case in known:
            for arm in build.ARMS:
                text = build.prompt(Path("/x"), case, arm)
                self.assertEqual(build.scrub(text), text)
                self.assertNotIn("answers", text)
                self.assertNotIn(case["split"], text)
                for defect in answers[case["id"]]["defects"]:
                    self.assertNotIn(defect["summary"], text)

    def test_published_numbers_come_from_the_published_labels(self):
        answers = json.loads((build.HERE / "answers.json").read_text(encoding="utf-8"))
        kept = json.loads((build.HERE / "results.json").read_text(encoding="utf-8"))
        for arm, published in kept["summary"].items():
            scores = [
                measure.score(
                    [found["label"] for found in run["findings"]],
                    [defect["key"] for defect in answers[run["case"]]["defects"]],
                )
                for run in kept["runs"]
                if run["arm"] == arm
            ]
            for name, value in measure.totals(scores).items():
                with self.subTest(arm=arm, metric=name):
                    self.assertEqual(published[name], value)

    def test_both_arms_receive_the_same_material(self):
        case = build.cases()[0]
        generic, toolkit = (build.prompt(Path("/x"), case, arm) for arm in build.ARMS)
        self.assertEqual(generic[generic.index("## O material") :], toolkit[toolkit.index("## O material") :])

    def test_a_result_that_was_not_written_is_an_error(self):
        folder = self.folder()
        self.assertEqual(measure.results(folder), [])
        (folder / "result.json").unlink()
        with self.assertRaises(OSError):
            measure.results(folder)

    def test_citations_are_checked_in_the_delivered_code(self):
        folder = self.folder()
        self.assertTrue(measure.quoted(folder, finding()))
        for place in (
            {"file": "app/y.py", "line": 1, "quote": "a"},
            {"file": "../result.json", "line": 1, "quote": "{"},
        ):
            self.assertFalse(measure.quoted(folder, finding(locations=[place])))
        self.assertFalse(measure.quoted(folder, finding(locations=[])))

    def test_who_judges_does_not_see_the_origin(self):
        runs = {"r1": self.folder([finding(title="um")]), "r2": self.folder([finding(title="dois")] * 3)}
        cards, origin = measure.blind(runs, 7)
        self.assertEqual(len(cards), 4)
        self.assertNotIn("reported_by", cards[0])
        self.assertFalse(any(name in json.dumps(cards) for name in runs))
        for card in cards:
            name, index = origin[card["card"]]
            self.assertEqual(measure.results(runs[name])[index]["title"], card["title"])

    def test_the_score_counts_defects_and_not_findings(self):
        found = measure.score(["match:A", "match:A", "duplicate:A", "valid", "wrong"], ["A", "B"])
        self.assertEqual((found["found"], found["missed"], found["duplicates"]), (1, ["B"], 2))
        total = measure.totals([found])
        self.assertAlmostEqual(total["recall"], 0.5)
        self.assertAlmostEqual(total["precision"], 2 / 3)
        self.assertAlmostEqual(total["strict_precision"], 1 / 3)
        self.assertAlmostEqual(total["f1"], 4 / 7)

    def test_a_metric_without_a_denominator_is_unknown(self):
        clean = measure.totals([measure.score([], [])])
        self.assertEqual([clean[k] for k in ("precision", "recall", "f1")], [None, None, None])
        self.assertEqual(measure.totals([measure.score(["wrong"], ["A"])])["f1"], 0.0)

    def test_wrong_labels_are_refused(self):
        for labels in (["ok"], ["match:Z"]):
            with self.assertRaises(ValueError):
                measure.score(labels, ["A"])

    def test_what_was_read_outside_is_found(self):
        folder = self.folder()

        def call(name, number, **given):
            content = [{"type": "tool_use", "name": name, "input": given}]
            usage = {"output_tokens": 5}
            message = {"id": f"m{number}", "usage": usage, "content": content}
            return json.dumps({"type": "assistant", "timestamp": f"2026-01-01T00:00:0{number}Z", "message": message})

        transcript = folder / "agent-1.jsonl"
        inside = str(folder / "head" / "app" / "x.py")
        lines = [call("Read", 1, file_path=inside), call("Read", 1, file_path=inside)]
        transcript.write_text("\n".join(lines), encoding="utf-8")
        clean = measure.audit(folder, [transcript])
        self.assertEqual((clean["outside"], clean["tokens"]["output_tokens"], clean["seconds"]), ([], 5, 0))
        lines += [call("Read", 2, file_path="C:\\repo\\answers.json"), call("Bash", 3, command="git log")]
        transcript.write_text("\n".join(lines), encoding="utf-8")
        self.assertEqual(measure.audit(folder, [transcript])["outside"], ["C:\\repo\\answers.json", "git log"])


if __name__ == "__main__":
    unittest.main()
