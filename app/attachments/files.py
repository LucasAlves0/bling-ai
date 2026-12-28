"""O que se aceita receber, antes de qualquer análise: o formato pelos primeiros bytes, o tamanho e um nome seguro.

Nada aqui abre o arquivo. Quem o abre é um processo separado (app/attachments/sandbox.py).
"""

import asyncio
import re
import unicodedata
from collections.abc import AsyncIterable
from enum import StrEnum

MAX_BYTES = 10 * 1024 * 1024
MAX_PER_QUESTION = 5
SECONDS = 60  # para o arquivo inteiro chegar
MAX_NAME = 120
_UNSAFE = re.compile(r"[\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff<>:\"/\\|?*]")


class FileKind(StrEnum):
    JPEG = "jpeg"
    PNG = "png"
    PDF = "pdf"


MEDIA = {FileKind.JPEG: "image/jpeg", FileKind.PNG: "image/png", FileKind.PDF: "application/pdf"}
EXTENSIONS = {FileKind.JPEG: "jpg", FileKind.PNG: "png", FileKind.PDF: "pdf"}
_SIGNATURES = {b"\xff\xd8\xff": FileKind.JPEG, b"\x89PNG\r\n\x1a\n": FileKind.PNG, b"%PDF-": FileKind.PDF}


class TooLarge(Exception):
    pass


class TooSlow(Exception):
    pass


def kind_of(content: bytes) -> FileKind | None:
    """Pela assinatura. O nome e o tipo que o navegador informa são só o que alguém escreveu."""
    return next((kind for start, kind in _SIGNATURES.items() if content.startswith(start)), None)


def safe_name(given: str, kind: FileKind) -> str:
    """Só para mostrar e para sugerir ao salvar: nenhum caminho é montado com ele. A extensão é a do formato real."""
    last = re.split(r"[/\\]", unicodedata.normalize("NFC", given))[-1]
    stem = " ".join(_UNSAFE.sub(" ", last).split()).rpartition(".")
    name = (stem[0] or stem[2]).strip(". ")
    ending = f".{EXTENSIONS[kind]}"
    return (name or "arquivo")[: MAX_NAME - len(ending)].rstrip(". ") + ending


async def receive(parts: AsyncIterable[bytes], limit: int = MAX_BYTES, seconds: float = SECONDS) -> bytes:
    """Lê até o limite e para. O tamanho que o navegador declara não é usado para confiar em nada."""
    content = bytearray()
    try:
        async with asyncio.timeout(seconds):
            async for part in parts:
                if len(content) + len(part) > limit:
                    raise TooLarge
                content += part
    except TimeoutError:
        raise TooSlow from None
    return bytes(content)
