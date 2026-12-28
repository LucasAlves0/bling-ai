"""A cópia cifrada de um backup: volta igual, e qualquer alteração é recusada. Sem banco."""

import contextlib
import io
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app.keyring import new_key, read_keys
from ops import backup, offsite
from ops.server import OpsError

BLOCK = 64
START = len(offsite._MAGIC) + offsite._HEADER.size
SEALED = BLOCK + offsite._TAG


class OffsiteTestCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.backups, self.away, self.back = (self.root / name for name in ("backups", "fora", "volta"))
        self.enterContext(patch.object(offsite, "_BLOCK", BLOCK))
        self.keys = {1: bytes(range(32))}
        self.data = bytes(range(256)) * 3

    def backup(self, name: str = "bling_ai_20261228T000000_aaaaaaaaaaaa", data: bytes | None = None) -> Path:
        path = self.backups / name
        path.mkdir(parents=True)
        (path / backup.DUMP).write_bytes(self.data if data is None else data)
        empty = {"linhas": 0, "resumo": "0"}
        manifest = {
            "formato": backup._FORMAT,
            "criado_em": "2026-12-28T00:00:00+00:00",
            "sha256": backup._sha256(path / backup.DUMP),
            "sem_dados": ["public.sessions"],
            "conteudo": {"tabelas": {"public.sessions": empty}, "estrutura": {}},
        }
        (path / backup.MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
        return path

    def refused(self, sealed: Path, keys: dict[int, bytes] | None = None) -> None:
        """Recusa nas duas leituras, e nada fica pela metade."""
        with self.assertRaisesRegex(OpsError, "alterada, está incompleta"):
            offsite.check(sealed, keys or self.keys)
        with self.assertRaisesRegex(OpsError, "alterada, está incompleta"):
            offsite.open_copy(sealed, self.back, keys or self.keys)
        self.assertEqual(list(self.back.glob("*")) if self.back.exists() else [], [])

    def changed(self, sealed: Path, content: bytes) -> Path:
        path = sealed.with_name(f"mudado{offsite.SUFFIX}")
        path.write_bytes(content)
        return path


class OffsiteTests(OffsiteTestCase):
    def test_what_comes_back_is_what_was_saved(self):
        # Antes, no limite e depois do limite de um bloco; e vazio.
        for number, size in enumerate((0, 1, BLOCK - 1, BLOCK, BLOCK + 1, 5 * BLOCK, 4096)):
            with self.subTest(size=size):
                original = self.backup(f"bling_ai_{number}", b"x" * size)
                sealed = offsite.seal(original, self.away, self.keys)
                self.assertEqual(offsite.check(sealed, self.keys)["tabelas"], 1)
                opened = offsite.open_copy(sealed, self.back, self.keys)
                for name in (backup.DUMP, backup.MANIFEST):
                    self.assertEqual((opened / name).read_bytes(), (original / name).read_bytes())
                backup.read_manifest(opened)
        self.assertEqual({path.suffix for path in self.away.iterdir()}, {offsite.SUFFIX})

    def test_the_copy_shows_nothing_and_two_are_never_equal(self):
        original = self.backup(data=b"cliente ficticio " * 20)
        first = offsite.seal(original, self.away, self.keys).read_bytes()
        second = offsite.seal(original, self.root / "outra", self.keys).read_bytes()
        for word in (b"cliente", b"sessions", b"sha256", self.keys[1]):
            self.assertNotIn(word, first)
        self.assertNotEqual(first[START:], second[START:])

    def test_any_change_is_refused(self):
        content = offsite.seal(self.backup(), self.away, self.keys).read_bytes()
        sealed = next(self.away.iterdir())
        for place in (0, len(offsite._MAGIC), START - 1, START, START + SEALED + 3, len(content) - 1):
            with self.subTest(place=place):
                self.refused(self.changed(sealed, content[:place] + bytes([content[place] ^ 1]) + content[place + 1 :]))

    def test_missing_moved_and_borrowed_blocks_are_refused(self):
        content = offsite.seal(self.backup(), self.away, self.keys).read_bytes()
        other = offsite.seal(self.backup("bling_ai_outro"), self.away, self.keys).read_bytes()
        sealed = next(self.away.iterdir())
        first, second = START + SEALED, START + 2 * SEALED
        cases = {
            "vazio": b"",
            "só o começo": content[:START],
            "sem o fim": content[: START + 3 * SEALED],
            "cortado no meio": content[:-5],
            "com sobra": content + b"x",
            "bloco repetido": content[:second] + content[first:second] + content[second:],
            "fora de ordem": content[:START] + content[first:second] + content[START:first] + content[second:],
            "bloco de outro arquivo": content[:first] + other[first:second] + content[second:],
        }
        for name, value in cases.items():
            with self.subTest(name):
                self.refused(self.changed(sealed, value))

    def test_only_the_right_key_opens(self):
        sealed = offsite.seal(self.backup(), self.away, self.keys)
        self.refused(sealed, {1: b"y" * 32})
        self.refused(sealed, {2: self.keys[1]})  # a versão diz qual chave usar: não se tenta uma por uma
        renewed = {**self.keys, 2: b"z" * 32}  # depois de uma troca, a cópia antiga ainda abre com a antiga
        self.assertEqual(offsite.check(sealed, renewed)["tabelas"], 1)
        newer = offsite.seal(self.backup("bling_ai_novo"), self.away, renewed)
        self.refused(newer, self.keys)

    def test_places_and_overwriting_are_refused(self):
        original = self.backup()
        for inside in (self.backups, self.backups / "copias", original):
            with self.subTest(inside=inside.name), self.assertRaisesRegex(OpsError, "outro lugar"):
                offsite.seal(original, inside, self.keys)
        sealed = offsite.seal(original, self.away, self.keys)
        with self.assertRaisesRegex(OpsError, "já existe"):
            offsite.seal(original, self.away, self.keys)
        offsite.open_copy(sealed, self.back, self.keys)
        with self.assertRaisesRegex(OpsError, "já existe"):
            offsite.open_copy(sealed, self.back, self.keys)
        with self.assertRaisesRegex(OpsError, "Informe um arquivo"):
            offsite.open_copy(original, self.back, self.keys)

    def test_a_broken_backup_is_never_copied(self):
        original = self.backup()
        (original / backup.DUMP).write_bytes(b"cortado")
        with self.assertRaisesRegex(OpsError, "foi alterado"):
            offsite.seal(original, self.away, self.keys)
        self.assertFalse(self.away.exists())

    def test_a_failed_copy_leaves_nothing_behind(self):
        with patch.object(offsite.os, "fsync", side_effect=OSError("disco cheio")), self.assertRaises(OSError):
            offsite.seal(self.backup(), self.away, self.keys)
        self.assertEqual(list(self.away.iterdir()), [])


class CommandTests(OffsiteTestCase):
    def run_command(self, *arguments: object, **variables: str) -> str:
        output = io.StringIO()
        settings = dict.fromkeys(("BACKUP_COPY_KEYS", "ERASURE_KEYS", "ACCESS_FACTOR_KEYS", "BLING_TOKEN_KEYS"), "")
        load = offsite.load_keys
        with (
            patch.dict("os.environ", {**settings, **variables}),
            patch.object(offsite, "load_keys", lambda: load(None)),
            contextlib.redirect_stdout(output),
        ):
            offsite.main([str(argument) for argument in arguments])
        return output.getvalue()

    def test_the_whole_way_by_command(self):
        line = self.run_command("new-key").strip()
        self.assertEqual(list(read_keys(line)), [1])
        original = self.backup()
        said = self.run_command("seal", original, "--to", self.away, BACKUP_COPY_KEYS=line)
        sealed = next(self.away.iterdir())
        said += self.run_command("check", sealed, BACKUP_COPY_KEYS=line)
        said += self.run_command("open", sealed, "--to", self.back, BACKUP_COPY_KEYS=line)
        self.assertIn("A cópia abre", said)
        self.assertNotIn(line.partition(":")[2], said)
        with self.assertRaisesRegex(SystemExit, "Defina BACKUP_COPY_KEYS"):
            self.run_command("seal", original, "--to", self.root / "outra")
        with self.assertRaisesRegex(SystemExit, "Falha ao ler"):
            self.run_command("check", self.away / "nada.selado", BACKUP_COPY_KEYS=line)

    def test_a_key_has_one_use(self):
        line = new_key(0)
        for other in ("ERASURE_KEYS", "ACCESS_FACTOR_KEYS", "BLING_TOKEN_KEYS"):
            with self.subTest(other), self.assertRaisesRegex(SystemExit, "não pode repetir"):
                self.run_command("new-key", BACKUP_COPY_KEYS=line, **{other: line})
        with self.assertRaises(SystemExit) as refused:
            self.run_command("new-key", BACKUP_COPY_KEYS="1:segredo-errado")
        self.assertNotIn("segredo", str(refused.exception))


if __name__ == "__main__":
    unittest.main()
