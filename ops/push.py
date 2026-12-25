"""Chave dos avisos do navegador (Web Push): python -m ops.push new-key

Ela identifica este servidor perante o serviço do Chrome. Fica só no `.env`, fora do banco e do Git. Trocá-la encerra
todas as inscrições: cada pessoa precisa ligar os avisos de novo.
"""

import argparse

from cryptography.hazmat.primitives.asymmetric import ec
from py_vapid.utils import b64urlencode


def new_key() -> str:
    number = ec.generate_private_key(ec.SECP256R1()).private_numbers().private_value
    return b64urlencode(number.to_bytes(32))


def main(arguments: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m ops.push", description=__doc__.splitlines()[0])
    parser.add_argument("action", choices=["new-key"])
    parser.parse_args(arguments)
    print(f"PDV_PUSH_KEY={new_key()}")


if __name__ == "__main__":
    main()
