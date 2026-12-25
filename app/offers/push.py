"""Avisar no navegador que há uma sugestão, com o Teseu em outra aba ou minimizado (Web Push). Desligado por padrão.

O aviso passa pelo serviço do fabricante do navegador, cifrado para aquele navegador, e leva só qual aviso é. Nem a
venda, nem o produto, nem a pessoa vão junto. Ao receber, o navegador pergunta ao Teseu se ainda deve mostrar.

O serviço aceitar não quer dizer que o aviso chegou, e chegar não quer dizer que alguém viu. Cada estado é guardado.
"""

import hashlib
import json
import logging
import re
import time
import uuid
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol
from urllib.parse import urlsplit

import http_ece
import httpx2
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from py_vapid import Vapid02
from py_vapid.utils import b64urldecode, b64urlencode
from sqlalchemy import text

from app.access.sessions import limits
from app.config import AccessSettings, PosSettings
from app.database.engine import Database
from app.integrations.codes import Connector, SecretsUnavailable
from app.integrations.secrets import ConnectionKeys, Kind, Owner

logger = logging.getLogger("app.jobs")

# Para onde o Teseu aceita enviar: só o serviço do Chrome. O endereço vem do navegador de alguém, e um servidor que
# envia para onde mandarem alcançaria a rede da empresa.
_HOSTS = frozenset({"fcm.googleapis.com"})
_TIMEOUT_SECONDS = 10
_TOKEN_SECONDS = 3600
_BATCH = 20


def _bytes(value: str) -> bytes:
    return b64urldecode(value.encode())


class InvalidTarget(ValueError):
    """O que o navegador enviou não é uma inscrição que possa ser usada."""


@dataclass(frozen=True, repr=False)  # quem tem estes três valores consegue avisar aquele navegador
class Target:
    endpoint: str
    key: str  # a chave pública do navegador (p256dh)
    auth: str

    @classmethod
    def read(cls, endpoint: str, key: str, auth: str) -> "Target":
        address = urlsplit(endpoint)
        # `netloc` inteiro: com ele, usuário, senha e porta também precisam estar ausentes.
        if address.scheme != "https" or address.netloc not in _HOSTS or address.query or address.fragment:
            raise InvalidTarget()
        if len(endpoint) > 1000 or not re.fullmatch(r"[A-Za-z0-9_:/-]+", address.path):
            raise InvalidTarget()
        try:
            ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), _bytes(key))
            if len(_bytes(auth)) != 16:
                raise InvalidTarget()
        except ValueError:
            raise InvalidTarget() from None
        return cls(endpoint, key, auth)


def address_hash(target: Target) -> bytes:
    """Para reconhecer o mesmo navegador sem guardar o endereço à vista."""
    return hashlib.sha256(target.endpoint.encode()).digest()


def _owner(company: uuid.UUID, subscription: uuid.UUID) -> Owner:
    # O conector faz parte de todo rótulo; aqui ele é fixo, e `Kind.PUSH` já separa dos segredos do Bling.
    return Owner(company, Connector.BLING_MCP, str(subscription))


def seal_target(keys: ConnectionKeys, company: uuid.UUID, subscription: uuid.UUID, target: Target) -> bytes:
    content = json.dumps([target.endpoint, target.key, target.auth])
    return keys.seal(_owner(company, subscription), Kind.PUSH, content)


def open_target(
    keys: ConnectionKeys, company: uuid.UUID, subscription: uuid.UUID, version: int, sealed: bytes
) -> Target:
    return Target(*json.loads(keys.open(_owner(company, subscription), Kind.PUSH, version, sealed)))


def payload(push: uuid.UUID) -> bytes:
    return json.dumps({"aviso": str(push)}).encode()


# --- o envio --------------------------------------------------------------------------


class Outcome(StrEnum):
    ACCEPTED = "accepted"  # o serviço aceitou entregar; ainda não chegou a ninguém
    RETRY = "retry"
    GONE = "gone"  # o navegador cancelou, ou a inscrição venceu
    REFUSED = "refused"
    UNREADABLE = "unreadable"  # falta a chave que abre o endereço


@dataclass(frozen=True)
class Answer:
    outcome: Outcome
    failure: str | None = None  # um código nosso, nunca o texto do serviço


class PushTransport(Protocol):
    async def send(self, target: Target, content: bytes, *, push: uuid.UUID, seconds: int) -> Answer: ...


