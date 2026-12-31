"""O leitor como serviço, com as paredes de `compose.reader.yaml`: o worker de um lado, o contêiner sem nada do outro.

Precisa do Docker. Os arquivos são inofensivos e nossos. A aplicação ainda não usa este serviço (DT-52).
"""

import base64
import json
import shutil
import subprocess
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from attachment_samples import ACTIVE, jpeg, manual, pdf

from app.attachments import sandbox
from app.attachments.files import FileKind

ROOT = Path(__file__).parents[2]
DOCKER = shutil.which("docker")
TEMPORARY = "/tmp:size=1m,mode=1777,noexec"  # noqa: S108 (dentro do contêiner, e só dele)
WALLS = {
    "usuário comum": (["--user", "10001:10001"], ["--user", "0:0"]),
    "nenhum privilégio": (["--cap-drop", "ALL"], []),
    "nenhum privilégio novo": (["--security-opt", "no-new-privileges"], []),
    "disco só de leitura": (["--read-only"], []),
    "sem rede": (["--network", "none"], ["--network", "INTERNA"]),  # sem saída, mas com vizinhos
    "limite de memória": (["--memory", "512m"], []),
    "limite de processos": (["--pids-limit", "32"], ["--pids-limit", "4617"]),  # como o systemd deixa
    "limite de processador": (["--cpus", "1"], []),
    "sem outras variáveis": ([], ["--env", "POSTGRES_WORKER_PASSWORD=ficticia"]),
}
# Faz o papel do worker: outro contêiner, com o mesmo volume.
WORKER = """
import asyncio, base64, json, sys
from app.attachments.files import FileKind
from app.attachments.remote import RemoteReader
from app.attachments.sandbox import Broken, ReaderUnavailable
async def one(kind, content):
    try:
        found = await RemoteReader("/canal/leitor.sock").inspect(FileKind(kind), base64.b64decode(content))
    except (Broken, ReaderUnavailable) as exc:
        return type(exc).__name__
    return [found.reason, found.pages, found.width, found.height, list(found.texts), len(found.content)]
async def all_of_them():
    return [await one(*given) for given in json.load(sys.stdin)]
print(json.dumps(asyncio.run(all_of_them())))
"""
# No lugar do leitor, um programa que já escapou do filtro procura o arquivo de outra pessoa na memória do serviço.
PEEK = """
import json, os, sys
sys.stdin.buffer.read()
found = []
for name in ("mem", "environ", "maps", "fd"):
    try:
        path = f"/proc/{os.getppid()}/{name}"
        os.listdir(path) if name == "fd" else open(path, "rb").close()
        found.append(name)
    except OSError:
        pass
print(json.dumps(dict(ok=True, pages=1, texts=[json.dumps(found)])))
print("%PDF-ficticio", end="")
"""
HOLDER = f"""
import pathlib, sys
from app.attachments import remote, sandbox
from app.attachments.files import FileKind
if missing := remote.missing_walls():
    sys.exit(str(missing))
made = pathlib.Path("/tmp/programa.py")
made.write_text({PEEK!r})
sandbox._PROGRAM = made
remote._unseen()
print(sandbox.run(FileKind.PDF, b"x").texts[0])
"""


