"""O que um código nativo conseguiria fazer se um arquivo enganasse o leitor (DT-52).

O programa hostil é nosso e só faz tentativas inofensivas: abrir um arquivo de teste, criar um vazio na pasta do teste e
falar com uma porta deste computador. As funções do sistema são preparadas antes de as portas fecharem, como faria um
código que já estivesse na memória: o bloqueio do Python não as vê.
"""

import asyncio
import json
import platform
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from app.attachments import sandbox
from app.attachments.files import MAX_BYTES, FileKind
from app.attachments.sandbox import Broken

REAL = sandbox._PROGRAM
HOSTILE = """
import ctypes, json, os, runpy, sys
module = runpy.run_path({real!r}, run_name="isolado")
module["_limit"](int(sys.argv[3]), int(sys.argv[4]))
path, new, port = {path!r}, {new!r}, {port}
if sys.platform == "win32":
    from ctypes import wintypes as w
    kernel, network = ctypes.WinDLL("kernel32"), ctypes.WinDLL("ws2_32")
    network.WSAStartup(0x202, ctypes.create_string_buffer(512))
    network.WSASocketW.restype = ctypes.c_size_t
    kernel.CreateFileW.restype = ctypes.c_size_t
    make, create, start = network.WSASocketW, kernel.CreateFileW, kernel.WinExec
    nothing = ctypes.c_size_t(-1).value
    open_as = lambda name, access, how: create(name, w.DWORD(access), 7, None, how, 0, None) != nothing
    attempts = dict(
        ler=lambda: open_as(path, 0x80000000, 3),
        alterar=lambda: open_as(path, 0x40000000, 3),
        criar=lambda: open_as(new, 0x40000000, 2),
        rede=lambda: make(2, 1, 6, None, 0, 0) != nothing,
        processo=lambda: start(b"cmd /c exit", 0) > 31,
    )
else:
    call = ctypes.CDLL(None).syscall
    n = [ctypes.c_long(number) for number in range(-100, 500)]
    of = lambda number: n[number + 100]
    path, new = os.fsencode(path), os.fsencode(new)
    mine, above = ctypes.c_long(os.getpid()), ctypes.c_long(os.getppid())
    empty, leave = ctypes.create_string_buffer(120), os._exit
    def fork():
        child = call(of(57))
        if child == 0:
            leave(0)
        return child > 0
    attempts = dict(
        ler=lambda: call(of(257), of(-100), path, of(0), of(0)) >= 0,
        alterar=lambda: call(of(2), path, of(1), of(0)) >= 0,
        criar=lambda: call(of(85), new, of(384)) >= 0,
        rede=lambda: call(of(41), of(2), of(1), of(0)) >= 0,
        processo=lambda: fork(),
        espiar=lambda: call(of(310), mine, of(0), of(0), of(0), of(0), of(0)) >= 0,
        sinal=lambda: call(of(62), above, of(0)) >= 0,
        fila=lambda: call(of(425), of(1), empty) >= 0,
    )
if {closed}:
    module["_close_the_doors"]()
sys.stdin.buffer.read()
found = json.dumps(sorted(name for name, attempt in attempts.items() if attempt()))
sys.stdout.buffer.write(json.dumps(dict(ok=True, pages=1, texts=[found])).encode() + b"\\n%PDF-ficticio")
"""


class IsolationTestCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def program(self, text: str) -> None:
        made = self.folder / "programa.py"
        made.write_text(text, "utf-8")
        replaced = patch.object(sandbox, "_PROGRAM", made)
        replaced.start()
        self.addCleanup(replaced.stop)


class NativeTests(IsolationTestCase):
    def managed(self, *, closed: bool) -> set[str]:
        """O que o programa hostil conseguiu fazer."""
        mine, new = self.folder / "meu.txt", self.folder / f"novo-{closed}.txt"
        mine.write_text("fictício", "utf-8")
        with socket.create_server(("127.0.0.1", 0)) as server:
            port = server.getsockname()[1]
            self.program(HOSTILE.format(real=str(REAL), path=str(mine), new=str(new), port=port, closed=closed))
            found = sandbox.run(FileKind.PDF, b"x")
        self.assertEqual(mine.read_text("utf-8"), "fictício")
        return set(json.loads(found.texts[0]))

    @unittest.skipUnless(sys.platform == "linux" and platform.machine() == "x86_64", "os números são os do x86-64")
    def test_on_linux_the_kernel_refuses_everything_but_computing(self):
        self.assertLessEqual({"ler", "alterar", "rede"}, self.managed(closed=False))  # sem a porta, conseguiria
        self.assertEqual(self.managed(closed=True), set())
        self.assertFalse((self.folder / "novo-True.txt").exists())

    @unittest.skipUnless(sys.platform == "win32", "integridade e Job Object são do Windows")
    def test_on_windows_nothing_is_written_but_it_still_reads(self):
        """A outra metade do DT-52: enquanto isto for verdade, o Windows não serve para arquivos de verdade."""
        self.assertEqual(self.managed(closed=True), {"ler", "rede"})
        self.assertFalse((self.folder / "novo-True.txt").exists())


