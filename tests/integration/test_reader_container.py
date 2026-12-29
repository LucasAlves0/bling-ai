"""O leitor de anexos em um contêiner só dele, como a hospedagem deveria fazer (DT-52).

Os arquivos são inofensivos e nossos. O que se mede é a parede de fora: ela vale mesmo que um defeito no leitor passe
pelo filtro do kernel, que `test_attachment_isolation.py` já prova. A aplicação ainda não usa este contêiner.
"""

import json
import re
import shutil
import subprocess
import tempfile
import time
import unittest
import uuid
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

from attachment_samples import jpeg, manual, pdf

from app.attachments import sandbox
from app.attachments.files import FileKind
from app.attachments.sandbox import Broken, Inspected

ROOT = Path(__file__).parents[2]
DOCKER = shutil.which("docker")
IMAGE = "bling-ai-test-leitor"
WALLS = (
    *("--network", "none", "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges"),
    *("--pids-limit", "8", "--memory", "1g", "--memory-swap", "1g", "--cpus", "1", "--log-driver", "none"),
)
# Faz o papel de um código que já escapou do Python e do filtro: nenhuma porta de dentro foi fechada.
ESCAPED = """
import errno, json, os, pathlib, socket, sys
sys.stdin.buffer.read()
def write(path):
    try:
        return bool(pathlib.Path(path).write_text("x"))
    except OSError:
        return False
def way_out():
    with socket.socket() as one:
        one.settimeout(2)
        return errno.errorcode.get(one.connect_ex(("198.51.100.1", 80)))  # um endereço reservado para exemplos
known = dict(line.split(":", 1) for line in open("/proc/self/status"))
found = dict(
    saida=way_out(),
    grava=[one for one in ("leitor", "bibliotecas", "etc", "home", "tmp", "dev/shm") if write(f"/{one}/x")],
    ambiente=sorted(os.environ),
    usuario=os.getuid(),
    privilegios=int(known["CapEff"], 16),
    ganha_outros=known["NoNewPrivs"].strip() != "1",
    processos=sum(name.isdigit() for name in os.listdir("/proc")),
)
sys.stdout.buffer.write(json.dumps(dict(ok=True, pages=1, texts=[json.dumps(found)])).encode() + b"\\n%PDF-ficticio")
"""


# Os filhos dormem, e somem com o contêiner quando o primeiro termina.
MULTIPLIED = """
import json, os, sys, time
sys.stdin.buffer.read()
made = 0
try:
    while made < 100:
        if not os.fork():
            time.sleep(60)
        made += 1
except OSError:
    pass
sys.stdout.buffer.write(json.dumps(dict(ok=True, pages=made, texts=["x"] * made)).encode() + b"\\n%PDF-ficticio")
sys.stdout.flush()
os._exit(0)
"""


@unittest.skipUnless(DOCKER, "precisa do Docker")
class ReaderContainerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        pins = re.findall(r"(?mi)^(?:pillow|pypdf)==\S+", (ROOT / "requirements.txt").read_text("utf-8-sig"))
        with tempfile.TemporaryDirectory() as folder:
            for one in (ROOT / "app/attachments/inspect_file.py", Path(__file__).with_name("reader.Dockerfile")):
                shutil.copy(one, folder)
            subprocess.run(  # noqa: S603
                [DOCKER, "build", "-q", "-t", IMAGE, "-f", str(Path(folder) / "reader.Dockerfile")]
                + ["--build-arg", f"LIBRARIES={' '.join(pins)}", folder],
                check=True,
                capture_output=True,
                timeout=300,
            )

    def contained(self, kind: FileKind, content: bytes, *program: str, seconds: float = 60) -> Inspected:
        """O mesmo `sandbox.run`, com o programa dentro das paredes. Só o comando muda."""
        self.name = f"teseu-leitor-{uuid.uuid4().hex[:8]}"
        inside = program or ("/leitor/inspect_file.py", str(kind), "/bibliotecas", "20", str(sandbox.MEMORY))
        # O prazo também vale dentro: encerrar o `docker run` deste lado não encerra o contêiner.
        command = [DOCKER, "run", "--rm", "-i", "--name", self.name, *WALLS, IMAGE]
        command += ["timeout", "-s", "KILL", str(int(seconds)), "python", "-I", "-S", "-B", *inside]
        with (
            # No Windows, o limite cairia sobre o programa do Docker, que não é quem lê o arquivo.
            patch.object(sandbox, "_confined", lambda *_: nullcontext()),
            patch.object(sandbox, "_command", lambda *_: command),
            patch.object(
                sandbox, "_environment", lambda: None
            ),  # quem precisa do ambiente é o Docker, e ele não o passa
        ):
            return sandbox.run(kind, content, seconds=seconds + 30)

    def alive(self) -> bool:
        listed = subprocess.run(  # noqa: S603
            [DOCKER, "ps", "-aq", "--filter", f"name={self.name}"], capture_output=True, check=True, timeout=60
        )
        return bool(listed.stdout.strip())

    def test_it_reads_the_same_as_here(self):
        for kind, content in (
            (FileKind.JPEG, jpeg()),
            (FileKind.PDF, manual("Código: 0012-A", "Tensão: 127 V")),
            (FileKind.PDF, pdf(password="ficticia")),
        ):
            with self.subTest(kind):
                inside, here = self.contained(kind, content), sandbox.run(kind, content)
                same = lambda one: (one.reason, one.pages, one.width, one.height, one.texts)  # noqa: E731
                self.assertEqual(same(inside), same(here))
                self.assertFalse(self.alive())

    def test_whoever_escapes_the_reader_finds_nothing(self):
        found = json.loads(self.contained(FileKind.PDF, b"x", "-c", ESCAPED).texts[0])
        self.assertLessEqual(found.pop("processos"), 2)  # ele e quem conta o prazo
        self.assertEqual({one for one in found.pop("ambiente") if "PYTHON" not in one and one != "GPG_KEY"},
                         {"PATH", "HOSTNAME", "HOME", "LANG"})  # fmt: skip
        # /dev/shm é memória do próprio contêiner, com 64 MB, e some com ele.
        self.assertEqual(found, {"saida": "ENETUNREACH", "grava": ["dev/shm"], "usuario": 10001,
                                 "privilegios": 0, "ganha_outros": False})  # fmt: skip

    def test_processes_have_a_limit(self):
        self.assertLess(self.contained(FileKind.PDF, b"x", "-c", MULTIPLIED).pages, 8)
        self.assertFalse(self.alive())

    def test_memory_and_time_end_there(self):
        for name, code, seconds in (
            ("memória", "x = bytearray(3 * 2**30); x[::4096] = b'1' * len(x[::4096])", 40),
            ("tempo", "import time; time.sleep(600)", 3),
        ):
            with self.subTest(name):
                started = time.monotonic()
                with self.assertRaises(Broken):
                    self.contained(FileKind.PDF, b"x", "-c", code, seconds=seconds)
                self.assertLess(time.monotonic() - started, 25)  # a memória acaba antes do prazo dela
                self.assertFalse(self.alive())


if __name__ == "__main__":
    unittest.main()