class WebPush:
    """O envio de verdade, pelas bibliotecas do padrão: `http-ece` cifra (RFC 8291) e `py-vapid` assina (RFC 8292)."""

    def __init__(self, settings: PosSettings, transport: httpx2.AsyncBaseTransport | None = None) -> None:
        self._vapid = Vapid02.from_raw(settings.push_key.get_secret_value().encode())
        self._contact, self._transport = settings.push_contact, transport

    async def send(self, target: Target, content: bytes, *, push: uuid.UUID, seconds: int) -> Answer:
        address = urlsplit(target.endpoint)
        if address.netloc not in _HOSTS:  # a lista pode ter mudado depois da inscrição
            return Answer(Outcome.GONE, "endereco_recusado")
        claims = {
            "aud": f"https://{address.netloc}",
            "sub": self._contact,
            "exp": int(time.time()) + _TOKEN_SECONDS,
        }
        body = http_ece.encrypt(
            content,
            private_key=ec.generate_private_key(ec.SECP256R1()),
            dh=_bytes(target.key),
            auth_secret=_bytes(target.auth),
        )
        headers = {
            **self._vapid.sign(claims),
            "content-encoding": "aes128gcm",
            "content-type": "application/octet-stream",
            "ttl": str(seconds),  # vencida a sugestão, o serviço descarta o aviso
            "topic": push.hex,  # uma repetição substitui a anterior, em vez de somar
            "urgency": "high",
        }
        try:
            async with httpx2.AsyncClient(
                transport=self._transport, timeout=_TIMEOUT_SECONDS, follow_redirects=False, trust_env=False
            ) as client:
                answer = await client.post(target.endpoint, content=body, headers=headers)
        except httpx2.HTTPError:
            return Answer(Outcome.RETRY, "sem_resposta")
        if answer.is_success:
            return Answer(Outcome.ACCEPTED)
        if answer.status_code in (404, 410):
            return Answer(Outcome.GONE, "inscricao_encerrada")
        if answer.status_code == 429 or answer.status_code >= 500:
            return Answer(Outcome.RETRY, "servico_ocupado")
        return Answer(Outcome.REFUSED, "recusado")


def public_key(settings: PosSettings) -> str | None:
    """O que o navegador precisa para se inscrever. Nulo com os avisos do navegador desligados."""
    if not settings.push:
        return None
    vapid = Vapid02.from_raw(settings.push_key.get_secret_value().encode())
    return b64urlencode(vapid.public_key.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint))


def push_transport(settings: PosSettings) -> PushTransport | None:
    return WebPush(settings) if settings.push else None


class OfferPusher:
    """Envia os avisos que esperam. Cada um é conferido de novo pelo banco no instante em que é pego."""

    def __init__(
        self,
        database: Database,
        access: AccessSettings,
        keys: ConnectionKeys,
        transport: PushTransport | None,
        *,
        live: bool = False,
    ) -> None:
        self._database, self._access, self._keys = database, access, keys
        self._transport, self._live = transport, live

    async def deliver(self, _: Database | None = None, *, most: int = _BATCH) -> int:
        """Quantos foram enviados. Sem transporte, nada é pego: eles vencem parados."""
        if self._transport is None:
            return 0
        for done in range(most):
            if not await self._next(self._transport):
                return done
        return most

    async def _next(self, transport: PushTransport) -> bool:
        async with self._database.transaction() as session:
            claimed = await session.execute(
                text("SELECT * FROM claim_offer_push(:live, :idle, :seller_idle)"),
                {"live": self._live, **limits(self._access)},
            )
            found = claimed.one()
        if found.push is None:
            return False
        try:
            target = open_target(self._keys, found.company, found.subscription, found.key_version, found.sealed)
        except SecretsUnavailable:
            answer = Answer(Outcome.UNREADABLE, "sem_chave")
        else:
            answer = await transport.send(target, payload(found.push), push=found.push, seconds=found.seconds)
        async with self._database.transaction() as session:
            await session.execute(
                text("SELECT finish_offer_push(:push, :attempt, :result, :failure)"),
                {
                    "push": found.push,
                    "attempt": found.attempt,
                    "result": answer.outcome.value,
                    "failure": answer.failure,
                },
            )
        if answer.outcome not in (Outcome.ACCEPTED, Outcome.RETRY):
            logger.info("Aviso do navegador não enviado: %s", answer.failure)
        return True
