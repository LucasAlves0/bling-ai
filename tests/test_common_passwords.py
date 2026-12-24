"""A lista de senhas comuns só nasce do arquivo conferido, e só com o que a política usa."""

import hashlib
import unittest
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from ops import common_passwords


class ListTests(unittest.TestCase):
    def wheel(self, content: str) -> Path:
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "pacote.whl"
        with zipfile.ZipFile(path, "w") as file:
            file.writestr("zxcvbn/frequency_lists.py", content)
        return path

    def test_only_the_published_file_is_accepted(self):
        path = self.wheel("raise AssertionError('nunca é executado')")
        with self.assertRaisesRegex(SystemExit, "não é o zxcvbn"):
            common_passwords.read_wheel(path)
        with (
            patch.object(common_passwords, "SHA256", hashlib.sha256(path.read_bytes()).hexdigest()),
            self.assertRaisesRegex(SystemExit, "mudou de formato"),
        ):
            common_passwords.read_wheel(path)

    def test_list_is_read_as_text_and_reduced(self):
        path = self.wheel(
            'LISTS = {"surnames": "silva".split(","), "passwords": "Dragon1,dragon,abc,qwe123".split(",")}'
        )
        with patch.object(common_passwords, "SHA256", hashlib.sha256(path.read_bytes()).hexdigest()):
            found = common_passwords.read_wheel(path)
        self.assertEqual(found, ["Dragon1", "dragon", "abc", "qwe123"])
        self.assertEqual(common_passwords.select([*found, "123456789qwerty"]), ["123456789qwerty", "dragon", "qwerty"])


if __name__ == "__main__":
    unittest.main()
