"""Inicia o experimento: python -m experiments.pos_monitoring"""

import asyncio
import contextlib
import logging
import secrets
import signal
import sys

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException
from pydantic import SecretStr, ValidationError

from app.log_safety import install_access_log_redaction, install_sdk_log_redaction
from experiments.pos_monitoring.apps import Runtime, build_runtime, create_device_app, create_panel, create_receiver
from experiments.pos_monitoring.config import ENV_FILE, PosSettings
from experiments.pos_monitoring.simulator import COMPANY, FIRST_SELLER, SCENARIOS, STORE_A, FakeBling, Simulator

HOST = "127.0.0.1"


def load_settings() -> PosSettings:
    try:
        return PosSettings(_env_file=ENV_FILE)
    except ValidationError as exc:
        # Só o nome do campo e a regra; o erro completo repetiria os valores lidos.
        for error in exc.errors(include_input=False, include_url=False, include_context=False):
            print(f"Configuração inválida: {'.'.join(map(str, error['loc'])) or 'conjunto'}: {error['msg']}")
        raise SystemExit(2) from None


def simulated_runtime(settings: PosSettings) -> tuple[Runtime, FakeBling | None]:
    """Segredo sorteado a cada execução: nada do modo simulado serve para o Bling real."""
    if not settings.bling_client_secret.get_secret_value():
        settings.bling_client_secret = SecretStr(secrets.token_hex(20))
    settings.company_id = settings.company_id or COMPANY
    bling = None if settings.simulator_url else FakeBling()
    runtime = build_runtime(settings, bling.transport() if bling else None)
    for number in range(settings.simulated_sellers):
        name = f"Vendedor {'AB'[number]}" if settings.simulated_sellers == 2 else f"Vendedor {number + 1}"
        runtime.monitor.sellers[FIRST_SELLER + number] = name
    runtime.monitor.stores[STORE_A] = "Loja fictícia"
    return runtime, bling


def add_scenarios(panel: FastAPI, simulator: Simulator) -> None:
    running: set[asyncio.Task[None]] = set()

    @panel.get("/api/simulador")
    async def scenarios() -> list[dict[str, str]]:
        return [{"nome": n, "titulo": s.title, "esperado": s.expected} for n, s in SCENARIOS.items()]

    @panel.post("/api/simulador/{name}", status_code=202)
    async def play(name: str) -> dict[str, str]:
        if name not in SCENARIOS:
            raise HTTPException(status_code=404, detail="Cenário desconhecido.")
        if running:
            raise HTTPException(status_code=409, detail="Aguarde o cenário atual terminar.")
        task = asyncio.create_task(simulator.run(name))
        running.add(task)
        task.add_done_callback(running.discard)
        return {"status": "iniciado"}


def add_origins(panel: FastAPI, runtime: Runtime) -> None:
    @panel.get("/api/simulador/avisos")
    async def origins() -> dict[str, tuple[int, float | None]]:
        """Pedido de origem e instante do envio de cada aviso, para a carga conferir. Só pedidos fictícios."""
        return {
            notice.id: (notice.context["order_id"], notice.sent_at)
            for device in runtime.devices.active()
            for notice in device.notices.values()
        }


class _Server(uvicorn.Server):
    """Os três servidores param juntos, então quem trata o Ctrl+C é o processo, não cada um."""

    @contextlib.contextmanager
    def capture_signals(self):
        yield


async def serve(settings: PosSettings) -> None:
    simulator = None
    if settings.mode == "simulated":
        runtime, bling = simulated_runtime(settings)
        await runtime.monitor.prepare()
    else:
        runtime, bling = build_runtime(settings), None
    panel = create_panel(runtime)
    if settings.mode == "simulated":
        add_origins(panel, runtime)
    receiver_client = httpx.AsyncClient(base_url=f"http://{HOST}:{settings.webhook_port}")
    if bling is not None:
        simulator = Simulator(bling, settings.bling_client_secret.get_secret_value(), receiver_client)
        add_scenarios(panel, simulator)

    servers = [
        _Server(
            uvicorn.Config(
                app,
                host=HOST,
                port=port,
                log_level="warning",
                server_header=False,
                timeout_graceful_shutdown=2,
                **extra,
            )
        )
        for app, port, extra in (
            # O limite de conexões protege a única porta que pode ficar pública.
            (create_receiver(runtime), settings.webhook_port, {"limit_concurrency": 100}),
            (panel, settings.panel_port, {}),
            (create_device_app(runtime), settings.device_port, {}),
        )
    ]

    def stop(*_: object) -> None:
        for server in servers:
            server.should_exit = True

    for name in (signal.SIGINT, signal.SIGTERM):
        signal.signal(name, stop)
    print(f"Experimento do PDV em modo {settings.mode}. Ctrl+C encerra e apaga tudo da memória.")
    print(f"  Painel:      http://{HOST}:{settings.panel_port}/")
    print(f"  Dispositivo: http://{HOST}:{settings.device_port}/")
    print(f"  Webhook:     http://{HOST}:{settings.webhook_port}/webhooks/bling (única porta que pode ir ao túnel)")
    tasks = [asyncio.create_task(server.serve()) for server in servers]
    try:
        # Se uma porta estiver ocupada, os outros servidores também param.
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        stop()
        await runtime.monitor.clear()
        await asyncio.gather(*tasks, return_exceptions=True)
        await receiver_client.aclose()
        await runtime.reader.aclose()


def main() -> None:
    settings = load_settings()
    if settings.mode == "off":
        print("O experimento está desligado. Defina POS_MODE como simulated ou real para iniciar.")
        raise SystemExit(1)
    install_sdk_log_redaction()
    install_access_log_redaction()
    logging.basicConfig(level=logging.WARNING)
    asyncio.run(serve(settings))


if __name__ == "__main__":
    sys.exit(main())
