"""Regras e cálculo das senhas. Argon2id pela argon2-cffi; nada de criptografia própria.

Regras do NIST SP 800-63B-4: tamanho mínimo, sem exigir tipos de caractere, e recusa da senha INTEIRA
quando ela é comum ou previsível. Conter um pedaço do nome não a torna fraca.
"""

import asyncio
import re
import unicodedata
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import cache
from pathlib import Path

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError

MIN_LENGTH, MAX_LENGTH = 15, 128

# Cerca de 150 ms e 64 MiB por cálculo no computador de desenvolvimento, medidos em 23/12/2026. O
# mínimo da OWASP é 19 MiB, 2 iterações e paralelismo 1. Ao aumentar estes valores, as senhas antigas
# continuam valendo e são recalculadas no próximo login (`needs_renewal`).
_HASHER = PasswordHasher(time_cost=3, memory_cost=64 * 1024, parallelism=1, hash_len=32, salt_len=16)

# Cada cálculo ocupa memória e um processador: sem limite, pedidos demais derrubariam a aplicação.
MAX_SIMULTANEOUS, MAX_WAITING = 2, 16
_EXECUTOR = ThreadPoolExecutor(MAX_SIMULTANEOUS, thread_name_prefix="senhas")
_in_use = 0

_ROWS = (
    "0123456789",
    "123456789",
    "abcdefghijklmnopqrstuvwxyz",
    "qwertyuiopasdfghjklzxcvbnm",
    "qwertyuiopasdfghjklçzxcvbnm",
    "qwertyuiop",
    "asdfghjkl",
    "1q2w3e4r5t6y7u8i9o0p",
    "1qaz2wsx3edc4rfv5tgb6yhn7ujm8ik9ol0p",
    "qazwsxedcrfvtgbyhnujmikolp",
)


OWN, KNOWN = (Path(__file__).with_name(name) for name in ("common_passwords.txt", "known_passwords.txt"))


class PasswordRejected(ValueError):
    """Diz o motivo, e nunca a senha."""


class PasswordsBusy(Exception):
    def __init__(self) -> None:
        super().__init__("Muitos pedidos ao mesmo tempo. Tente de novo em alguns segundos.")


def normalize(password: str) -> str:
    """O mesmo "ç" pode ser digitado como um ou dois caracteres, conforme o teclado (NFC)."""
    return unicodedata.normalize("NFC", password)


@cache
def _common() -> frozenset[str]:
    # A nossa tem palavras em português e do projeto; a outra vem do zxcvbn (ops/common_passwords.py).
    lines = [line for path in (OWN, KNOWN) for line in path.read_text(encoding="utf-8").splitlines()]
    return frozenset(line for line in lines if line and not line.startswith("#"))


def _is_repetition(text: str) -> str | None:
    """O trecho que, repetido, forma o texto todo."""
    for size in range(1, (len(text) + 1) // 2 + 1):  # "gato gato": a última vez fica sem o espaço
        if (text[:size] * (len(text) // size + 1))[: len(text)] == text:
            return text[:size]
    return None


def _is_sequence(text: str) -> bool:
    return any(text in row * (len(text) // len(row) + 2) for base in _ROWS for row in (base, base[::-1]))


def core_of(text: str) -> str:
    """A palavra, sem os números e sinais das pontas."""
    return text.strip("0123456789 !@#$%&*()-_=+.,;:?/")


def _is_common(text: str) -> bool:
    # "Senha!123456789" é só a palavra comum enfeitada; "a senha do cofre é azul 9" não é.
    core = core_of(text)
    rest = re.sub(r"\D", "", text.replace(core, "", 1) if core else text)
    unit = _is_repetition(core) or core
    trivial = len(rest) <= 6 or _is_sequence(rest) or _is_repetition(rest) is not None
    return text in _common() or (bool(core) and trivial and (core in _common() or unit in _common()))


def _letters(text: str) -> str:
    return re.sub(r"[\W_]+", "", text.casefold())


def check_policy(password: str, *context: str) -> str:
    """Devolve a senha normalizada. `context`: e-mail, nome e empresa, que não podem SER a senha."""
    try:
        text = normalize(password)
        text.encode()
    except UnicodeEncodeError:
        raise PasswordRejected("A senha tem um caractere que não pode ser usado.") from None
    if len(text) < MIN_LENGTH:
        raise PasswordRejected(f"Use pelo menos {MIN_LENGTH} caracteres. Uma frase é mais fácil de lembrar.")
    if len(text) > MAX_LENGTH:
        raise PasswordRejected(f"Use no máximo {MAX_LENGTH} caracteres.")
    folded = text.casefold()
    if _is_repetition(folded) or _is_sequence(folded):
        raise PasswordRejected("Essa senha é uma repetição ou sequência, fácil de adivinhar. Escolha outra.")
    if _is_common(folded):
        raise PasswordRejected("Essa senha é muito usada. Escolha outra, e não uma variação dela.")
    if _letters(text) in {_letters(value) for value in context if value}:
        raise PasswordRejected("A senha não pode ser o seu e-mail, o seu nome ou o nome da empresa.")
    return text


def compute_hash(password: str) -> str:
    """Cálculo direto, para comandos. Na API, use `hash_password`, que não para as outras requisições."""
    return _HASHER.hash(normalize(password))


@cache
def _decoy() -> str:
    return _HASHER.hash("nenhuma conta tem esta senha")


def _matches(stored: str | None, password: str) -> bool:
    # Sem conta, faz o mesmo cálculo: o tempo da resposta não pode dizer se ela existe.
    decoy = _decoy()
    try:
        text = normalize(password)
        text.encode()
    except UnicodeEncodeError:
        text, stored = "", None
    try:
        _HASHER.verify(stored or decoy, text)
    except VerifyMismatchError:
        return False
    return stored is not None


@contextmanager
def slot() -> Iterator[None]:
    """Garante a vez antes de contar uma tentativa: quem não foi atendido não perde uma."""
    global _in_use
    if _in_use >= MAX_SIMULTANEOUS + MAX_WAITING:
        raise PasswordsBusy()
    _in_use += 1
    try:
        yield
    finally:
        _in_use -= 1


async def hash_password(password: str) -> str:
    return await asyncio.get_running_loop().run_in_executor(_EXECUTOR, compute_hash, password)


async def verify_password(stored: str | None, password: str) -> bool:
    return await asyncio.get_running_loop().run_in_executor(_EXECUTOR, _matches, stored, password)


def needs_renewal(stored: str) -> bool:
    return _HASHER.check_needs_rehash(stored)
