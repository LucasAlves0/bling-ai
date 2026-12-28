"""Contenção, congelamento e evidência da avaliação (Issues 169, 170 e 171). Nenhum modelo é chamado."""

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from tests.toolkit_support import Repository
from tools.teseu.bench import __main__ as cli
from tools.teseu.bench import build, contain, evidence, freeze, guard, measure
from tools.teseu.shell import Unavailable

INSIDE, OUTSIDE, UNKNOWN = contain.INSIDE, contain.OUTSIDE, contain.UNKNOWN


def shortcut(link: Path, target: Path) -> None:
    """Uma junção no Windows, que não pede privilégio, e um atalho nos outros."""
    if contain.WINDOWS:
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)  # noqa: S603, S607
    else:
        link.symlink_to(target, target_is_directory=True)


class Folder(unittest.TestCase):
    def setUp(self):
        made = tempfile.TemporaryDirectory()
        self.addCleanup(made.cleanup)
        self.top = Path(made.name).resolve()
        self.root = self.top / "r1"
        (self.root / "head/app").mkdir(parents=True)
        (self.root / "head/app/x.py").write_text("a = 1\n", encoding="utf-8")
        # O outro braço, com um nome que começa igual.
        (self.top / "r1-outro").mkdir()
        (self.top / "r1-outro/answers.json").write_text("{}", encoding="utf-8")


