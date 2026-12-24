"""Cifra os segredos do segundo fator com uma chave que fica fora do banco.

Quem copiar só o banco não consegue gerar códigos. A cifra é o Fernet, da biblioteca cryptography, que também
detecta alterações. A pessoa vai junto do segredo: trocar as linhas de lugar no banco não dá a ninguém o fator
de outra pessoa. Como guardar e testar a chave está em docs/AUTHENTICATION.md.
"""

import logging
import uuid
from collections.abc import Mapping

from cryptography.fernet import Fernet, InvalidToken

logger = logging.getLogger("app.access")


class FactorUnavailable(Exception):
    """Falta a chave, ou ela não abre este segredo. Quem resolve é quem opera o servidor."""

    def __init__(self) -> None:
        super().__init__(
            "A verificação em duas etapas está indisponível neste servidor. Avise quem administra a instalação."
        )


def parse_keys(text: str) -> dict[int, Fernet]:
    """`versão:chave`, separadas por vírgula. ValueError, sem o valor, se algo estiver errado."""
    keys: dict[int, Fernet] = {}
    for item in filter(None, (part.strip() for part in text.split(","))):
        version, _, key = item.partition(":")
        try:
            number, cipher = int(version), Fernet(key.strip())
        except ValueError:
            raise ValueError("use versão:chave, com chaves geradas por python -m ops.factors new-key") from None
        if not 1 <= number <= 32_767 or number in keys:
            raise ValueError("cada versão é um número diferente, a partir de 1")
        keys[number] = cipher
    return keys


class FactorKeys:
    """A versão maior cifra; as outras só abrem o que já existe, enquanto houver quem as use."""

    def __init__(self, keys: Mapping[int, Fernet]) -> None:
        self._keys = keys

    @property
    def newest(self) -> int:
        """0 se não houver nenhuma."""
        return max(self._keys, default=0)

    def seal(self, person: uuid.UUID, secret: str) -> tuple[int, bytes]:
        if not self._keys:
            logger.error("Segundo fator sem chave: defina ACCESS_FACTOR_KEYS")
            raise FactorUnavailable()
        version = self.newest
        return version, self._keys[version].encrypt(f"{person}:{secret}".encode())

    def open(self, person: uuid.UUID, version: int, sealed: bytes) -> str:
        cipher = self._keys.get(version)
        if cipher is None:
            logger.error("Segundo fator sem a chave da versão %s em ACCESS_FACTOR_KEYS", version)
            raise FactorUnavailable()
        try:
            owner, _, secret = cipher.decrypt(sealed).decode().partition(":")
        except InvalidToken:
            owner = secret = ""
        if owner != str(person):
            logger.error("A chave da versão %s não abre este segredo: chave trocada ou linha alterada", version)
            raise FactorUnavailable()
        return secret
