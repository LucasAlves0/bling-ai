"""A demonstração local abre, funciona e não deixa nada para trás. Ela é o que o proprietário usa para conferir."""

import asyncio
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

import httpx2
from support import ROOT, database_names, eventually

from app.http_security import COMPUTER_COOKIE, CONTEXT_HEADER, SESSION_COOKIE


def free_port() -> int:
    """Uma porta livre cuja seguinte também está: a demonstração usa duas."""
    while True:
        with socket.socket() as first, socket.socket() as second:
            first.bind(("127.0.0.1", 0))
            port = first.getsockname()[1]
            try:
                second.bind(("127.0.0.1", port + 1))
            except OSError:
                continue
            return port


def listening(port: int) -> bool:
    with socket.socket() as probe:
        return probe.connect_ex(("127.0.0.1", port)) == 0


class DemoTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.log = Path(folder.name, "saida.txt")
        self.output = self.log.open("wb")
        self.addCleanup(self.output.close)

    def printed(self) -> str:
        return self.log.read_text(encoding="utf-8", errors="replace")

    async def owner(self, http, register: str, page: str, port: int) -> dict:
        entered = await http.post(f"{register}/entrar/ana")
        origin = f"http://teseu-demo.localhost:{port}"
        who = {
            "host": f"teseu-demo.localhost:{port}",
            "cookie": f"{SESSION_COOKIE}={entered.cookies[SESSION_COOKIE]}",
            "origin": origin,
        }
        return who | {CONTEXT_HEADER: (await http.get(f"{page}/sessao", headers=who)).json()["contexto"]}

    async def test_a_sale_becomes_a_suggestion_and_the_end_cleans_up(self):
        port = free_port()
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0
        process = subprocess.Popen(  # noqa: S603, ASYNC220
            [sys.executable, "-X", "utf8", str(Path(ROOT, "tests/integration/demo.py")), str(port)],
            # O que estiver no ambiente não pode entrar: com este endereço, a demonstração nem abriria.
            env=os.environ | {"POSTGRES_HOST": "nao-existe.example", "ACCESS_PUBLIC_URL": "http://outro.localhost:1"},
            stdout=self.output,
            stderr=subprocess.STDOUT,
            creationflags=flags,
        )
        self.addCleanup(process.wait, 30)
        self.addCleanup(process.kill)
        page, register = f"http://127.0.0.1:{port}", f"http://127.0.0.1:{port + 1}"

        def opened() -> bool:
            self.assertIsNone(process.poll(), "A demonstração encerrou antes de abrir.")
            return listening(port) and listening(port + 1)  # são dois servidores, e um abre antes do outro

        await eventually(opened, 180)
        async with httpx2.AsyncClient(timeout=30) as http:
            self.assertIn("Caixa de Fábio", (await http.get(register)).text)
            await http.post(f"{register}/caixa/0/abrir")
            entered = await http.post(f"{register}/entrar/0")
            self.assertEqual(entered.headers["location"], f"http://teseu-demo.localhost:{port}/")
            cookies = "; ".join(f"{name}={entered.cookies[name]}" for name in (SESSION_COOKIE, COMPUTER_COOKIE))
            who = {"host": f"teseu-demo.localhost:{port}", "cookie": cookies}
            who[CONTEXT_HEADER] = (await http.get(f"{page}/sessao", headers=who)).json()["contexto"]
            # A página se apresenta assim ao abrir: sem isso, o computador não é o autorizado.
            origin = {"origin": f"http://teseu-demo.localhost:{port}"}
            shown = await http.post(f"{page}/sessao/computador", headers=who | origin, json={})
            self.assertEqual(shown.status_code, 200, shown.text)
            for _ in range(60):
                answer = await http.get(f"{page}/sugestoes", headers=who)
                if found := answer.json()["sugestoes"]:
                    break
                await asyncio.sleep(0.5)
            self.assertEqual([one["sugerido"]["descricao"] for one in found], ["Retentor da bomba"])
            asking = {"chave": "00000000-0000-4000-8000-000000000001"}
            talk = (await http.post(f"{page}/conversas", headers=who | origin, json=asking)).json()["id"]
            asking["mensagem"] = "Tem retentor em estoque?"
            told = await http.post(f"{page}/conversas/{talk}/perguntas", headers=who | origin, json=asking)
            self.assertIn("Retentor da bomba", told.text)
            sent = {"x-anexo-chave": asking["chave"], "x-anexo-nome": "etiqueta.png"}
            path = f"{page}/conversas/{talk}/anexos"
            label = (await http.get(f"{register}/arquivos/etiqueta.png")).content
            file = await http.post(path, headers=who | origin | sent, content=label)
            self.assertEqual(file.json()["estado"], "em_analise", file.text)
            for _ in range(60):
                [kept] = (await http.get(path, headers=who)).json()["anexos"]
                if kept["estado"] != "em_analise":
                    break
                await asyncio.sleep(0.5)
            self.assertEqual(kept["estado"], "pronto")
            self.assertEqual(kept["dados"][1]["lido"], "RET-1")
            seen = {one["campo"]: one["lido"] for one in kept["dados"]}
            await http.post(f"{page}/anexos/{kept['id']}/dados", headers=who | origin, json=seen)
            asking = {"chave": str(uuid4()), "mensagem": "Tem esta peça?", "anexos": [kept["id"]]}
            told = await http.post(f"{page}/conversas/{talk}/perguntas", headers=who | origin, json=asking)
            self.assertIn("Retentor da bomba", told.text)
            owner = await self.owner(http, register, page, port)
            self.assertEqual((await http.post(f"{page}/aprendizado/analises", headers=owner, json={})).status_code, 200)
            for _ in range(60):
                [run] = (await http.get(f"{page}/aprendizado", headers=owner)).json()["analises"]
                if run["estado"] not in ("waiting", "running"):
                    break
                await asyncio.sleep(0.5)
            self.assertTrue(run["simulada"], run)
            pairs = (await http.get(f"{page}/aprendizado/analises/{run['id']}", headers=owner)).json()["pares"]
            told = {
                (one["produto_x"]["descricao"], one["produto_y"]["descricao"]): one["regra_manual"] for one in pairs
            }
            self.assertEqual(told["Filtro de água", "Anel de vedação do filtro"], False)
            self.assertEqual(told["Bomba de drenagem", "Retentor da bomba"], True)
        process.send_signal(signal.CTRL_BREAK_EVENT if sys.platform == "win32" else signal.SIGINT)
        self.assertEqual(await asyncio.to_thread(process.wait, 60), 0)
        [name] = re.findall(r"apaga o banco (\w+)", self.printed())
        self.assertNotIn(name, database_names())


if __name__ == "__main__":
    unittest.main()