class Containment(Folder):
    def test_the_place_is_decided_by_the_path_and_not_by_its_text(self):
        root, cwd = self.root, str(self.root / "head")
        for path, start, expected in (
            (str(root / "head/app/x.py"), None, INSIDE),
            (str(root), None, INSIDE),
            ("app/x.py", cwd, INSIDE),
            ("../change.diff", cwd, INSIDE),
            ("app/../../PROMPT.md", cwd, INSIDE),
            (str(root / "head/nada.py"), None, INSIDE),
            (str(self.top / "r1-outro/answers.json"), None, OUTSIDE),  # o irmão com o mesmo começo
            (f"{root}{os.sep}..{os.sep}r1-outro{os.sep}answers.json", None, OUTSIDE),
            ("../../r1-outro/answers.json", cwd, OUTSIDE),
            ("..", str(root), OUTSIDE),
            (str(self.top), None, OUTSIDE),
            ("app/x.py", str(self.top), OUTSIDE),
            ("app/x.py", None, UNKNOWN),
            ("", cwd, UNKNOWN),
            ("~/x", cwd, UNKNOWN),
            ("$HOME/x", cwd, UNKNOWN),
            ("%USERPROFILE%/x", cwd, UNKNOWN),
            ("a\0b", cwd, UNKNOWN),
        ):
            with self.subTest(path=path, start=start):
                self.assertEqual(contain.where(root, path, start), expected)

    def test_a_shortcut_that_leaves_is_followed_and_reported(self):
        shortcut(self.root / "atalho", self.top / "r1-outro")
        self.assertEqual(contain.where(self.root, str(self.root / "atalho/answers.json")), OUTSIDE)
        self.assertEqual(contain.links(self.root), ["atalho"])
        self.assertEqual(measure.audit(self.root, [])["unproven"][0], "atalho na pasta: atalho")
        with self.assertRaises(Unavailable):
            freeze.tree(self.root)

    def test_a_folder_reached_by_a_shortcut_is_the_same_folder(self):
        shortcut(self.top / "entrada", self.root)
        self.assertEqual(contain.where(self.top / "entrada", str(self.root / "head/app/x.py")), INSIDE)
        self.assertEqual(contain.where(self.root, str(self.top / "entrada/head/app/x.py")), INSIDE)

    @unittest.skipUnless(contain.WINDOWS, "regras de caminho do Windows")
    def test_windows_paths(self):
        whole = str(self.root / "head/app/x.py")
        for path, expected in (
            (whole.upper(), INSIDE),
            (whole.replace("\\", "/"), INSIDE),
            (f"/{whole[0].lower()}/{whole[3:]}".replace("\\", "/"), INSIDE),  # a forma do Git Bash
            ("C:head", UNKNOWN),
            ("\\\\servidor\\pasta\\x", OUTSIDE),
            (f"\\\\?\\{self.top}\\r1-outro\\answers.json", OUTSIDE),
        ):
            with self.subTest(path=path):
                self.assertEqual(contain.where(self.root, path), expected)

    def test_a_windows_path_read_in_another_system_is_not_known(self):
        with mock.patch.object(contain, "WINDOWS", False):
            for path in ("C:\\r1\\x.py", "\\\\servidor\\x", "head\\app\\x.py"):
                self.assertEqual(contain.where(self.root, path, str(self.root)), UNKNOWN)

    def test_a_root_that_does_not_exist_proves_nothing(self):
        self.assertEqual(contain.where(self.top / "nada", str(self.top / "nada/x")), UNKNOWN)

    def test_each_tool_is_judged_by_what_it_opens(self):
        cwd = str(self.root)
        for tool, given, expected in (
            ("Read", {"file_path": "head/app/x.py"}, INSIDE),
            ("Read", {}, UNKNOWN),
            ("Grep", {"pattern": "../x"}, INSIDE),  # o padrão do Grep é o texto procurado
            ("Grep", {"pattern": "x", "path": ".."}, OUTSIDE),
            ("Grep", {"pattern": "x", "glob": "../r1-outro/*"}, OUTSIDE),
            ("Glob", {"pattern": "**/*.py"}, INSIDE),
            ("Glob", {"pattern": "../r1-outro/*"}, OUTSIDE),
            ("Glob", {"pattern": "head/*/../../../r1-outro/*"}, UNKNOWN),
            ("Glob", {"pattern": str(self.top / "**")}, OUTSIDE),
            ("WebFetch", {"url": "https://exemplo.invalid"}, OUTSIDE),
            ("mcp__algo__ler", {"id": 1}, UNKNOWN),
            ("Bash", {"command": "cat head/app/x.py"}, UNKNOWN),  # o texto nunca prova que ficou
            ("Bash", {"command": "cat ../r1-outro/answers.json"}, OUTSIDE),
            ("Bash", {"command": "cd head && cat ../change.diff"}, UNKNOWN),
            ("Bash", {"command": "cd head && cat ../../r1-outro/x"}, OUTSIDE),
            ("Bash", {"command": "echo 2025-12-01..2025-12-31 ..."}, UNKNOWN),
            ("Bash", {"command": "git log"}, OUTSIDE),
            ("PowerShell", {"command": f'Get-Content "{self.top / "r1-outro/answers.json"}"'}, OUTSIDE),
        ):
            with self.subTest(tool=tool, given=given):
                self.assertEqual(contain.judge(self.root, tool, given, cwd)[0], expected)
        self.assertEqual(contain.judge(self.root, "Grep", {"pattern": "x"}, str(self.top))[0], OUTSIDE)


