"""Abrir um arquivo desconhecido: o que é recusado, o que some da cópia limpa e os limites do processo isolado."""

import base64
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import suppress
from pathlib import Path
from unittest.mock import patch

from attachment_samples import ACTIVE, GOOD, HARMLESS, SECRET, animation, jpeg, pdf, png
from PIL import Image
from pypdf import PdfReader, PdfWriter

from app.attachments import inspect_file, sandbox
from app.attachments.files import FileKind, kind_of
from app.attachments.sandbox import Broken

# O que o processo isolado tentaria fazer se o leitor de arquivos fosse enganado.
ATTEMPTS = """
import ctypes, os, runpy, socket, subprocess, sys
sys.path.append(sys.argv[2])
module = runpy.run_path(sys.argv[1], run_name="isolado")
module["_rehearse"]("pdf"); module["_rehearse"]("jpeg")
"x".encode("idna")  # no Linux, depois das portas nem isto pode ser lido do disco, e o endereço não seria tentado
module["_close_the_doors"]()
for attempt in (
    lambda: open(sys.argv[1]),
    lambda: open("novo.txt", "w"),
    lambda: os.listdir("."),
    lambda: socket.create_connection(("127.0.0.1", 9)),
    lambda: socket.getaddrinfo("exemplo.invalid", 80),
    lambda: subprocess.Popen([sys.executable]),
    lambda: os.system("echo oi"),
    lambda: ctypes.CDLL("qualquer"),
):
    try:
        attempt()
    except PermissionError as exc:
        print("recusado", exc)
    else:
        print("PASSOU")
"""

# Muitos arquivos com senha, um depois do outro, com as portas já fechadas: cada um pede outra escrita dos textos.
LOCKED = """
import base64, collections, runpy, sys
sys.path.append(sys.argv[2])
module = runpy.run_path(sys.argv[1], run_name="isolado")
module["_rehearse"]("pdf"); module["_close_the_doors"]()
found = set()
for line in sys.stdin:
    try:
        module["inspect"]("pdf", base64.b64decode(line)); found.add("aceito")
    except Exception as exc:
        found.add(str(exc))
print(sorted(found), module["_asked"])
"""
# Uma biblioteca que engole a recusa e responde assim mesmo.
SWALLOWED = """
import runpy, sys
module = runpy.run_path(sys.argv[1], run_name="isolado")
def inspect(kind, content):
    if content:
        try: import wave
        except Exception: pass
    return {"pages": 1}, b"%PDF"
module["main"].__globals__.update(inspect=inspect, _rehearse=lambda kind: None)
module["main"]("pdf", sys.argv[2], "20", str(768 * 1024 * 1024))
"""


def refused(kind: str, content: bytes) -> str | None:
    try:
        inspect_file.inspect(kind, content)
    except inspect_file.Rejected as exc:
        return str(exc)
    return None


class ContentTests(unittest.TestCase):
    """As regras, no mesmo processo: aqui os arquivos são nossos."""

    def test_an_image_becomes_only_its_pixels(self):
        for kind, content, size in (("png", png(), (300, 200)), ("jpeg", jpeg(), (200, 300))):
            self.assertIn(SECRET.encode(), content)
            found, clean = inspect_file.inspect(kind, content)
            self.assertEqual((found["width"], found["height"]), size)  # a foto deitada ficou em pé
            self.assertEqual(kind_of(clean), kind)
            self.assertNotIn(SECRET.encode(), clean)
            with Image.open(io.BytesIO(clean)) as image:
                self.assertFalse(image.getexif())
                self.assertFalse(set(image.info) - {"jfif", "jfif_version", "jfif_unit", "jfif_density"})
                self.assertGreater(image.convert("RGB").getpixel((5, 5))[0], 250)
        for mode in ("1", "L", "P", "RGBA"):
            self.assertIsNone(refused("png", png(mode=mode)), mode)

    def test_what_comes_after_the_image_is_left_behind(self):
        for kind, content in (("png", png()), ("jpeg", jpeg())):
            _, clean = inspect_file.inspect(kind, content + b"%PDF-1.7 <script>alert(1)</script>")
            self.assertNotIn(b"script", clean)

    def test_images_that_are_refused(self):
        self.assertEqual(refused("png", animation()), "animada")
        self.assertEqual(refused("png", png((12_001, 10))), "dimensoes")
        self.assertEqual(refused("png", png((5_000, 4_801))), "dimensoes")
        with patch.object(inspect_file, "MAX_RESULT", 100):
            self.assertEqual(refused("png", png()), "dimensoes")
        for content in (png()[:120], b"\x89PNG\r\n\x1a\n", jpeg()):
            with self.assertRaises(Exception) as caught:  # noqa: B017 (qualquer erro do leitor vira "invalido")
                inspect_file.inspect("png", content)
            self.assertNotIsInstance(caught.exception, inspect_file.Rejected)

    def test_a_document_keeps_only_its_pages(self):
        self.assertIn(b"/Annots", HARMLESS)
        found, clean = inspect_file.inspect("pdf", HARMLESS)
        self.assertEqual(found, {"pages": 2, "texts": ["", ""], "missing": None})
        self.assertEqual(kind_of(clean), "pdf")
        for gone in (b"/Annots", b"/Metadata", b"/OpenAction", SECRET.encode()):
            self.assertNotIn(gone, clean)
        self.assertEqual(len(PdfReader(io.BytesIO(clean)).pages), 2)
        front = b"%PDF-1.7\n<html><script>alert(1)</script>\n"
        self.assertNotIn(b"script", inspect_file.inspect("pdf", front + pdf() + b"\n<script>")[1])

    def test_a_document_that_acts_is_refused(self):
        for name, content in ACTIVE.items():
            with self.subTest(name):
                self.assertEqual(refused("pdf", content), "conteudo_ativo")

    def test_documents_that_are_refused(self):
        self.assertEqual(refused("pdf", pdf(password="senha")), "protegido")
        self.assertEqual(refused("pdf", pdf(51)), "paginas")
        self.assertIsNone(refused("pdf", pdf(50)))
        self.assertEqual(refused("pdf", pdf(0)), "invalido")
        with patch.object(inspect_file, "MAX_OBJECTS", 3):
            self.assertEqual(refused("pdf", pdf()), "invalido")


