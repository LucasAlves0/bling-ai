"""Carga simulada: python -m experiments.pos_monitoring.load_test

O experimento roda em outro processo, para que CPU e memória sejam só dele. Aqui ficam o Bling
fictício, com o limite real de 3 requisições por segundo, os vendedores e os seus navegadores,
tudo por HTTP em 127.0.0.1. Nunca use este programa com o Bling real.
"""

import argparse
import asyncio
import json
import os
import random
import secrets
import socket
import ssl
import subprocess
import sys
import time
from collections import Counter
from contextlib import suppress

import httpx
import uvicorn

from experiments.pos_monitoring.config import ROOT, SIMULATED_TRIGGER
from experiments.pos_monitoring.metrics import summarize
from experiments.pos_monitoring.simulator import FIRST_SELLER, OTHER_PRODUCT, FakeBling, Simulator

LEVELS = (1, 5, 10, 20, 50)
STEP_SECONDS = 3  # entre duas alterações da mesma venda
SETTLE_SECONDS = 60  # espera máxima até a fila esvaziar
LIMITS = httpx.Limits(max_connections=None, max_keepalive_connections=100)
TLS = ssl.create_default_context()  # um só: criar um por cliente travaria o gerador por segundos


def _free_ports(count: int) -> list[int]:
    sockets = [socket.create_server(("127.0.0.1", 0)) for _ in range(count)]
    ports = [s.getsockname()[1] for s in sockets]
    for s in sockets:
        s.close()
    return ports


class Seller:
    """Um vendedor com uma venda e o seu navegador. Um em cada cinco nunca inclui o produto X."""

    def __init__(self, number: int, simulator: Simulator, device_url: str) -> None:
        self.expects_notice = number % 5 != 4
        self.sale = simulator.sale(FIRST_SELLER + number)
        self.http = httpx.AsyncClient(base_url=device_url, timeout=30, limits=LIMITS, verify=TLS)
        self.received: list[float] = []
        self.ready = asyncio.Event()
        self.included_at = 0.0

    async def listen(self) -> None:
        async with self.http.stream("GET", "/api/avisos") as channel:
            event = None
            async for line in channel.aiter_lines():
                if line.startswith("event: "):
                    event = line.removeprefix("event: ")
                elif line.startswith("data: ") and event == "conectado":
                    self.ready.set()
                elif line.startswith("data: ") and event == "aviso":
                    self.received.append(time.perf_counter())
                    await self._confirm(json.loads(line.removeprefix("data: "))["id"])

    async def _confirm(self, notice_id: str) -> None:
        # "solicitado": aqui não há Chrome, então nada foi de fato exibido.
        body = {"id": notice_id, "resultado": "solicitado", "recebido_em_ms": time.time() * 1000, "diferenca_ms": 0}
        await self.http.post("/api/recibos", json=body)

    async def sell(self) -> None:
        await asyncio.sleep(random.random() * STEP_SECONDS)  # noqa: S311 (só espalha os inícios)
        await self.sale.set(OTHER_PRODUCT, 1)
        await asyncio.sleep(STEP_SECONDS)
        if self.expects_notice:
            self.included_at = time.perf_counter()
            await self.sale.set(SIMULATED_TRIGGER, 1)
        await asyncio.sleep(STEP_SECONDS)
        await self.sale.set(OTHER_PRODUCT, 2)


async def _wait_until_up(client: httpx.AsyncClient) -> None:
    for _ in range(300):
        with suppress(httpx.TransportError):
            if (await client.get("/api/estado")).status_code == 200:
                return
        await asyncio.sleep(0.1)
    raise RuntimeError("O experimento não iniciou.")


