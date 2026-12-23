"""O programa como ele roda de verdade: outro processo, três portas e HTTP real em 127.0.0.1."""

import asyncio
import json
import os
import socket
import subprocess
import sys
import time
import unittest
from contextlib import suppress
from unittest.mock import patch

import httpx

from experiments.pos_monitoring import __main__ as program
from experiments.pos_monitoring.config import ROOT
from experiments.pos_monitoring.simulator import PERSONAL_DATA
from experiments.pos_monitoring.tests.support import SECRET, PosTestCase, settings

REPOSITORY = ROOT.parents[1]


def free_ports(count: int) -> list[int]:
    sockets = [socket.create_server(("127.0.0.1", 0)) for _ in range(count)]
    ports = [s.getsockname()[1] for s in sockets]
    for s in sockets:
        s.close()
    return ports


def start(ports: list[int], **environment: str) -> subprocess.Popen:
    # Só POS_ e o necessário para o Python: nada do ambiente de quem roda o teste influencia.
    clean = {key: value for key, value in os.environ.items() if not key.upper().startswith("POS_")}
    names = ("POS_WEBHOOK_PORT", "POS_PANEL_PORT", "POS_DEVICE_PORT")
    clean |= dict(zip(names, map(str, ports), strict=True)) | {"PYTHONIOENCODING": "utf-8"} | environment
    return subprocess.Popen(  # noqa: S603 (comando fixo)
        [sys.executable, "-m", "experiments.pos_monitoring"],
        cwd=REPOSITORY,
        env=clean,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
    )


class ProcessTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.ports = free_ports(3)
        self.process = start(self.ports, POS_MODE="simulated", POS_BLING_CLIENT_SECRET=SECRET)
        self.addCleanup(self._stop)
        self.receiver, self.panel, self.device = (
            httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=5) for port in self.ports
        )
        for client in (self.receiver, self.panel, self.device):
            self.addAsyncCleanup(client.aclose)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            with suppress(httpx.TransportError):
                if (await self.device.get("/")).status_code == 200:
                    return
            await asyncio.sleep(0.05)
        self.fail("O processo não iniciou.")

    def _stop(self) -> str:
        if self.process.poll() is None:
            self.process.terminate()
        return self.process.communicate(timeout=10)[0]

    async def test_from_the_signed_webhook_to_the_browser_channel_and_back(self):
        state = (await self.panel.get("/api/estado")).json()
        body = {"vendedor": state["vendedores"][0]["apelido"], "nome": "Caixa 1"}
        code = (await self.panel.post("/api/pareamentos", json=body)).json()["codigo"]
        self.assertEqual((await self.device.post("/api/pareamento", json={"codigo": code})).status_code, 200)

        async with asyncio.timeout(15), self.device.stream("GET", "/api/avisos") as channel:
            self.assertTrue(channel.headers["content-type"].startswith("text/event-stream"))
            lines, event = channel.aiter_lines(), None
            async for line in lines:
                if line.startswith("event: "):
                    event = line.removeprefix("event: ")
                if line.startswith("data: ") and event == "conectado":
                    self.assertEqual((await self.panel.post("/api/simulador/duplicados")).status_code, 202)
                if line.startswith("data: ") and event == "aviso":
                    notice = json.loads(line.removeprefix("data: "))
                    break
        self.assertEqual(set(notice), {"id", "titulo", "mensagem", "vale_por_ms"})
        receipt = {"id": notice["id"], "resultado": "exibido", "recebido_em_ms": time.time() * 1000}
        await self.device.post("/api/recibos", json=receipt | {"diferenca_ms": 0, "exibicao_ms": 3})

        state = (await self.panel.get("/api/estado")).json()
        self.assertEqual(state["eventos"][0]["resultado"], "aviso_exibido")
        self.assertEqual(state["metricas"]["contadores"]["duplicados"], 4)
        output = self._stop()
        for value in (SECRET, PERSONAL_DATA, code, notice["id"]):
            self.assertNotIn(value, output)

    async def test_ports_do_not_share_routes(self):
        for client, path in (
            (self.receiver, "/api/estado"),
            (self.panel, "/webhooks/bling"),
            (self.device, "/api/estado"),
            (self.receiver, "/api/simulador/avisos"),
            (self.device, "/api/simulador/avisos"),
        ):
            self.assertEqual((await client.get(path)).status_code, 404)
        self.assertEqual((await self.panel.post("/api/simulador/inexistente")).status_code, 404)
        self.assertEqual(len((await self.panel.get("/api/simulador")).json()), 20)
        self.assertEqual((await self.panel.get("/api/simulador/avisos")).json(), {})

    async def test_occupied_port_stops_everything(self):
        second = start(self.ports, POS_MODE="simulated")
        self.addCleanup(second.kill)
        await asyncio.to_thread(second.communicate, timeout=20)
        self.assertNotEqual(second.returncode, None)
        self.assertEqual((await self.receiver.get("/health")).status_code, 200)


class StartupTests(PosTestCase):
    def run_main(self, **environment: str) -> tuple[int, str]:
        """Sem ler o `.env` de quem roda o teste."""
        output: list[str] = []
        with (
            patch.dict("os.environ", {**environment}),
            patch.object(program, "ENV_FILE", None),
            patch("builtins.print", lambda *parts: output.append(" ".join(map(str, parts)))),
            self.assertRaises(SystemExit) as caught,
        ):
            program.main()
        return caught.exception.code, "\n".join(output)

    async def test_off_by_default(self):
        code, output = self.run_main(POS_MODE="off")
        self.assertEqual(code, 1)
        self.assertIn("desligado", output)

    async def test_invalid_configuration_never_shows_values(self):
        code, output = self.run_main(POS_MODE="real", POS_BLING_CLIENT_SECRET=SECRET)
        self.assertEqual(code, 2)
        self.assertIn("POS_BLING_CLIENT_ID", output)
        self.assertNotIn(SECRET, output)

    async def test_simulated_secret_is_random_and_sellers_are_fictitious(self):
        first, _ = program.simulated_runtime(settings(bling_client_secret="", simulated_sellers=3))
        second, _ = program.simulated_runtime(settings(bling_client_secret=""))
        values = {r.settings.bling_client_secret.get_secret_value() for r in (first, second)}
        self.assertEqual((len(values), len(first.monitor.sellers)), (2, 3))
        await asyncio.gather(first.reader.aclose(), second.reader.aclose())


if __name__ == "__main__":
    unittest.main()