class ProgramTests(unittest.TestCase):
    """O que o programa responde, sem as portas fechadas: elas valeriam para todos os outros testes."""

    def answer(self, kind: str, content: bytes) -> tuple[dict, bytes]:
        given, said = io.TextIOWrapper(io.BytesIO(content)), io.TextIOWrapper(io.BytesIO())
        with (
            patch.object(sys, "stdin", given),
            patch.object(sys, "stdout", said),
            patch.object(sys, "path", [*sys.path]),
            patch.object(inspect_file, "_limit") as limit,
            patch.object(inspect_file, "_close_the_doors") as close,
        ):
            inspect_file.main(kind, sandbox._libraries(), "20", "1000")
            header, _, clean = said.buffer.getvalue().partition(b"\n")
        limit.assert_called_once_with(20, 1000)
        close.assert_called_once_with()
        return json.loads(header), clean

    def test_it_says_yes_with_the_copy_or_no_with_a_code(self):
        for kind, content in GOOD.items():
            header, clean = self.answer(kind, content)
            self.assertIs(header["ok"], True)
            self.assertEqual(sandbox._read(json.dumps(header).encode() + b"\n" + clean).content, clean)
        self.assertEqual(self.answer("pdf", pdf(password="x")), ({"ok": False, "reason": "protegido"}, b""))
        self.assertEqual(self.answer("png", b"lixo"), ({"ok": False, "reason": "invalido"}, b""))
        with patch.object(
            inspect_file, "_image", side_effect=[({}, b"x"), MemoryError]
        ):  # o ensaio, e depois o arquivo
            self.assertEqual(self.answer("png", png()), ({"ok": False, "reason": "dimensoes"}, b""))