async def run_level(count: int) -> dict[str, object]:
    """Uma execução. As listas em `amostras` são juntadas às das outras repetições em `_merge`."""
    bling_port, webhook_port, panel_port, device_port = _free_ports(4)
    bling, secret = FakeBling(), secrets.token_hex(20)
    server = uvicorn.Server(uvicorn.Config(bling.app(), host="127.0.0.1", port=bling_port, log_level="error"))
    server.capture_signals = suppress  # vários servidores aqui; quem trata o Ctrl+C é o programa
    serving = asyncio.create_task(server.serve())
    environment = {key: value for key, value in os.environ.items() if not key.upper().startswith("POS_")} | {
        "POS_MODE": "simulated",
        "POS_SIMULATOR_URL": f"http://127.0.0.1:{bling_port}",
        "POS_BLING_CLIENT_SECRET": secret,
        "POS_SIMULATED_SELLERS": str(count),
        "POS_WEBHOOK_PORT": str(webhook_port),
        "POS_PANEL_PORT": str(panel_port),
        "POS_DEVICE_PORT": str(device_port),
    }
    while not server.started:  # noqa: ASYNC110 (o uvicorn não oferece um evento)
        await asyncio.sleep(0.02)
    process = subprocess.Popen(  # noqa: ASYNC220, S603 (comando fixo; iniciar é rápido)
        [sys.executable, "-m", "experiments.pos_monitoring"],
        cwd=ROOT.parents[1],
        env=environment,
        stdout=subprocess.DEVNULL,
    )
    webhook = httpx.AsyncClient(base_url=f"http://127.0.0.1:{webhook_port}", timeout=10, limits=LIMITS, verify=TLS)
    panel = httpx.AsyncClient(base_url=f"http://127.0.0.1:{panel_port}", timeout=10, verify=TLS)
    simulator = Simulator(bling, secret, webhook)
    answers: list[float] = []
    statuses: Counter[int] = Counter()
    send = simulator.send

    async def timed_send(message: dict, **options: object) -> int:
        started = time.perf_counter()
        status = await send(message, **options)
        answers.append((time.perf_counter() - started) * 1000)
        statuses[status] += 1
        return status

    simulator.send = timed_send
    sellers = [Seller(number, simulator, f"http://127.0.0.1:{device_port}") for number in range(count)]
    listening: list[asyncio.Task[None]] = []
    try:
        await _wait_until_up(panel)
        people = {p["rotulo"]: p["apelido"] for p in (await panel.get("/api/estado")).json()["vendedores"]}
        # Os rótulos seguem a ordem dos vendedores, que é a mesma daqui.
        for seller, alias in zip(sellers, people.values(), strict=True):
            body = {"vendedor": alias, "nome": "Carga"}
            code = (await panel.post("/api/pareamentos", json=body)).json()["codigo"]
            (await seller.http.post("/api/pareamento", json={"codigo": code})).raise_for_status()
            listening.append(asyncio.create_task(seller.listen()))
        await asyncio.gather(*(seller.ready.wait() for seller in sellers))
        before = (await panel.get("/api/estado")).json()["metricas"]["processo"]
        calls_before, limited_before, started = len(bling.calls), bling.limited, time.perf_counter()
        await asyncio.gather(*(seller.sell() for seller in sellers))
        sold = time.perf_counter()
        while time.perf_counter() - sold < SETTLE_SECONDS:
            state = (await panel.get("/api/estado", params={"eventos": 500})).json()
            if not any(event["resultado"] == "na_fila" for event in state["eventos"]):
                break
            await asyncio.sleep(0.5)
        emptied = time.perf_counter()
        await asyncio.sleep(0.5)  # um aviso indevido ainda teria tempo de chegar
        state = (await panel.get("/api/estado", params={"eventos": 500})).json()
    finally:
        for task in listening:
            task.cancel()
        await asyncio.gather(*listening, return_exceptions=True)
        process.terminate()
        await asyncio.to_thread(process.wait, 10)
        for client in (webhook, panel, *(seller.http for seller in sellers)):
            await client.aclose()
        server.should_exit = True
        await serving

    expected = [seller for seller in sellers if seller.expects_notice]
    metrics, duration = state["metricas"], emptied - started
    return {
        "vendedores": count,
        "eventos": sum(statuses.values()),
        "respostas_do_webhook": dict(statuses),
        "amostras": {
            "resposta_do_webhook_ms": answers,
            "inclusao_ate_o_navegador_ms": [(s.received[0] - s.included_at) * 1000 for s in expected if s.received],
        },
        "avisos_esperados": len(expected),
        "avisos_corretos": sum(len(seller.received) == 1 for seller in expected),
        "avisos_repetidos": sum(max(0, len(seller.received) - 1) for seller in expected),
        "avisos_a_quem_nao_devia": sum(len(s.received) for s in sellers if not s.expects_notice),
        "consultas_ao_bling": len(bling.calls) - calls_before,
        "recusas_por_limite": bling.limited - limited_before,
        "suprimidos": metrics["suprimidos"],
        "segundos_ate_esvaziar_a_fila": round(duration, 1),
        "cpu_segundos": round(metrics["processo"]["cpu_segundos"] - before["cpu_segundos"], 2),
        "cpu_percentual_de_um_nucleo": round(
            100 * (metrics["processo"]["cpu_segundos"] - before["cpu_segundos"]) / duration, 1
        ),
        "memoria_mb": metrics["processo"]["memoria_mb"],
    }


def _merge(runs: list[dict]) -> dict[str, object]:
    """Contagens somadas; recursos e duração, pelo pior caso; percentis, sobre todas as amostras."""
    worst = ("segundos_ate_esvaziar_a_fila", "cpu_segundos", "cpu_percentual_de_um_nucleo", "memoria_mb")
    merged: dict[str, object] = {"vendedores": runs[0]["vendedores"], "execucoes": len(runs)}
    for key, value in runs[0].items():
        if key in worst:
            merged[f"{key}_maximo"] = max(run[key] for run in runs)
        elif key == "amostras":
            merged |= {name: summarize([x for run in runs for x in run[key][name]]) for name in value}
        elif isinstance(value, dict):
            merged[key] = dict(sum((Counter(run[key]) for run in runs), Counter()))
        elif key != "vendedores":
            merged[key] = sum(run[key] for run in runs)
    return merged


async def _main(levels: list[int], repetitions: int) -> None:
    runs = []
    for _ in range(repetitions):
        # Níveis em paralelo porque quase todo o tempo é espera; cada um tem o seu processo e o seu Bling.
        runs.append(await asyncio.gather(*(run_level(level) for level in levels)))
    print(json.dumps([_merge(list(level)) for level in zip(*runs, strict=True)], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Carga simulada do experimento no PDV, sem o Bling real.")
    parser.add_argument("vendedores", nargs="*", type=int, default=list(LEVELS), help="de 1 a 50")
    parser.add_argument("--repeticoes", type=int, default=1, help="cada uma leva cerca de 40 segundos")
    arguments = parser.parse_args()
    asyncio.run(_main(arguments.vendedores, arguments.repeticoes))
