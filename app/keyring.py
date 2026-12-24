"""Chaves que ficam fora do banco, com versão, para trocar uma sem perder o que a anterior cifrou."""

from cryptography.fernet import Fernet


def read_keys(text: str) -> dict[int, str]:
    """`versão:chave`, separadas por vírgula. ValueError, sem o valor, se algo estiver errado."""
    keys: dict[int, str] = {}
    for item in filter(None, (part.strip() for part in text.split(","))):
        version, _, key = item.partition(":")
        try:
            number, key = int(version), key.strip()
            Fernet(key)
        except ValueError:
            raise ValueError("use versão:chave, com chaves geradas pelo comando new-key") from None
        if not 1 <= number <= 32_767 or number in keys:
            raise ValueError("cada versão é um número diferente, a partir de 1")
        keys[number] = key
    return keys


def parse_keys(text: str) -> dict[int, Fernet]:
    return {version: Fernet(key) for version, key in read_keys(text).items()}


def new_key(newest: int) -> str:
    """A linha para o arquivo de configuração, com a versão seguinte à maior que já existe."""
    return f"{newest + 1}:{Fernet.generate_key().decode()}"
