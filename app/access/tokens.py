"""Códigos secretos de uso limitado: links de convite e sessões.

Com 256 bits aleatórios, ninguém os adivinha, e SHA-256 basta para guardá-los. O cálculo lento do
Argon2id só faz falta em senhas, que pessoas escolhem.
"""

import hashlib
import re
import secrets

_FORMAT = re.compile(r"[A-Za-z0-9_-]{43}")


def new_token() -> tuple[str, bytes]:
    """O código e o hash que fica no banco."""
    token = secrets.token_urlsafe(32)
    return token, hash_token(token)


def hash_token(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def is_token(value: str) -> bool:
    """Evita consultar o banco por algo que nunca foi um código daqui."""
    return _FORMAT.fullmatch(value) is not None