def docker(*arguments: str, given: str = "", check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(  # noqa: S603
        [DOCKER, *arguments], input=given, capture_output=True, text=True, encoding="utf-8", check=check, timeout=300
    )


@unittest.skipUnless(DOCKER, "precisa do Docker")
class ReaderServiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.project = f"teseu-leitor-{uuid.uuid4().hex[:8]}"
        cls.addClassCleanup(cls.compose, "down", "--volumes", "--rmi", "local")
        cls.compose("up", "--detach", "--build", "--wait", "--wait-timeout", "90")
        cls.image = f"{cls.project}-leitor"

    @classmethod
    def compose(cls, *arguments: str) -> str:
        return docker("compose", "-f", str(ROOT / "compose.reader.yaml"), "-p", cls.project, *arguments).stdout

    def asked(self, *files: tuple[FileKind, bytes]) -> list:
        given = json.dumps([(kind, base64.b64encode(content).decode()) for kind, content in files])
        volume = f"{self.project}_canal:/canal"
        ran = docker("run", "--rm", "-i", "--network", "none", "-v", volume, self.image, "python", "-c", WORKER,
                     given=given)  # fmt: skip
        return json.loads(ran.stdout)

    def test_1_the_worker_gets_the_same_as_from_a_process_of_its_own(self):
        files = [
            (FileKind.JPEG, jpeg()),
            (FileKind.PDF, manual("Código: 0012-A", "Tensão: 127 V")),
            (FileKind.PDF, pdf(password="ficticia")),
            (FileKind.PDF, ACTIVE["abre com um script"]),
            (FileKind.PDF, b"%PDF-1.7 cortado"),
        ]
        here = [sandbox.run(*one) for one in files]
        found = self.asked(*files)
        self.assertEqual([one[:5] for one in found],
                         [[one.reason, one.pages, one.width, one.height, list(one.texts)] for one in here])  # fmt: skip
        self.assertEqual([one[0] for one in found], [None, None, "protegido", "conteudo_ativo", "invalido"])
        logs = self.compose("logs", "--no-log-prefix")
        self.assertIn("Leitor de arquivos pronto.", logs)
        self.assertNotIn("0012", logs)

    def test_the_contract_that_another_repository_uses(self):
        """docs/ATTACHMENTS.md, "O contrato do leitor". Mudar algo daqui pede outro número."""
        label = docker("image", "inspect", "--format", '{{index .Config.Labels "teseu.reader.contract"}}', self.image)
        self.assertEqual(label.stdout.strip(), "1")
        asked = ("python", "-m", "app.attachments.inspect_file", "pdf", "/bibliotecas", "20", str(768 * 1024 * 1024))
        for content, expected in (
            (manual("Código: 0012-A"), {"ok": True, "pages": 1, "missing": None}),
            (b"%PDF-1.7 cortado", {"ok": False, "reason": "invalido"}),
        ):
            ran = subprocess.run(  # noqa: S603
                [DOCKER, "run", "--rm", "-i", "--network", "none", self.image, *asked],
                input=content, capture_output=True, check=True, timeout=120,
            )  # fmt: skip
            said, _, copy = ran.stdout.partition(b"\n")
            said = json.loads(said)
            self.assertEqual({one: said[one] for one in expected}, expected)
            self.assertEqual((copy.startswith(b"%PDF-"), "0012-A" in str(said.get("texts"))), (said["ok"],) * 2)

    def test_2_stopped_it_is_unavailable_and_comes_back_by_itself(self):
        one = (FileKind.PDF, manual("Texto"))
        self.compose("stop")
        self.assertEqual(self.asked(one), ["ReaderUnavailable"])  # o socket que ficou para trás não engana
        self.compose("up", "--detach", "--wait", "--wait-timeout", "90")
        self.assertEqual(self.asked(one)[0][:2], [None, 1])

    def test_without_any_one_of_the_walls_it_does_not_start(self):
        network = f"{self.project}-interna"
        docker("network", "create", "--internal", network)
        self.addCleanup(docker, "network", "rm", network)

        def without(name: str) -> str:
            around = [part for one, (wall, broken) in WALLS.items() for part in (broken if one == name else wall)]
            around = [network if part == "INTERNA" else part for part in around]
            ran = docker("run", "--rm", *around, self.image, check=False)
            self.assertEqual(ran.returncode, 1, ran.stderr)
            return ran.stderr.strip()

        with ThreadPoolExecutor(3) as pool:
            said = dict(zip(WALLS, pool.map(without, WALLS), strict=True))
        # Trocar o usuário para o administrador só tira a primeira: as outras continuam de pé.
        self.assertEqual(said, {name: f"O leitor não inicia sem: {name}." for name in WALLS})

    def test_who_escapes_cannot_read_what_the_service_holds(self):
        around = [part for wall, _ in WALLS.values() for part in wall]
        ran = docker("run", "--rm", *around, "--tmpfs", TEMPORARY, self.image, "python", "-c",
                     HOLDER)  # fmt: skip
        self.assertEqual(json.loads(ran.stdout), [])


if __name__ == "__main__":
    unittest.main()
