"""O ClamAV de verdade e o caminho inteiro da DT-52: envio, quarentena, ClamAV, leitor isolado e banco.

O worker roda em Linux, em um contêiner próprio, na rede do ClamAV e com o volume do leitor. A única "ameaça" é o
arquivo EICAR, inofensivo e feito para isto, e ele só existe na memória. A aplicação ainda não usa nada daqui.

A lista de ameaças tem mais de 100 MB e vem do projeto ClamAV. Para não a baixar a cada execução, quem depende dela só
roda com `TESEU_CLAMAV` igual ao nome do projeto já no ar (docs/ATTACHMENTS.md). O resto roda sempre que houver Docker.
"""

import io
import json
import os
import shutil
import subprocess
import time
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import support
from access_support import identity
from attachment_samples import ACTIVE, jpeg, manual
from pypdf import PdfWriter
from pypdf.generic import ArrayObject, DecodedStreamObject, DictionaryObject, NameObject, TextStringObject
from session_support import FABIO, A
from test_attachments import AttachmentTestCase

from app.config import WorkerDatabase

ROOT = Path(__file__).parents[2]
DOCKER = shutil.which("docker")
RUNNING = os.environ.get("TESEU_CLAMAV", "")
WORKER_IMAGE = "teseu-dt52-worker-teste"
# Aos pedaços, para que o antivírus de quem baixar o projeto não apague este arquivo.
EICAR = ("X5O!P%@AP[4\\PZX54(P^)7CC)7}$" + "EICAR-STANDARD-" + "ANTIVIRUS-TEST-FILE!" + "$H+H*").encode()
# Uma volta do worker de verdade, com o banco, o ClamAV e o leitor. Só diz o que ficou no registro.
TURN = """
import asyncio, json, logging, sys
from app.attachments.clamav import ClamAV
from app.attachments.processing import attachment_chore
from app.attachments.remote import RemoteReader
from app.config import WorkerDatabase
from app.database.engine import Database
from app.runtime import new_event_loop
given = json.load(sys.stdin)
logging.basicConfig(level=logging.INFO, stream=sys.stdout, format="%(message)s")
async def main():
    database = Database(WorkerDatabase(_env_file=None, **given["database"]))
    try:
        chore = attachment_chore(ClamAV("clamd"), inspect=RemoteReader("/canal/leitor.sock").inspect)
        await chore.do(database)
    finally:
        await database.close()
with asyncio.Runner(loop_factory=new_event_loop) as runner:
    runner.run(main())
"""
# Uma lista de ameaças vazia de verdade: o programa inicia, mas não tem a lista do projeto, e não pode aprovar nada.
ALONE = """
import asyncio
from app.attachments.clamav import ClamAV
from app.attachments.processing import ScannerUnavailable
async def main():
    scanner = ClamAV("clamd")
    print(await scanner._ask(b"zINSTREAM\\0", b"arquivo comum"))
    try:
        print(await scanner.scan(b"arquivo comum"))
    except ScannerUnavailable:
        print("indisponivel")
asyncio.run(main())
"""


def carrying(content: bytes) -> bytes:
    """Um PDF com outro arquivo dentro, comprimido. O EICAR só vale no começo de um conteúdo, e não solto em um PDF."""
    inside = DecodedStreamObject()
    inside.set_data(content)
    inside = inside.flate_encode()
    inside[NameObject("/Type")] = NameObject("/EmbeddedFile")
    writer = PdfWriter()
    writer.add_blank_page(200, 200)
    place = writer._add_object(inside)
    files = ArrayObject([TextStringObject("teste.txt"), DictionaryObject({NameObject("/EF"): place})])
    tree = DictionaryObject({NameObject("/Names"): files})
    writer.root_object[NameObject("/Names")] = DictionaryObject({NameObject("/EmbeddedFiles"): tree})
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def docker(*arguments: str, given: str | None = None, check: bool = True) -> str:
    ran = subprocess.run(  # noqa: S603
        [DOCKER, *arguments], input=given, capture_output=True, text=True, encoding="utf-8", timeout=600, check=False
    )
    if check and ran.returncode:
        raise AssertionError(ran.stderr[-1500:])
    return ran.stdout


def build_worker() -> None:
    docker("build", "--quiet", "--tag", WORKER_IMAGE, str(ROOT))


