"""Navegadores e serviço de avisos de mentira. Nada sai deste computador."""

import json
import os

import http_ece
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from py_vapid.utils import b64urlencode

from app.offers.push import Answer, Outcome, Target
from ops.push import new_key

PUSH = {"events": True, "offers": True, "push": True, "push_key": new_key(), "push_contact": "https://demo.example"}


class FakeChrome:
    """Uma inscrição com chaves de verdade, para provar que só este navegador abre o aviso."""

    def __init__(self, name: str = "navegador-1") -> None:
        self._key, self._auth = ec.generate_private_key(ec.SECP256R1()), os.urandom(16)
        self.endpoint = f"https://fcm.googleapis.com/fcm/send/{name}"

    @property
    def subscription(self) -> dict[str, str]:
        point = self._key.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
        return {"endereco": self.endpoint, "chave": b64urlencode(point), "segredo": b64urlencode(self._auth)}

    @property
    def target(self) -> Target:
        return Target(*self.subscription.values())

    def open(self, body: bytes) -> dict:
        return json.loads(http_ece.decrypt(body, private_key=self._key, auth_secret=self._auth))


class FakeTransport:
    """O serviço de avisos. Guarda o que receberia, e responde o que o teste pedir."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, str, int]] = []  # para onde, qual aviso e por quantos segundos vale
        self.answers: list[Answer] = []

    async def send(self, target, content, *, push, seconds) -> Answer:
        assert json.loads(content) == {"aviso": str(push)}  # noqa: S101 (nada além disto pode passar)
        self.sent.append((target.endpoint, str(push), seconds))
        return self.answers.pop(0) if self.answers else Answer(Outcome.ACCEPTED)