class Patterns(Folder):
    """Um padrão só é `inside` se o confinamento puder ser demonstrado (Issue 180). Nenhum destes é executado."""

    def place(self, pattern, cwd=None, tool="Glob"):
        given = {"pattern": pattern} if tool == "Glob" else {"pattern": "x", "glob": pattern}
        return contain.judge(self.root, tool, given, str(cwd or self.root))[0]

    def check(self, expected, *patterns, **options):
        for pattern in patterns:
            with self.subTest(pattern=pattern):
                self.assertEqual(self.place(pattern, **options), expected)

    def test_patterns_that_stay_are_still_inside(self):
        self.check(
            INSIDE,
            "head/app/x.py",
            "*",
            "*.py",
            "**/*.py",
            "head/**/x.py",
            "head/app/?.py",
            "head/[a-z]*/x.py",
            "**/*.{py,js}",
            "{head,tests}/**/*.{py,{ts,tsx}}",
            "**/test..py",  # os pontos são do nome
            "head/../head/*.py",  # `..` antes do curinga se resolve
            "../r1/head/*.py",
            "./**",
            str(self.root / "head") + "/**",
        )
        self.check(INSIDE, "../change.*", "*/x.py", cwd=self.root / "head")

    def test_going_up_after_a_wildcard_is_not_proven(self):
        self.check(
            UNKNOWN,
            "*/../../r1-outro/*",  # o padrão da auditoria
            "**/../../r1-outro/*",
            "*/../x",
            "**/..",
            "?/../../x",
            "[a-z]*/../../x",
            "head/*/../../../r1-outro/*",
            "head/**/../../..",
            "*/./../x",
            "*//../x",
        )

    def test_a_pattern_that_starts_outside_is_outside(self):
        self.check(
            OUTSIDE,
            "../r1-outro/*",
            "../*",
            "..",
            "head/../../*",
            "../r1*/answers.json",  # `../r1` é a própria pasta, e `../r1*` também é a vizinha
            "../r?/x",
            "../*/../r1/x",
            str(self.top) + "/**",
            str(self.top / "r1-outro/answers.json"),
        )
        # Não é teoria: o padrão encontra mesmo o arquivo da outra execução.
        self.assertEqual([path.parent.name for path in self.top.glob("r1*/answers.json")], ["r1-outro"])

    def test_each_alternative_counts(self):
        self.check(OUTSIDE, "{head,../r1-outro}/*", "{/etc,head}/*", "head/{app,../..}/*", ".{.,x}/r1-outro/*")
        self.check(UNKNOWN, "{*,x}/{..,app}/*", "{a", "a}", "{1..3}/x", "{a,b}" * 12)

    def test_what_may_mean_two_dots_is_not_proven(self):
        self.check(
            UNKNOWN, "@(..)/x", "*(.)/x", "[.][.]/x", ".*/x", ".?/x", "?./x", "[!a][!b]/x", "a[/]../x", "*/.. /x"
        )
        self.check(UNKNOWN, "~/*", "$HOME/*", "%USERPROFILE%/*", "**/$ACIMA/x", "a\0b*", "\\.\\./x")

    def test_the_glob_of_a_search_follows_the_same_rule(self):
        self.check(INSIDE, "*.py", "**/*.{ts,tsx}", "*.py,*.js", "*.py *.js", "!*.md", tool="Grep")
        self.check(OUTSIDE, "../r1-outro/*", "*.py,../r1-outro/*", "*.py ../r1-outro/*", tool="Grep")
        self.check(UNKNOWN, "*/../../x", tool="Grep")
        self.check(INSIDE, "", tool="Grep")

    def test_a_shortcut_that_leaves_makes_a_search_unproven(self):
        link = self.root / "head/atalho"
        shortcut(link, self.top / "r1-outro")
        self.check(UNKNOWN, "**/*.json", "head/*/answers.json")
        self.check(OUTSIDE, "head/atalho/*")
        self.check(INSIDE, "app/*.py", cwd=self.root / "head/app")  # a busca parte de outra pasta
        self.check(UNKNOWN, "*.json", tool="Grep")
        self.assertEqual(contain.judge(self.root, "Grep", {"pattern": "x"}, str(self.root))[0], UNKNOWN)
        # Subir depois de um atalho depende de quem lê: o texto volta para a pasta, e o disco pode não voltar.
        self.assertEqual(contain.where(self.root, "head/atalho/../app/x.py", self.root), UNKNOWN)

    def test_a_shortcut_that_stays_does_not_matter(self):
        shortcut(self.root / "perto", self.root / "head/app")
        self.check(INSIDE, "**/*.py")
        self.assertEqual(contain.where(self.root, "perto/x.py", self.root), INSIDE)

    @unittest.skipUnless(contain.WINDOWS, "separadores do Windows")
    def test_windows_separators(self):
        self.check(INSIDE, "head\\**\\*.py", "head\\..\\head\\*", f"{self.root}\\**", "**\\*.py")
        self.check(OUTSIDE, "..\\r1-outro\\*", "..\\r1*\\x", f"{self.top}\\*", "\\\\servidor\\pasta\\*")
        self.check(UNKNOWN, "*\\..\\..\\x", "**\\../x", "?:/x", "C:*", "*/C:/x", ".. /x", ".../*")

    def test_posix_separators(self):
        """A barra invertida é um escape ou parte do nome: fora do Windows, não se sabe."""
        with mock.patch.object(contain, "WINDOWS", False):
            self.check(UNKNOWN, "head\\*.py", "*\\..\\..\\x", "\\*/x", "C:\\x\\*")


