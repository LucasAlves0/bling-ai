"""O que a aplicação aceita receber: o tipo pelos bytes, o nome como texto e o tamanho contado durante a leitura."""

import asyncio
import importlib
import unittest
from pathlib import Path

from app.attachments import files, store
from app.attachments.files import FileKind, TooLarge, TooSlow, kind_of, receive, safe_name
from app.http_security import UPLOAD_PATH

MIGRATION = "app.database.migrations.versions.0045_anexos_privados"


async def chunks(*parts: bytes, pause: float = 0):
    for part in parts:
        yield part
        await asyncio.sleep(pause)


class KindTests(unittest.TestCase):
    def test_only_the_first_bytes_decide(self):
        for content, expected in (
            (b"\xff\xd8\xff\xe0resto", FileKind.JPEG),
            (b"\x89PNG\r\n\x1a\nresto", FileKind.PNG),
            (b"%PDF-1.7", FileKind.PDF),
            (b"", None),
            (b"\xff\xd8", None),
            (b"\n%PDF-1.7", None),
            (b"<svg xmlns=", None),
            (b"RIFF0000WEBP", None),
            (b"PK\x03\x04%PDF-", None),
        ):
            with self.subTest(content=content):
                self.assertIs(kind_of(content), expected)

    def test_a_name_never_becomes_a_path_or_a_header(self):
        for given in (
            "../a",
            "a/b/c",
            "\\\\servidor\\x",
            "a\x00b",
            "\r\nX: 1",
            "\u202eabc",
            "\u2066x",
            " . ",
            "",
            "CON",
        ):
            with self.subTest(given=given):
                name = safe_name(given, FileKind.PDF)
                self.assertTrue(name.endswith(".pdf") and 5 <= len(name) <= 120, name)
                self.assertTrue(name.isprintable())
                self.assertFalse(set(name) & set('/\\:"<>|?*'), name)
                self.assertFalse(name.startswith("."))


class ReceiveTests(unittest.IsolatedAsyncioTestCase):
    async def test_it_counts_while_reading(self):
        self.assertEqual(await receive(chunks(b"ab", b"", b"c"), limit=3), b"abc")
        with self.assertRaises(TooLarge):
            await receive(chunks(b"ab", b"cd"), limit=3)
        with self.assertRaises(TooSlow):
            await receive(chunks(b"a", b"b", pause=1), limit=3, seconds=0.02)


class AgreementTests(unittest.TestCase):
    def test_the_database_and_the_code_have_the_same_limits(self):
        migration = importlib.import_module(MIGRATION)
        self.assertEqual(migration._MAX_BYTES, files.MAX_BYTES)
        self.assertIn(f">= {files.MAX_PER_QUESTION} THEN outcome := 'many'", migration._ADD)
        for outcome in set(store.REFUSALS) - {"settled"}:  # essa é de uma operação da API
            self.assertIn(f"'{outcome}'", migration._ADD)

    def test_the_page_offers_the_same_limits(self):
        page = Path("app/static/files.js").read_text(encoding="utf-8")
        self.assertIn(f"MAX_FILES = {files.MAX_PER_QUESTION};", page)
        self.assertIn(f"MAX_BYTES = {files.MAX_BYTES // 1024 // 1024} * 1024 * 1024;", page)
        for media in files.MEDIA.values():
            self.assertIn(f'"{media}"', page)

    def test_only_the_upload_route_receives_a_large_body(self):
        some = "0198f0a4-7c1e-7000-8000-000000000000"
        self.assertTrue(UPLOAD_PATH.fullmatch(f"/conversas/{some}/anexos"))
        for path in (
            f"/conversas/{some}/anexos/",
            f"/conversas/{some}/perguntas",
            "/conversas//anexos",
            "/conversas/a/b/anexos",
        ):
            self.assertFalse(UPLOAD_PATH.fullmatch(path), path)


if __name__ == "__main__":
    unittest.main()