@unittest.skipUnless(DOCKER, "precisa do Docker")
class WallsTests(unittest.TestCase):
    """O que se confere sem a lista de ameaças do projeto."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.asked = json.loads(
            docker("compose", "-f", str(ROOT / "compose.scanner.yaml"), "config", "--format", "json")
        )

    def test_who_receives_files_has_no_internet_and_who_has_it_receives_none(self):
        services, networks = self.asked["services"], self.asked["networks"]
        self.assertEqual({one: list(services[one]["networks"]) for one in services},
                         {"lista": ["saida"], "clamd": ["analise"]})  # fmt: skip
        self.assertEqual({one: networks[one].get("internal", False) for one in networks},
                         {"saida": False, "analise": True})  # fmt: skip
        for name, one in services.items():
            with self.subTest(name):
                self.assertNotIn("ports", one)
                self.assertNotIn("environment", one)
                self.assertEqual((one["read_only"], one["cap_drop"], one["user"]), (True, ["ALL"], "100:101"))
                self.assertEqual(one["security_opt"], ["no-new-privileges:true"])
                self.assertIn("@sha256:", one["image"])
                self.assertGreater(int(one["mem_limit"]), 0)
        options = networks["analise"]["driver_opts"]
        self.assertEqual(options, {"com.docker.network.bridge.gateway_mode_ipv4": "isolated"})
        self.assertTrue(services["clamd"]["volumes"][0]["read_only"])  # quem lê arquivos não muda a lista

    def test_a_scanner_without_the_real_list_approves_nothing(self):
        """O programa de verdade, com uma lista só nossa: ele diz "OK", e isso não basta."""
        build_worker()
        name = f"teseu-clamav-{uuid.uuid4().hex[:8]}"
        self.addCleanup(docker, "network", "rm", name, check=False)
        self.addCleanup(docker, "rm", "--force", name, check=False)
        docker("network", "create", "--internal", name)
        start = (
            "mkdir /tmp/lista && "
            "echo 'Inventada.Para-Testes:0:*:414d4541434120494e56454e54414441' > /tmp/lista/a.ndb && "
            "printf 'DatabaseDirectory /tmp/lista\\nForeground yes\\nTCPSocket 3310\\n' > /tmp/clamd.conf && "
            "exec clamd --foreground --config-file=/tmp/clamd.conf"
        )
        docker("run", "--detach", "--name", name, "--network", name, "--network-alias", "clamd", "--user", "100:101",
               "--cap-drop", "ALL", "--read-only", "--tmpfs", "/tmp:size=8m,mode=1777", "--entrypoint", "sh",  # noqa: S108
               self.asked["services"]["clamd"]["image"], "-c", start)  # fmt: skip
        ready = "for i in $(seq 60); do echo PING | nc -w 2 127.0.0.1 3310 | grep PONG && exit; sleep 1; done; exit 1"
        docker("exec", name, "sh", "-c", ready)
        said = docker("run", "--rm", "-i", "--network", name, WORKER_IMAGE, "python", "-", given=ALONE)
        self.assertEqual(said.split("\n")[:2], ["stream: OK", "indisponivel"])


@unittest.skipUnless(DOCKER and RUNNING, "precisa do ClamAV com a lista de ameaças: TESEU_CLAMAV")
class WholePathTests(AttachmentTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        build_worker()
        cls.project = f"teseu-leitor-{uuid.uuid4().hex[:8]}"
        cls.addClassCleanup(cls.reader, "down", "--volumes", "--rmi", "local")
        cls.reader("up", "--detach", "--build", "--wait", "--wait-timeout", "90")

    @classmethod
    def reader(cls, *arguments: str) -> None:
        docker("compose", "-f", str(ROOT / "compose.reader.yaml"), "-p", cls.project, *arguments)

    def turn(self) -> str:
        """O worker em Linux, com as paredes dele: só a rede do ClamAV, a do banco e o volume do leitor."""
        name = f"teseu-worker-{uuid.uuid4().hex[:8]}"
        database = {
            "APP_ENV": "test", "host": "postgres", "port": 5432, "db": self.name, "sslmode": "prefer", "pool_size": 5,
            "user": support.VARIABLES["POSTGRES_USER"],
            WorkerDatabase.credential_variable: support.VARIABLES[WorkerDatabase.credential_variable],
        }  # fmt: skip
        given = json.dumps({"database": database})
        docker("create", "--interactive", "--rm", "--name", name, "--network", f"{support.PROJECT}_default",
               "--user", "10001:10001", "--cap-drop", "ALL", "--read-only", "--security-opt", "no-new-privileges",
               "-v", f"{self.project}_canal:/canal", WORKER_IMAGE, "python", "-c", TURN)  # fmt: skip
        self.addCleanup(docker, "rm", "--force", name, check=False)
        docker("network", "connect", f"{RUNNING}_analise", name)
        return docker("start", "--attach", "--interactive", name, given=given)

    def wait_for(self, name: str) -> None:
        state = "{{.State.Health.Status}}"
        for _ in range(120):
            if docker("inspect", name, "--format", state).strip() == "healthy":
                return
            time.sleep(1)
        self.fail(f"{name} não voltou")

    def again(self) -> None:
        self.query("UPDATE attachments SET retry_at = now() - interval '1 second' WHERE state = 'quarantine'")

    def states(self) -> list[tuple]:
        return self.query("SELECT state, reason, attempts FROM attachments ORDER BY created_at")

    async def test_each_file_gets_its_own_answer(self):
        files = (
            (manual("Código: 0012-A", "Tensão: 127 V"), "ready", None),
            (jpeg(), "ready", None),
            (carrying(EICAR), "rejected", "ameaca"),
            (carrying(b"um arquivo comum"), "rejected", "conteudo_ativo"),  # o ClamAV aprova, e o leitor não
            (carrying(bytes(80_000_000)), "rejected", "nao_conferido"),  # cresce ao abrir, além do limite do ClamAV
            (ACTIVE["abre com um script"], "rejected", "conteudo_ativo"),
            (b"%PDF-1.7 cortado", "rejected", "invalido"),
        )
        for start in (0, 4):  # até cinco por pergunta
            place = await self.talk("Que peça é esta?")
            for content, _, _ in files[start : start + 4]:
                await self.send(content, "arquivo", place=place)
        with ThreadPoolExecutor(2) as pool:  # dois workers, em dois contêineres, sem que um pegue o do outro
            said = "".join(pool.map(lambda _: self.turn(), range(2)))
        self.assertEqual(self.states(), [(state, reason, 1) for _, state, reason in files])
        self.assertNotIn("0012", said)
        # O que foi recusado não fica guardado, e do que foi aprovado só há a cópia limpa.
        kept = [bytes(content) for (content,) in self.query("SELECT content FROM attachment_contents")]
        self.assertEqual((len(kept), files[0][0] in kept, files[1][0] in kept), (2, False, False))
        self.assertEqual(self.turn(), "")  # outra volta não acha nada para refazer

    async def test_whatever_is_missing_keeps_the_file_in_quarantine(self):
        """Os serviços de verdade são desligados, e a lista volta a ser carregada quando o ClamAV liga."""
        await self.send(manual("Código: 0012-A"), "comum.pdf")
        for missing in (f"{RUNNING}-clamd-1", f"{self.project}-leitor-1"):
            with self.subTest(missing):
                docker("stop", missing)
                try:
                    said = self.turn()
                finally:
                    docker("start", missing)
                    self.wait_for(missing)
                self.assertIn("continua em quarentena", said)
                self.assertNotIn("0012", said)
                self.assertEqual(self.states(), [("quarantine", None, 0)])
                self.again()
        self.turn()
        self.assertEqual(self.states()[0][0], "ready")

    def test_who_receives_files_has_nowhere_to_send_them(self):
        """De dentro do ClamAV no ar: nenhuma rota para fora, nenhum nome, e nem a máquina que o hospeda."""
        clamd = f"{RUNNING}-clamd-1"
        routes = docker("exec", clamd, "cat", "/proc/net/route").splitlines()[1:]
        self.assertEqual([route.split()[2] for route in routes], ["00000000"])  # só os vizinhos, sem um portão
        inside = json.loads(docker("network", "inspect", f"{RUNNING}_analise"))[0]
        self.assertTrue(inside["Internal"])
        self.assertFalse([one["Gateway"] for one in inside["IPAM"]["Config"] if one.get("Gateway")])
        found = docker("exec", clamd, "sh", "-c", "nslookup -timeout=2 example.com || echo ninguem", check=False)
        self.assertIn("ninguem", found)

    async def test_who_lost_access_has_nothing_analysed(self):
        place = await self.talk("Oi", who=identity(FABIO))
        await self.send(manual("Código: 0012-A"), "comum.pdf", tab=await self.signed_in(FABIO, A), place=place)
        change = "UPDATE company_memberships SET deactivated_at = {} WHERE user_id = %s AND company_id = %s"
        self.query(change.format("now()"), FABIO, A)
        self.assertEqual(self.turn(), "")
        self.assertEqual(self.states(), [("quarantine", None, 0)])
        self.query(change.format("NULL"), FABIO, A)
        self.turn()
        self.assertEqual(self.states(), [("ready", None, 1)])


if __name__ == "__main__":
    unittest.main()