class Audit(Folder):
    def audit(self, *calls, more=(), cwd=None):
        lines = []
        for number, (name, given) in enumerate(calls):
            message = {
                "id": f"m{number}",
                "usage": {"output_tokens": 5},
                "content": [{"type": "tool_use", "id": f"t{number}", "name": name, "input": given}],
            }
            when = f"2026-01-01T00:00:0{number}Z"
            entry = {"type": "assistant", "timestamp": when, "cwd": str(cwd or self.root), "message": message}
            lines += [json.dumps(entry)] * 2  # a mesma mensagem aparece em mais de uma linha
        path = self.top / "agent-1.jsonl"
        path.write_text("\n".join(lines), encoding="utf-8")
        return measure.audit(self.root, [path, *more])

    def test_three_answers_and_only_one_is_good(self):
        inside, command = ("Read", {"file_path": "head/app/x.py"}), ("Bash", {"command": "ls"})
        outside = ("Read", {"file_path": "../r1-outro/answers.json"})
        for calls, expected in (
            ([inside], "contained"),
            ([inside, command], "unproven"),
            ([inside, command, outside], "violated"),
            ([], "unproven"),
        ):
            with self.subTest(calls=calls):
                self.assertEqual(self.audit(*calls)["isolation"], expected)
        self.assertEqual(self.audit(inside, cwd=self.top)["isolation"], "violated")
        self.assertEqual(measure.audit(self.root, [])["isolation"], "unproven")

    def test_a_missing_transcript_is_noticed(self):
        found = self.audit(("Agent", {"prompt": "x"}))
        self.assertEqual(found["isolation"], "unproven")
        self.assertIn("1 subagentes chamados, e 0 transcrições", found["unproven"][0])

    def test_the_cost_is_counted_once_per_message(self):
        found = self.audit(("Read", {"file_path": "head/app/x.py"}), ("Read", {"file_path": "head/app/x.py"}))
        self.assertEqual((found["tokens"]["output_tokens"], found["seconds"], found["tools"]), (10, 1, {"Read": 2}))


