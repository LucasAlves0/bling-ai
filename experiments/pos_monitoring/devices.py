"""Pareamento temporário entre vendedor, unidade e dispositivo, e entrega de avisos por dispositivo."""

import asyncio
import hashlib
import secrets
from collections import deque
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

from experiments.pos_monitoring.metrics import Clock

CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # sem caracteres parecidos, como 0 e O
CODE_LENGTH = 8
CODE_TTL_SECONDS = 300
MAX_FAILURES = 10  # tentativas erradas por janela, somando todos os clientes
FAILURE_WINDOW_SECONDS = 300
HEARTBEAT_SECONDS = 15


class PairingRefused(Exception):
    """Código errado, vencido, já usado ou excesso de tentativas."""


def _digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


@dataclass(eq=False)
class Notice:
    """Um aviso. Ao navegador vão só o texto e a validade: nada do pedido, do cliente ou do produto."""

    title: str
    message: str
    expires_at: float
    created_at: float
    id: str = field(default_factory=lambda: secrets.token_urlsafe(9))
    status: str = "pendente"  # pendente | enviado | expirado | cancelado, ou o resultado do recibo
    sent_at: float | None = None
    rating: bool | None = None
    # Dados para completar as medições quando o recibo chegar.
    context: dict = field(default_factory=dict)


@dataclass(eq=False)
class Device:
    id: str
    label: str
    seller_id: int
    store_id: int | None
    token_digest: str
    expires_at: float
    paused: bool = False
    ended: str | None = None  # motivo do encerramento
    stream: int = 0  # número da conexão atual; uma nova substitui a anterior
    connected: bool = False
    permission: str = "desconhecida"
    notices: dict[str, Notice] = field(default_factory=dict)
    changed: asyncio.Event = field(default_factory=asyncio.Event)


@dataclass(frozen=True)
class _Code:
    digest: str
    label: str
    seller_id: int
    store_id: int | None
    expires_at: float


class DeviceRegistry:
    def __init__(self, clock: Clock, session_seconds: float) -> None:
        self._clock = clock
        self._ends_at = clock.monotonic() + session_seconds
        self._codes: dict[str, _Code] = {}
        self._devices: dict[str, Device] = {}
        self._failures: deque[float] = deque()

    # --- pareamento ----------------------------------------------------------------

    def create_code(self, seller_id: int, store_id: int | None, label: str) -> str:
        """Código de uso único. Só o resumo dele fica guardado."""
        now = self._clock.monotonic()
        self._codes = {
            key: code for key, code in self._codes.items() if code.expires_at > now and code.seller_id != seller_id
        }
        plain = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
        self._codes[_digest(plain)] = _Code(_digest(plain), label, seller_id, store_id, now + CODE_TTL_SECONDS)
        return plain

    def redeem(self, plain: str) -> tuple[Device, str]:
        now = self._clock.monotonic()
        while self._failures and self._failures[0] <= now - FAILURE_WINDOW_SECONDS:
            self._failures.popleft()
        if len(self._failures) >= MAX_FAILURES:
            raise PairingRefused()
        code = self._codes.pop(_digest(plain.strip().upper()), None)
        if code is None or code.expires_at <= now:
            self._failures.append(now)
            raise PairingRefused()
        previous = self.for_seller(code.seller_id)
        if previous is not None:
            self.end(previous, "substituido")  # um vendedor tem um único destino
        token = secrets.token_urlsafe(32)
        device = Device(
            id=secrets.token_hex(4),
            label=code.label,
            seller_id=code.seller_id,
            store_id=code.store_id,
            token_digest=_digest(token),
            expires_at=self._ends_at,  # nenhum pareamento dura mais que o experimento
        )
        self._devices[device.id] = device
        return device, token

    def authenticate(self, token: str | None) -> Device | None:
        digest = _digest(token or "")
        for device in list(self._devices.values()):
            if secrets.compare_digest(device.token_digest, digest):
                return device if self._alive(device) else None
        return None

    def _alive(self, device: Device) -> bool:
        if device.ended is None and device.expires_at <= self._clock.monotonic():
            self.end(device, "expirado")
        return device.ended is None

    def for_seller(self, seller_id: int) -> Device | None:
        return next((d for d in list(self._devices.values()) if d.seller_id == seller_id and self._alive(d)), None)

    def active(self) -> list[Device]:
        return [device for device in list(self._devices.values()) if self._alive(device)]

    def end(self, device: Device, reason: str) -> None:
        device.ended = reason
        for notice in device.notices.values():
            self.cancel(device, notice)
        self._devices.pop(device.id, None)
        device.changed.set()

    def revoke(self, device_id: str) -> bool:
        device = self._devices.get(device_id)
        if device is not None:
            self.end(device, "revogado")
        return device is not None

    def clear(self) -> None:
        self._codes.clear()
        for device in list(self._devices.values()):
            self.end(device, "encerrado")

    # --- entrega -------------------------------------------------------------------

    def pause(self, device: Device, paused: bool) -> None:
        device.paused = paused
        if paused:
            for notice in device.notices.values():
                self.cancel(device, notice)

    def push(self, device: Device, notice: Notice) -> None:
        device.notices = {key: n for key, n in device.notices.items() if n.created_at > notice.created_at - 3600}
        device.notices[notice.id] = notice
        device.changed.set()

    @staticmethod
    def cancel(device: Device, notice: Notice) -> bool:
        """Só o que ainda não saiu pode ser cancelado."""
        if notice.status != "pendente":
            return False
        notice.status = "cancelado"
        device.changed.set()
        return True

    async def stream(self, device: Device) -> AsyncIterator[tuple[str, Notice | str | None]]:
        """Avisos deste dispositivo até ele ser encerrado ou aberto em outra aba.

        Um aviso sem recibo é reenviado depois de uma reconexão, enquanto valer; a página
        descarta o repetido pelo `id`.
        """
        device.stream += 1
        current, delivered = device.stream, set()
        device.changed.set()  # acorda a conexão anterior, que se encerra
        device.connected = True
        try:
            yield "conectado", None
            while True:
                device.changed.clear()
                if not self._alive(device):
                    yield "encerrada", device.ended
                    return
                if current != device.stream:
                    yield "substituida", None
                    return
                now, wait = self._clock.monotonic(), HEARTBEAT_SECONDS
                for notice in list(device.notices.values()):
                    if notice.status not in ("pendente", "enviado") or notice.id in delivered:
                        continue
                    if notice.expires_at <= now:
                        if notice.status == "pendente":
                            notice.status = "expirado"
                        continue
                    delivered.add(notice.id)
                    yield "aviso", notice
                try:
                    async with asyncio.timeout(min(wait, max(0.05, device.expires_at - now))):
                        await device.changed.wait()
                except TimeoutError:
                    yield "pulso", None
        finally:
            if current == device.stream:
                device.connected = False
