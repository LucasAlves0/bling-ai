"""A cadeia de migrações lida como grafo (Issue 167). Nenhum arquivo é executado, e nada usa a rede."""

import unittest
from pathlib import Path

from tests.toolkit_support import Repository
from tools.teseu import checks

ROOT = Path(__file__).resolve().parents[1]
VERSIONS = checks.MIGRATIONS


def migration(revision, previous, more=""):
    return f"revision = {revision!r}\ndown_revision = {previous!r}\n{more}"


def check(files):
    found, tip = checks.chain.problems({f"{VERSIONS}/{name}.py": text for name, text in files.items()}, VERSIONS)
    return {"ok": not found, "tip": tip, "problems": found}


class Chain(unittest.TestCase):
    def test_a_line_is_right_whatever_the_file_names(self):
        found = check({"z": migration("001", None), "m": migration("002", "001"), "a": migration("003", "002")})
        self.assertEqual((found["ok"], found["tip"], found["problems"]), (True, "003", []))

    def test_every_other_shape_is_refused(self):
        first = migration("001", None)
        for name, files, expected in (
            # O caso da auditoria: uma ponta só, e um ciclo que ninguém alcança.
            ("ciclo", {"a": first, "b": migration("002", "003"), "c": migration("003", "002")}, "ciclo entre 002, 003"),
            ("ciclo de três", {
                "a": first, "b": migration("002", "004"), "c": migration("003", "002"), "d": migration("004", "003"),
            }, "ciclo entre 002, 003, 004"),
            ("cauda de um ciclo", {
                "a": first, "b": migration("002", "003"), "c": migration("003", "002"), "d": migration("004", "003"),
            }, "fora da cadeia que começa em 001: 002, 003, 004"),
            ("ela mesma", {"a": first, "b": migration("002", "002")}, "aponta para ela mesma"),
            ("sem começo", {"b": migration("002", "003"), "c": migration("003", "002")}, "0 começos"),
            ("dois começos", {"a": first, "b": migration("002", None)}, "2 começos: 001, 002"),
            ("duas pontas", {"a": first, "b": migration("002", "001"), "c": migration("003", "001")}, "2 pontas"),
            ("buraco", {"a": first, "b": migration("003", "002")}, "anterior 002 não existe"),
            ("repetida", {"a": first, "b": migration("002", "001"), "c": migration("002", "001")}, "se repete"),
        ):  # fmt: skip
            with self.subTest(shape=name):
                found = check(files)
                self.assertEqual((found["ok"], found["tip"]), (False, None))
                self.assertIn(expected, " | ".join(found["problems"]))

    def test_what_cannot_be_read_without_running_is_refused(self):
        right = migration("002", "001")
        for text, expected in (
            (migration("002", ("001", "000")), "sem junções"),
            (migration("002", ["001"]), "sem junções"),
            (right + "depends_on = '777'\n", "`depends_on` não é usada"),
            (right + "branch_labels = ('x',)\n", "`branch_labels`"),
            (right + "down_revision = '009'\n", "mais de uma vez"),
            (right + "if True:\n    down_revision = '009'\n", "comando no topo"),
            (right + "revision, down_revision = '9', '8'\n", "sem executar"),
            (right + "from outro import down_revision\n", "sem executar"),
            (right + "from outro import *\n", "sem executar"),
            (right + "globals()['down_revision'] = '009'\n", "sem executar"),
            (right + "def down_revision():\n    pass\n", "sem executar"),
            (right + "def f():\n    global revision\n    revision = '9'\n", "sem executar"),
            (right + "down_revision += '1'\n", "comando no topo"),
            (right + "for revision in ['9']:\n    pass\n", "comando no topo"),
            (right + "import sys\nsys.modules[__name__].revision = '9'\n", "sem executar"),
            (right + "__dict__['revision'] = '9'\n", "sem executar"),
            (right + "x = sys.modules[__name__].__setattr__('revision', '9')\n", "sem executar"),
            (right + "x = (revision := '9')\n", "sem executar"),
            (right + "def f():\n    globals()['revision'] = '9'\nx = f()\n", "sem executar"),
            (right + "def f(x=exec('')):\n    pass\n", "sem executar"),
            (right + "print('x')\n", "comando no topo"),
            ("revision = '002'\ndown_revision = previous\n", "não é um texto simples"),
            ("revision = '00' + '2'\ndown_revision = '001'\n", "não é um texto simples"),
            ("revision = None\ndown_revision = '001'\n", "vazia"),
            ("revision = ''\ndown_revision = '001'\n", "fora do formato"),
            ("revision = '002'\n", "`down_revision` não encontrada"),
            ("def (\n", "não é Python"),
        ):
            with self.subTest(text=text):
                found = check({"a": migration("001", None), "b": text})
                self.assertEqual((found["ok"], found["tip"]), (False, None))
                self.assertIn(expected, " | ".join(found["problems"]))

    def test_what_looks_different_but_is_the_same_is_accepted(self):
        for text in (
            "revision: str = '002'\ndown_revision: str | None = '001'\nbranch_labels = None\ndepends_on = None\n",
            '"""down_revision = \'009\'"""\nrevision = "002"  # x\ndown_revision = "001"\n',
            migration("002", "001") + "def upgrade():\n    revision = 'local'\n    return revision\n",
        ):
            with self.subTest(text=text):
                self.assertEqual(check({"a": migration("001", None), "b": text})["problems"], [])

    def test_a_migration_that_alembic_would_not_see_is_refused(self):
        found = check({"a": migration("001", None), "sub/b": migration("002", "001")})
        self.assertIn("subpasta", " ".join(found["problems"]))

    def test_no_migration_at_all_is_not_a_right_chain(self):
        self.assertFalse(check({"nada": "x = 1\n"})["ok"])
        self.assertFalse(check({})["ok"])

    def test_the_chain_of_the_project_is_right(self):
        """Os arquivos de verdade, na forma em que o projeto os escreve."""
        texts = {f"{VERSIONS}/{p.name}": p.read_text(encoding="utf-8") for p in (ROOT / VERSIONS).glob("*.py")}
        found, tip = checks.chain.problems(texts, VERSIONS)
        self.assertEqual(found, [])
        self.assertEqual(tip, max(texts).split("/")[-1][:4])


class InTheRepository(unittest.TestCase):
    """O mesmo exame, pelo caminho inteiro: os arquivos vêm do commit, e não do disco."""

    @classmethod
    def setUpClass(cls):
        cls.repo = Repository(cls)
        cls.base = cls.repo.commit({f"{VERSIONS}/a.py": migration("001", None)})

    def test_the_case_of_the_audit_and_a_file_that_would_run(self):
        mark = self.repo.path.parent / "executada"
        head = self.repo.commit(
            {
                f"{VERSIONS}/b.py": f"x = open({str(mark)!r}, 'w').close()\n" + migration("002", "003"),
                f"{VERSIONS}/sub/c.py": migration("003", "002"),
                f"{VERSIONS}/d.py": migration("003", "002"),
            }
        )
        self.repo.write({f"{VERSIONS}/b.py": migration("002", "001")})  # sem commit: não conta
        found = checks.migrations(self.repo.path, self.base, head)
        self.assertEqual((found["ok"], found["tip"], len(found["added"])), (False, None, 3))
        self.assertIn("ciclo entre 002, 003", " ".join(found["problems"]))
        self.assertIn("subpasta", " ".join(found["problems"]))
        self.assertFalse(mark.exists())


if __name__ == "__main__":
    unittest.main()