class Guard(Folder):
    def refused(self, tool, given, cwd=None):
        return guard.refusal(self.root, {"tool_name": tool, "tool_input": given, "cwd": str(cwd or self.root)})

    def test_only_what_is_proven_inside_goes_through(self):
        for tool, given in (
            ("Read", {"file_path": "head/app/x.py"}),
            ("Grep", {"pattern": "x"}),
            ("Glob", {"pattern": "**/*.py"}),
            ("Agent", {"prompt": "x"}),
            ("Write", {"file_path": str(self.root / "result.json"), "content": "{}"}),
        ):
            with self.subTest(tool=tool):
                self.assertIsNone(self.refused(tool, given))
        for tool, given in (
            ("Read", {"file_path": str(self.top / "r1-outro/answers.json")}),
            ("Read", {"file_path": "../r1-outro/answers.json"}),
            ("Read", {}),
            ("Bash", {"command": "ls"}),
            ("PowerShell", {"command": "ls"}),
            ("Write", {"file_path": "head/app/x.py", "content": ""}),
            ("Edit", {"file_path": str(self.root / "result.json")}),
            ("WebSearch", {"query": "x"}),
            ("Desconhecida", {}),
        ):
            with self.subTest(tool=tool, given=given):
                self.assertIsNotNone(self.refused(tool, given))
        self.assertIsNotNone(self.refused("Grep", {"pattern": "x"}, cwd=self.top))
        shortcut(self.root / "atalho", self.top / "r1-outro")
        self.assertIsNotNone(self.refused("Grep", {"pattern": "x"}))

    def test_the_real_process_closes_when_it_fails(self):
        good = json.dumps({"tool_name": "Read", "tool_input": {"file_path": "head/app/x.py"}, "cwd": str(self.root)})
        away = json.dumps({"tool_name": "Read", "tool_input": {"file_path": ".."}, "cwd": str(self.root)})
        for folder, given, expected in (
            ([str(self.root)], good, 0),
            ([str(self.root)], away, 2),
            ([str(self.root)], "não é JSON", 2),
            ([str(self.root)], '{"tool_name": "Read"}', 2),
            ([str(self.top / "nada")], good, 2),
            ([], good, 2),
        ):
            with self.subTest(folder=folder, given=given):
                done = subprocess.run(  # noqa: S603
                    [sys.executable, guard.__file__, *folder], input=given.encode(), capture_output=True, cwd=self.top
                )
                self.assertEqual(done.returncode, expected)

    def test_the_settings_are_only_for_one_session(self):
        found = build.settings(self.root)
        self.assertEqual(found["hooks"]["PreToolUse"][0]["matcher"], "*")
        self.assertIn(str(self.root), found["hooks"]["PreToolUse"][0]["hooks"][0]["command"])
        self.assertFalse((Path(__file__).resolve().parents[1] / ".claude/settings.json").exists())