class SandboxTests(unittest.TestCase):
    """O processo de verdade."""

    def test_each_kind_goes_and_comes_back(self):
        for kind, content in GOOD.items():
            with self.subTest(kind):
                found = sandbox.run(kind, content)
                self.assertIsNone(found.reason)
                self.assertEqual(kind_of(found.content), kind)
                self.assertEqual(found.pages, 2 if kind is FileKind.PDF else None)
        self.assertEqual(sandbox.run(FileKind.PDF, ACTIVE["script escondido"]).reason, "conteudo_ativo")
        self.assertEqual(sandbox.run(FileKind.PNG, png()[:100]).reason, "invalido")

    def test_a_bomb_does_not_take_the_machine(self):
        self.assertEqual(sandbox.run(FileKind.PNG, png((11_000, 11_000))).reason, "dimensoes")
        # Dentro do tamanho aceito, mas sem memória para tanto: a recusa ou a queda, nunca a aprovação.
        with suppress(Broken):
            found = sandbox.run(FileKind.PNG, png((5_900, 4_000)), memory=90 * 1024 * 1024)
            self.assertIsNotNone(found.reason)

    def test_the_deadline_is_kept(self):
        """Um processo que nunca responderia: com um arquivo de verdade, uma máquina rápida terminaria antes."""
        with tempfile.TemporaryDirectory() as folder:
            stuck = Path(folder, "parado.py")
            stuck.write_text("import time\ntime.sleep(60)\n", "utf-8")
            started = time.monotonic()
            with patch.object(sandbox, "_PROGRAM", stuck), self.assertRaises(Broken):
                sandbox.run(FileKind.PNG, png(), seconds=0.5)
            self.assertLess(time.monotonic() - started, 10)

    def test_a_password_is_seen_in_every_file(self):
        """Cerca de 1 em 140 passava por um arquivo sem senha: faltava uma escrita, e o leitor de PDF engolia o erro."""
        files = b"\n".join(base64.b64encode(pdf(password="ficticia")) for _ in range(1500))
        self.assertEqual(self.isolated(LOCKED, files), b"['protegido'] []")

    def test_a_password_is_seen_without_the_library_that_opens_it(self):
        """A imagem do leitor não leva a `cryptography`."""
        writer, locked = PdfWriter(), io.BytesIO()
        writer.add_blank_page(100, 100)
        writer.encrypt("segredo", algorithm="AES-256")
        writer.write(locked)
        code = (
            SWALLOWED.split("module =")[0]
            + 'sys.modules["cryptography"] = None\n'
            + 'module = runpy.run_path(sys.argv[1], run_name="isolado")\n'
            + 'module["main"]("pdf", sys.argv[2], "20", str(768 * 1024 * 1024))'
        )
        self.assertEqual(self.isolated(code, locked.getvalue()), b'{"ok": false, "reason": "protegido"}')

    def test_a_photo_with_a_cut_label_is_still_a_photo(self):
        photo = io.BytesIO()
        about = b"Exif\0\0II*\0\x08\0\0\0\x01\0\x0f\x01\x02\0\xff\0\0\0\xff\xff\0\0\0\0\0\0"  # aponta para além do fim
        Image.new("RGB", (40, 40), "white").save(photo, "JPEG", exif=about)
        code = SWALLOWED.split("def inspect")[0] + 'module["main"]("jpeg", sys.argv[2], "20", str(768 * 1024 * 1024))'
        self.assertIn(b'"ok": true', self.isolated(code, photo.getvalue()))

    def test_what_was_missing_in_the_middle_refuses_the_file(self):
        self.assertEqual(self.isolated(SWALLOWED, b""), b'{"ok": true, "pages": 1}\n%PDF')
        self.assertEqual(self.isolated(SWALLOWED, b"x"), b'{"ok": false, "reason": "invalido"}')

    def isolated(self, code: str, given: bytes) -> bytes:
        program = [sys.executable, "-I", "-S", "-c", code, str(sandbox._PROGRAM), sandbox._libraries()]
        ran = subprocess.run(program, input=given, capture_output=True, timeout=60, check=False)  # noqa: S603
        self.assertEqual(ran.returncode, 0, ran.stderr[-600:])
        return ran.stdout.strip()

    def test_it_can_only_compute(self):
        python = getattr(sys, "_base_executable", None) or sys.executable
        done = subprocess.run(  # noqa: S603
            [python, "-I", "-S", "-B", "-c", ATTEMPTS, str(sandbox._PROGRAM), sandbox._libraries()],
            capture_output=True,
            text=True,
            env=sandbox._environment(),
            check=False,
        )
        lines = done.stdout.split("\n")[:-1]
        self.assertEqual(len(lines), 8, done.stderr[-800:])
        self.assertTrue(all(line.startswith("recusado") for line in lines), lines)

    def test_no_secret_of_the_application_goes_along(self):
        with patch.dict(os.environ, {"POSTGRES_API_PASSWORD": "x", "OPENAI_API_KEY": "x", "PATH": "x"}):
            self.assertLessEqual(set(sandbox._environment()), {"SYSTEMROOT"})
            command = sandbox._command(FileKind.PNG, 20, 1)
        self.assertEqual(command[1:4], ["-I", "-S", "-B"])
        self.assertNotIn("app", inspect_file.__dict__)
        source = sandbox._PROGRAM.read_text(encoding="utf-8")
        self.assertNotIn("from app", source)
        self.assertNotIn("import app", source)

    def test_the_answer_of_the_process_is_not_trusted(self):
        good = b'{"ok": true, "pages": 1}\nconteudo'
        self.assertEqual(sandbox._read(good).content, b"conteudo")
        self.assertEqual(sandbox._read(b'{"ok": false, "reason": "<b>texto livre</b>"}\n').reason, "invalido")
        for answer in (
            b"",
            b"texto",
            b"[]",
            b"null\n",
            b'{"ok": true}\n',
            b'{"ok": false}\n',
            b'{"ok": true, "pages": "1"}\nx',
            b'{"ok": true, "pages": true}\nx',
            b'{"ok": true, "width": -1}\nx',
        ):
            with self.subTest(answer), self.assertRaises(Broken):
                sandbox._read(answer)

    def test_a_missing_library_is_told_to_who_runs_the_worker(self):
        with patch("importlib.util.find_spec", return_value=None), self.assertRaises(RuntimeError):
            sandbox._libraries()

    def test_nothing_is_left_on_disk(self):
        """Em uma pasta só deste teste: outra análise ao mesmo tempo neste computador não pode reprová-lo."""
        with tempfile.TemporaryDirectory() as folder, patch.object(tempfile, "tempdir", folder):
            wrapped = patch.object(sandbox.tempfile, "TemporaryDirectory", wraps=tempfile.TemporaryDirectory)
            with wrapped as made:
                for content in (GOOD[FileKind.PNG], b"\x89PNG\r\n\x1a\nlixo"):
                    sandbox.run(FileKind.PNG, content)
            self.assertEqual(made.call_count, 2)
            self.assertEqual([*Path(folder).iterdir()], [])


class SampleTests(unittest.TestCase):
    def test_the_samples_carry_what_they_say(self):
        self.assertTrue(all(kind_of(content) is kind for kind, content in GOOD.items()))


if __name__ == "__main__":
    unittest.main()
