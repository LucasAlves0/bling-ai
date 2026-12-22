"""Base dos testes: Bling fictício em memória, relógio controlado e nenhuma espera longa."""

import asyncio
import unittest
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import httpx
from pydantic import SecretStr

from experiments.pos_monitoring import bling_api, monitor
from experiments.pos_monitoring.apps import build_runtime, create_device_app, create_panel, create_receiver
from experiments.pos_monitoring.config import SIMULATED_SUGGESTION, SIMULATED_TRIGGER, PosSettings
from experiments.pos_monitoring.devices import Device, Notice
from experiments.pos_monitoring.metrics import Clock
from experiments.pos_monitoring.simulator import (
    COMPANY,
    FIRST_SELLER,
    OTHER_PRODUCT,
    STORE_A,
    STORE_B,
    FakeBling,
    Simulator,
)
from tests.isolation import block_external_access

block_external_access()

SECRET = "segredo-ficticio-do-aplicativo"
A, B = FIRST_SELLER, FIRST_SELLER + 1
X, Y, Z = SIMULATED_TRIGGER, SIMULATED_SUGGESTION, OTHER_PRODUCT
__all__ = ["A", "B", "COMPANY", "SECRET", "STORE_A", "STORE_B", "X", "Y", "Z", "PosTestCase", "settings"]


class FakeClock(Clock):
    """Anda sozinho, mas pode ser adiantado."""

    def __init__(self) -> None:
        self.extra = 0.0

    def now(self) -> datetime:
        return datetime.now(UTC) + timedelta(seconds=self.extra)

    def monotonic(self) -> float:
        return super().monotonic() + self.extra


class _SteadySimulator(Simulator):
    """Entre duas ações, espera o processamento em vez de um tempo fixo: o resultado não depende da máquina."""

    async def pause(self, factor: float = 1.0) -> None:
        await self.settle()


def settings(**changes: object) -> PosSettings:
    values = {"mode": "simulated", "company_id": COMPANY, "bling_client_secret": SecretStr(SECRET), **changes}
    return PosSettings(_env_file=None, **values)


class PosTestCase(unittest.IsolatedAsyncioTestCase):
    changes: dict[str, object] = {}

    async def asyncSetUp(self) -> None:
        for target, name, value in (
            (bling_api, "_RETRY_DELAYS", (0.001, 0.001)),
            (monitor, "STALE_DELAYS", (0.001, 0.001)),
        ):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.clock = FakeClock()
        self.bling = FakeBling(latency=0)
        self.bling.enforce_limit = False
        self.runtime = build_runtime(settings(**self.changes), self.bling.transport(), self.clock)
        self.runtime.reader._limiter = bling_api.RateLimiter(10_000)
        self.monitor, self.metrics = self.runtime.monitor, self.runtime.metrics
        self.addAsyncCleanup(self.runtime.reader.aclose)
        self.addAsyncCleanup(self.monitor.clear)
        self.receiver = self.client(create_receiver(self.runtime))
        self.panel = self.client(create_panel(self.runtime))
        self.device_app = create_device_app(self.runtime)
        self.sim = _SteadySimulator(self.bling, SECRET, self.receiver, step=0.01)
        self.sim.settle = self.monitor.idle
        await self.monitor.prepare()

    def client(self, app: object) -> httpx.AsyncClient:
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8100")
        self.addAsyncCleanup(client.aclose)
        return client

    async def reading(self) -> None:
        """Espera a primeira consulta de pedido estar em andamento."""
        while not any("/pedidos/" in call for call in self.bling.calls):  # noqa: ASYNC110 (condição do simulador)
            await asyncio.sleep(0.001)

    @asynccontextmanager
    async def blocked(self, method: str = "order"):
        """Segura `turn` (a vez de consultar) ou `order` (a consulta) enquanto durar o `with`.

        Entrega o evento que avisa quando alguém chegou lá. Sem tempos: o resultado não depende
        da velocidade da máquina.
        """
        entered, release, original = asyncio.Event(), asyncio.Event(), getattr(bling_api.BlingReader, method)

        async def wait(reader, *args, **options):
            entered.set()
            await release.wait()
            return await original(reader, *args, **options)

        with patch.object(bling_api.BlingReader, method, wait):
            try:
                yield entered
            finally:
                release.set()
            await self.monitor.idle()

    def pair(self, seller: int = A, store: int | None = None, label: str = "Caixa") -> Device:
        return self.runtime.devices.redeem(self.runtime.devices.create_code(seller, store, label))[0]

    def last(self) -> monitor.Received:
        return self.monitor.timeline[-1]

    def results(self) -> list[tuple[str, str | None]]:
        return [(record.result, record.reason) for record in self.monitor.timeline]

    @staticmethod
    def notices(device: Device) -> list[Notice]:
        return list(device.notices.values())

    async def delivered(self, device: Device) -> list[Notice]:
        """Abre o canal por um instante, como uma página que recebe o que há e se desconecta."""
        found, stream = [], self.runtime.devices.stream(device)
        with suppress(TimeoutError):
            async with asyncio.timeout(0.03):
                async for kind, value in stream:
                    if kind == "aviso":
                        self.monitor.sent(value)
                        found.append(value)
        await stream.aclose()
        return found