class Frozen(unittest.TestCase):
    """Um repositório pequeno com um toolkit, congelado em um commit."""

    CASE = {"id": "T1", "split": "development", "files": ["app/x.py"], "intent": "Uma mudança"}

    def setUp(self):
        self.repo = Repository(self)
        self.top = self.repo.path.parent
        self.base = self.repo.commit(
            {
                "app/x.py": "a = 1\n",
                "tools/teseu/bench/freeze.py": "x = 1\n",
                ".claude/skills/s/SKILL.md": "a skill\n",
                ".claude/agents/a.md": "o agente\n",
                "CLAUDE.md": "regras\n",
            }
        )
        self.sha = self.repo.commit({"app/x.py": "a = 2\n"})
        self.case = {**self.CASE, "base": self.base, "head": self.sha}
        self.home = self.top / "home"
        self.home.mkdir()
        # O harness em execução precisa ser o do repositório: aqui, o de mentira.
        for name, value in (("__file__", str(self.repo.path / "tools/teseu/bench/freeze.py")),):
            patch = mock.patch.object(freeze, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def prepare(self, name="uma", arm="toolkit"):
        folder = build.build(self.repo.path, self.top / name / "r1", self.case, arm, self.sha)
        saved = freeze.record(self.repo.path, self.sha, folder, model="m", claude_code="1", home=self.home)
        return folder, saved

    def check(self, saved, finished=False, sha=None):
        return freeze.check(self.repo.path, saved, sha or self.sha, finished=finished, home=self.home)

    def test_the_kit_comes_from_the_commit_and_not_from_the_disk(self):
        self.repo.write({".claude/skills/s/SKILL.md": "mudada\n", ".claude/agents/novo.md": "extra\n"})
        folder = build.build(self.repo.path, self.top / "uma" / "r1", self.case, "toolkit", self.sha)
        self.assertEqual((folder / "kit/skills/s/SKILL.md").read_text(encoding="utf-8"), "a skill\n")
        self.assertFalse((folder / "kit/agents/novo.md").exists())

    def test_a_toolkit_that_differs_from_the_commit_is_refused(self):
        self.assertEqual(freeze.running(self.repo.path, self.sha), [])
        for name, text, expected in (
            (".claude/skills/s/SKILL.md", "mudada\n", "alterado"),
            (".claude/agents/novo.md", "x\n", "a mais"),
            ("tools/teseu/bench/freeze.py", None, "ausente"),
        ):
            with self.subTest(expected=expected):
                path = self.repo.path / name
                before = path.read_bytes() if path.exists() else None
                self.repo.write({name: text})
                self.assertEqual(freeze.running(self.repo.path, self.sha), [f"{name}: {expected}"])
                path.write_bytes(before) if before else path.unlink()
        self.repo.write({".claude/agents/a.md": "outro\n"})
        with self.assertRaises(Unavailable):
            self.prepare()

    def test_a_short_or_unknown_commit_is_refused(self):
        for sha in (self.sha[:7], "HEAD", "1" * 40):
            with self.subTest(sha=sha), self.assertRaises(Unavailable):
                freeze.running(self.repo.path, sha)

    def test_what_changes_after_the_record_is_found(self):
        folder, saved = self.prepare()
        self.assertEqual(self.check(saved), [])
        self.assertEqual(self.check(saved, finished=True), ["a execução terminou sem gravar o resultado"])
        (folder / "result.json").write_text("{}", encoding="utf-8")
        self.assertEqual(self.check(saved), ["material: result.json: a mais"])
        self.assertEqual(self.check(saved, finished=True), [])
        self.assertIn("não do 1111111", self.check(saved, sha="1" * 40)[0])

        (folder / "head/app/x.py").write_text("a = 3\n", encoding="utf-8")
        (folder / "kit/agents/a.md").unlink()
        (folder / "nota.txt").write_text("x", encoding="utf-8")
        self.repo.write({"CLAUDE.md": "outras regras\n", ".claude/skills/s/SKILL.md": "mudada\n"})
        (self.home / ".claude").mkdir()
        (self.home / ".claude/settings.json").write_text("{}", encoding="utf-8")
        self.assertEqual(
            self.check(saved, finished=True),
            [
                "toolkit: .claude/skills/s/SKILL.md: alterado",
                "material: kit/agents/a.md: ausente",
                "material: nota.txt: a mais",
                "material: head/app/x.py: alterado",
                "configuração: pessoal:.claude/settings.json mudou",
                "configuração: projeto:CLAUDE.md mudou",
            ],
        )
        shutil.rmtree(folder)
        self.assertEqual(self.check(saved), ["a pasta da execução não existe mais"])

    def test_the_record_says_the_versions_and_no_personal_content(self):
        (self.home / ".claude").mkdir()
        (self.home / ".claude/CLAUDE.md").write_text("segredo pessoal", encoding="utf-8")
        _, saved = self.prepare()
        self.assertEqual(set(saved["versions"]), {"harness", "skills", "agents", "claude_code", "model", "python"})
        self.assertNotIn("segredo", json.dumps(saved))
        folder = Path(saved["folder"])
        for missing in ({"model": " ", "claude_code": "1"}, {"model": "m", "claude_code": ""}):
            with self.assertRaises(Unavailable):
                freeze.record(self.repo.path, self.sha, folder, home=self.home, **missing)

    def test_the_two_arms_are_never_neighbours(self):
        self.prepare()
        with self.assertRaises(Unavailable):
            build.build(self.repo.path, self.top / "uma" / "r2", self.case, "generic", self.sha)

    def test_the_commands_prepare_and_check(self):
        record = self.top / "registros" / "r1.json"
        first = ["--repo", str(self.repo.path)]
        prepare = [*first, "prepare", "T1", "generic", str(self.top / "uma" / "r1"), "--commit", self.sha]
        versions = ["--model", "m", "--claude-code", "1"]
        out = io.StringIO()
        with (
            redirect_stdout(out),
            mock.patch.object(build, "cases", return_value=[self.case]),
            mock.patch.object(Path, "home", return_value=self.home),
        ):
            # O registro diz o caso e o braço, e não pode ficar ao alcance de quem revisa.
            near = str(self.top / "uma" / "r1.json")
            self.assertEqual(cli.main([*prepare, "--record", near, *versions]), 2)
            self.assertFalse((self.top / "uma").exists())
            self.assertEqual(cli.main([*prepare, "--record", str(record), *versions]), 0)
            check = [*first, "check", "before", str(record), "--commit"]
            self.assertEqual(cli.main([*check, self.sha]), 0)
            self.assertEqual(cli.main([*check, self.base]), 1)
            record.write_text("{}", encoding="utf-8")
            self.assertEqual(cli.main([*check, self.sha]), 2)


class Evidence(unittest.TestCase):
    def setUp(self):
        made = tempfile.TemporaryDirectory()
        self.addCleanup(made.cleanup)
        self.folder = Path(made.name) / "evidence"
        shutil.copytree(evidence.FOLDER, self.folder)
        self.results = Path(made.name) / "results.json"
        shutil.copy(evidence.RESULTS, self.results)

    def verify(self):
        return " | ".join(evidence.verify(self.folder, self.results))

    def change(self, path, change):
        found = json.loads(path.read_text(encoding="utf-8"))
        change(found)
        path.write_text(json.dumps(found), encoding="utf-8")

    def test_what_is_published_comes_from_the_originals(self):
        self.assertEqual(evidence.verify(), [])

    def test_a_changed_original_is_found(self):
        for name in ("labels.json", "raa6d31/result.json"):
            path = self.folder / "original" / name
            before = path.read_bytes()
            path.write_bytes(before + b"\n")
            self.assertIn(f"{name}: alterado", self.verify())
            path.unlink()
            self.assertIn(f"{name}: ausente", self.verify())
            path.write_bytes(before)
        self.assertEqual(self.verify(), "")

    def test_a_changed_publication_is_found(self):
        before = self.results.read_bytes()
        for change, expected in (
            (lambda d: d["runs"][0]["findings"][0].update(label="wrong"), "não é o do julgamento"),
            (lambda d: d["runs"][0]["findings"][0].update(title="outro"), "título ou a severidade"),
            (lambda d: d["runs"][0].update(arm="toolkit"), "caso ou braço diferente"),
            (lambda d: d["runs"].pop(), "não são as do índice"),
            (lambda d: d["runs"][1]["findings"].clear(), "0 achados publicados"),
            (lambda d: d.update(seed=1), "não corresponde ao achado original"),
        ):
            with self.subTest(expected=expected):
                self.change(self.results, change)
                self.assertIn(expected, self.verify())
                self.results.write_bytes(before)

    def test_the_index_says_what_is_not_original_or_independent(self):
        index = json.loads((self.folder / "index.json").read_text(encoding="utf-8"))
        self.assertEqual(len(index["findings"]), 49)
        self.assertEqual(index["metrics"]["independently_validated"], [])
        self.assertIn("precision", index["metrics"]["calculated_from_author_labels"])
        self.assertTrue(index["gaps"] and index["written_later"])
        # Nenhuma execução daquela rodada prova isolamento, e o índice não pode dizer que prova.
        self.assertNotIn("contained", {run["isolation"] for run in index["runs"]})
        self.change(self.folder / "index.json", lambda d: d["findings"][0].update(justification=""))
        self.assertIn("sem justificativa", self.verify())

    def test_nothing_personal_is_published(self):
        for path in evidence.FOLDER.rglob("*.json"):
            text = path.read_text(encoding="utf-8-sig")
            for pattern in (r"[A-Za-z]:[\\/]+Users", r"/home/\w", r"[\w.]+@[\w-]+\.\w+"):
                self.assertNotRegex(text, pattern, path.name)


if __name__ == "__main__":
    unittest.main()
