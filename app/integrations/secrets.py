"""Cifra o que dá acesso ao Bling, com uma chave que fica fora do banco e não é a do segundo fator.

A cifra é o Fernet, da biblioteca cryptography, que também detecta alterações. Junto do valor vai a que ele
pertence: empresa, conector, conta e tipo. Trocar as linhas ou as colunas de lugar no banco não dá a uma empresa
o acesso de outra, nem faz um código de renovação passar por um de acesso.
"""

import json
import logging
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

from cryptography.fernet import Fernet, InvalidToken

from app.integrations.codes import Connector, SecretsUnavailable

logger = logging.getLogger("uvicorn.error")


class Kind(StrEnum):
    ACCESS = "access"
    REFRESH = "refresh"
    CLIENT = "client"
    URL = "url"
    ANSWER = "answer"
    WEBHOOK = "webhook"  # confere quem enviou um aviso; não dá acesso a nada
    PUSH = "push"  # o endereço de um navegador, para avisar sobre sugestões


@dataclass(frozen=True)
class Owner:
    """A quem o segredo pertence. `subject` é a conta do Bling, se provada, ou a tentativa de conexão."""

    company_id: uuid.UUID
    connector: Connector
    subject: str = ""

    def label(self, kind: Kind) -> list[str]:
        return [str(self.company_id), self.connector.value, self.subject, kind.value]


class ConnectionKeys:
    """A versão maior cifra; as outras só abrem o que já existe."""

    def __init__(self, keys: Mapping[int, Fernet]) -> None:
        self._keys = keys

    @property
    def newest(self) -> int:
        """0 se não houver nenhuma."""
        return max(self._keys, default=0)

    def require(self) -> int:
        if not self._keys:
            logger.error("Conexão com o Bling sem chave: defina BLING_TOKEN_KEYS")
            raise SecretsUnavailable()
        return self.newest

    def seal(self, owner: Owner, kind: Kind, value: str) -> bytes:
        """Sempre com `newest`, que quem chama guarda ao lado."""
        return self._keys[self.require()].encrypt(json.dumps([*owner.label(kind), value]).encode())

    def open(self, owner: Owner, kind: Kind, version: int, sealed: bytes) -> str:
        cipher = self._keys.get(version)
        if cipher is None:
            logger.error("Conexão com o Bling sem a chave da versão %s em BLING_TOKEN_KEYS", version)
            raise SecretsUnavailable()
        try:
            *label, value = json.loads(cipher.decrypt(bytes(sealed)))
        except InvalidToken:
            label, value = [], ""
        if label != owner.label(kind):
            logger.error("A chave da versão %s não abre este segredo: chave trocada ou linha alterada", version)
            raise SecretsUnavailable()
        return value