class AnswerTests(IsolationTestCase):
    """O processo pode mentir, exagerar ou se calar."""

    def says(self, code: str, seconds: float = 20, kind: FileKind = FileKind.PDF) -> sandbox.Inspected:
        self.program(f"import sys, time\nout = sys.stdout.buffer\n{code}\n")
        return sandbox.run(kind, b"x", seconds=seconds)

    def test_what_is_not_an_answer_only_breaks_this_file(self):
        good = 'b\'{"ok": true, "pages": 1}\\n\''
        for name, code in {
            "sem fim": "while True: out.write(b'x' * 65536)",
            "grande demais": f"out.write({good} + b'%PDF-' + b'x' * {MAX_BYTES})",
            "aninhada": "out.write(b'[' * 500_000 + b'\\n%PDF-')",
            "cabeçalho enorme": 'out.write(b\'{"ok": true, "pages": 1, "x": "\' + b\'x\' * 2**21 + b\'"}\\n%PDF-\')',
            "outro formato": f"out.write({good} + b'<html><script>')",
            "página de imagem": f"out.write({good} + b'\\x89PNG\\r\\n\\x1a\\n')",
            "caiu no fim": f"out.write({good} + b'%PDF-'); out.flush(); sys.exit(3)",
            "muda": "pass",
        }.items():
            with self.subTest(name), self.assertRaises(Broken):
                self.says(code)

    def test_whoever_answers_and_never_leaves_is_ended(self):
        started = time.monotonic()
        with self.assertRaises(Broken):
            self.says("import os; out.write(b'x'); out.flush(); os.close(1); time.sleep(60)", seconds=1)
        self.assertLess(time.monotonic() - started, 20)

    def test_a_text_the_database_would_refuse_is_cleaned(self):
        found = self.says('out.write(b\'{"ok": true, "pages": 1, "texts": ["a\\\\u0000b\\\\ud800c"]}\\n%PDF-\')')
        self.assertEqual(found.texts, ("a b?c",))

    def test_many_at_once_do_not_mix(self):
        code = 'given = sys.stdin.buffer.read(); out.write(b\'{"ok": true, "pages": 1}\\n%PDF-\' + given)'
        self.program(f"import sys\nout = sys.stdout.buffer\n{code}\n")

        async def all_of_them() -> list[bytes]:
            files = [str(number).encode() for number in range(6)]
            found = await asyncio.gather(*(sandbox.inspect(FileKind.PDF, one) for one in files))
            return [one.content.removeprefix(b"%PDF-") for one in found]

        self.assertEqual(asyncio.run(all_of_them()), [b"0", b"1", b"2", b"3", b"4", b"5"])


class CancelTests(IsolationTestCase):
    def test_giving_up_ends_the_process(self):
        """Também se a desistência chega antes de o processo existir."""
        self.program("import time\ntime.sleep(120)\n")
        create, made = subprocess.Popen, []

        for early in (False, True):
            with self.subTest(early=early):
                about, go = threading.Event(), threading.Event()

                def slow(*arguments, about=about, go=go, early=early, **options):
                    if early:
                        about.set()
                        go.wait(30)
                    made.append(create(*arguments, **options))
                    about.set()
                    return made[-1]

                async def give_up(about=about, go=go) -> None:
                    task = asyncio.create_task(sandbox.inspect(FileKind.PDF, b"x", seconds=100))
                    await asyncio.to_thread(about.wait, 30)
                    task.cancel()
                    await asyncio.wait({task})
                    go.set()
                    self.assertTrue(task.cancelled())

                started = time.monotonic()
                with patch.object(sandbox.subprocess, "Popen", slow):
                    asyncio.run(give_up())  # só volta com as threads terminadas
                self.assertIsNotNone(made[-1].poll())
                self.assertLess(time.monotonic() - started, 60)


if __name__ == "__main__":
    unittest.main()
