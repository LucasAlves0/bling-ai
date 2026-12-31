"""A verificação de vulnerabilidades lê todas as dependências, e uma exceção não esconde outra falha."""

import tempfile
import unittest
from pathlib import Path

from tools import audit

ROOT = Path(__file__).resolve().parents[1]
FLAW = {"id": "CVE-2026-137940", "aliases": ["GHSA-rr9w-vmjp-9cg9"], "fix_versions": []}


def package(name: str, *flaws: dict, version: str = "1.0") -> dict:
    return {"name": name, "version": version, "vulns": list(flaws)}


class AuditTests(unittest.TestCase):
    def test_every_pinned_dependency_is_expected(self) -> None:
        found = audit.pins(tuple(ROOT / one for one in audit.FILES))
        names = {name for name, _ in found}
        self.assertLessEqual(
            {"agent-detector", "pillow", "fastapi", "ruff", "coverage"}, names
        )  # a 1ª vem depois do BOM
        lines = [line for one in audit.FILES for line in (ROOT / one).read_text("utf-8-sig").splitlines()]
        self.assertEqual(len(found), sum("==" in line for line in lines))

    def test_the_workflow_runs_this_check(self) -> None:
        text = "".join(one.read_text("utf-8") for one in (ROOT / ".github" / "workflows").glob("*.yml"))
        self.assertIn("python -m tools.audit", text)

    def test_the_reason_of_the_exception_still_holds(self) -> None:
        for file in (*(ROOT / "app").rglob("*.py"), *(ROOT / "ops").rglob("*.py")):
            self.assertNotIn("ImageMath", file.read_text("utf-8"), file)

    def test_what_is_not_pinned_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder, "requirements.txt")
            for line in ("pillow>=13", "-r outro.txt", "git+https://exemplo.test/x"):
                file.write_text(f"ruff==1.0\n{line}\n", "utf-8")
                with self.subTest(line), self.assertRaises(SystemExit):
                    audit.pins((file,))

    def test_only_the_accepted_flaw_without_a_fix_passes(self) -> None:
        pillow, expected = package("Pillow", FLAW), {("pillow", "1.0")}
        self.assertEqual(audit.problems(expected, [pillow]), [])
        for why, dependencies in (
            ("não foi conferido", [pillow, {"name": "ruff", "skip_reason": "sem rede"}]),
            ("não foi conferido", [pillow]),
            ("Corrigido em: 13.1.0", [package("Pillow", FLAW | {"fix_versions": ["13.1.0"]}), package("ruff")]),
            ("CVE-1", [pillow, package("ruff", {"id": "CVE-1", "aliases": [], "fix_versions": []})]),
            ("CVE-2026-137940", [pillow, package("ruff", FLAW)]),  # a exceção é do Pillow, e não do aviso
            ("tire a exceção", [package("Pillow"), package("ruff")]),
        ):
            with self.subTest(why):
                found = audit.problems(expected | {("ruff", "1.0")}, dependencies)
                self.assertEqual(len(found), 1, found)
                self.assertIn(why, found[0])


if __name__ == "__main__":
    unittest.main()
