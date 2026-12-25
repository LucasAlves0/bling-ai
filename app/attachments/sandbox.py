"""Abre um arquivo em outro processo, com prazo, memória e nada além do próprio arquivo.

O processo não herda variáveis de ambiente, porque nelas estão as senhas do banco e as chaves. Ele recebe os bytes pela
entrada e responde pela saída: nenhum arquivo temporário é criado, e o nome do anexo não chega até ele.

O que isto não faz está em docs/ATTACHMENTS.md: o sistema operacional ainda deixaria um código nativo malicioso ler o
que o usuário do worker lê. Fechar isso é uma decisão da hospedagem.
"""

import asyncio
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path

from app.attachments.files import MAX_BYTES, FileKind

SECONDS = 20
MEMORY = 768 * 1024 * 1024
_HEADER = 1024 * 1024  # cabe o texto das páginas, que vem junto da resposta
_PROGRAM = Path(__file__).with_name("inspect_file.py")
REASONS = frozenset({"protegido", "conteudo_ativo", "paginas", "dimensoes", "animada", "invalido"})


class Broken(Exception):
    """O processo não respondeu direito: caiu, passou do prazo ou da memória. Pode ter sido o arquivo ou a máquina."""


@dataclass(frozen=True)
class Inspected:
    """`reason` diz por que foi recusado. Sem ele, `content` é a cópia limpa."""

    reason: str | None = None
    content: bytes = b""
    pages: int | None = None
    width: int | None = None
    height: int | None = None
    texts: tuple[str, ...] = ()  # o que está escrito em cada página de um PDF


def _libraries() -> str:
    found = importlib.util.find_spec("pypdf")
    if found is None or found.origin is None:  # quem inicia o worker precisa saber, e não quem mandou o arquivo
        raise RuntimeError("Falta instalar as dependências de leitura de arquivos.")
    return str(Path(found.origin).parents[1])


def _command(kind: FileKind, seconds: float, memory: int) -> list[str]:
    # No Windows, o python.exe da .venv só inicia o verdadeiro: seriam dois processos, e o limite permite um.
    python = getattr(sys, "_base_executable", None) or sys.executable
    return [python, "-I", "-S", "-B", str(_PROGRAM), str(kind), _libraries(), str(max(1, int(seconds))), str(memory)]


def _environment() -> dict[str, str]:
    return {name: os.environ[name] for name in ("SYSTEMROOT",) if name in os.environ}  # sem ele, o Windows não inicia


@contextmanager
def _confined(process: subprocess.Popen, seconds: float, memory: int) -> Iterator[None]:
    """No Windows, um Job Object limita memória, tempo de processador e processos. O Linux faz isso no próprio filho."""
    if sys.platform != "win32":
        yield
        return
    from app.attachments import windows_job

    with windows_job.limited(process, seconds, memory):
        yield


def run(kind: FileKind, content: bytes, seconds: float = SECONDS, memory: int = MEMORY) -> Inspected:
    """Bloqueia até o prazo. O arquivo só é entregue depois de os limites estarem valendo."""
    with tempfile.TemporaryDirectory(prefix="teseu-", ignore_cleanup_errors=True) as empty:
        process = subprocess.Popen(  # noqa: S603 (só o Python desta instalação, com argumentos fixos)
            _command(kind, seconds, memory),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd=empty,
            env=_environment(),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        deadline = threading.Timer(seconds, process.kill)
        deadline.start()
        try:
            with _confined(process, seconds, memory):
                giving = threading.Thread(target=_give, args=(process, content), daemon=True)
                giving.start()
                answer = process.stdout.read(_HEADER + MAX_BYTES + 1)
                if len(answer) > _HEADER + MAX_BYTES:
                    raise Broken
                if process.wait() != 0:
                    raise Broken
        finally:
            deadline.cancel()
            process.kill()
            process.wait()
            process.stdout.close()
            with suppress(OSError):
                process.stdin.close()
    return _read(answer)


def _give(process: subprocess.Popen, given: bytes) -> None:
    with suppress(OSError, ValueError):  # o processo pode acabar antes de ler tudo
        process.stdin.write(given)
        process.stdin.close()


def _read(answer: bytes) -> Inspected:
    """O filho leu um arquivo desconhecido: a resposta dele também não merece confiança."""
    header, _, content = answer.partition(b"\n")
    try:
        found = json.loads(header)
        if found["ok"] is not True:
            return Inspected(reason=found["reason"] if found["reason"] in REASONS else "invalido")
        sizes = {name: found.get(name) for name in ("pages", "width", "height")}
        texts = tuple(found.get("texts", ()))
    except (ValueError, KeyError, TypeError):
        raise Broken from None
    if not 0 < len(content) <= MAX_BYTES or any(
        value is not None and (type(value) is not int or not 0 < value < 100_000) for value in sizes.values()
    ):
        raise Broken
    if len(texts) > (sizes["pages"] or 0) or not all(isinstance(text, str) for text in texts):
        raise Broken
    return Inspected(content=content, texts=texts, **sizes)


async def inspect(kind: FileKind, content: bytes, seconds: float = SECONDS, memory: int = MEMORY) -> Inspected:
    """Em uma thread: o loop de eventos que o banco exige no Windows não sabe iniciar processos."""
    return await asyncio.to_thread(run, kind, content, seconds, memory)
