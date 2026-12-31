"""Abre um arquivo em outro processo, com prazo, memória e nada além do próprio arquivo.

O processo não herda variáveis de ambiente, porque nelas estão as senhas do banco e as chaves. Ele recebe os bytes pela
entrada e responde pela saída: nenhum arquivo temporário é criado, e o nome do anexo não chega até ele.

No Linux, o kernel recusa arquivos, rede e processos até a um código nativo. No Windows, ele só não consegue alterar os
arquivos do usuário: ainda leria o que o worker lê e chegaria à rede. O que falta está em docs/ATTACHMENTS.md.
"""

import asyncio
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path

from app.attachments.files import MAX_BYTES, FileKind, kind_of

SECONDS = 20
MEMORY = 768 * 1024 * 1024
_HEADER = 1024 * 1024  # cabe o texto das páginas, que vem junto da resposta
MAX_ANSWER = _HEADER + MAX_BYTES
_PROGRAM = Path(__file__).with_name("inspect_file.py")
REASONS = frozenset({"protegido", "conteudo_ativo", "paginas", "dimensoes", "animada", "invalido"})
MISSING = (None, "ilegivel", "longo")


class Broken(Exception):
    """O processo não respondeu direito: caiu, passou do prazo ou da memória. Pode ter sido o arquivo ou a máquina."""


class ReaderUnavailable(Exception):
    """Ninguém chegou a abrir o arquivo. Ele volta para a quarentena, e a tentativa não conta contra ele."""


@dataclass(frozen=True)
class Inspected:
    """`reason` diz por que foi recusado. Sem ele, `content` é a cópia limpa."""

    reason: str | None = None
    content: bytes = b""
    pages: int | None = None
    width: int | None = None
    height: int | None = None
    texts: tuple[str, ...] = ()  # o que está escrito em cada página de um PDF
    missing: str | None = None  # por que uma parte do texto não veio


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


def run(
    kind: FileKind,
    content: bytes,
    seconds: float = SECONDS,
    memory: int = MEMORY,
    started: Callable[[subprocess.Popen], None] = lambda _: None,
) -> Inspected:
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
        started(process)
        deadline = threading.Timer(seconds, process.kill)
        deadline.start()
        try:
            with _confined(process, seconds, memory):
                giving = threading.Thread(target=_give, args=(process, content), daemon=True)
                giving.start()
                answer = process.stdout.read(MAX_ANSWER + 1)
                if len(answer) > MAX_ANSWER:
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
    return accepted(kind, answer)


def _give(process: subprocess.Popen, given: bytes) -> None:
    with suppress(OSError, ValueError):  # o processo pode acabar antes de ler tudo
        process.stdin.write(given)
        process.stdin.close()


def accepted(kind: FileKind, answer: bytes) -> Inspected:
    found = _read(answer)
    if found.reason is None and kind_of(found.content) is not kind:  # seria servido com o tipo do original
        raise Broken
    return found


def _read(answer: bytes) -> Inspected:
    """O filho leu um arquivo desconhecido: a resposta dele também não merece confiança."""
    header, _, content = answer.partition(b"\n")
    if len(header) > _HEADER:
        raise Broken
    try:
        found = json.loads(header)
        if found["ok"] is not True:
            return Inspected(reason=found["reason"] if found["reason"] in REASONS else "invalido")
        sizes = {name: found.get(name) for name in ("pages", "width", "height")}
        texts, missing = tuple(found.get("texts", ())), found.get("missing")
    except (ValueError, KeyError, TypeError, RecursionError):
        raise Broken from None
    if not 0 < len(content) <= MAX_BYTES or any(
        value is not None and (type(value) is not int or not 0 < value < 100_000) for value in sizes.values()
    ):
        raise Broken
    if len(texts) > (sizes["pages"] or 0) or not all(isinstance(text, str) for text in texts) or missing not in MISSING:
        raise Broken
    # O banco não guarda um nulo nem meia letra, e um PDF pode trazer os dois.
    texts = tuple(text.encode("utf-8", "replace").decode().replace("\0", " ") for text in texts)
    return Inspected(content=content, texts=texts, missing=missing, **sizes)


async def inspect(kind: FileKind, content: bytes, seconds: float = SECONDS, memory: int = MEMORY) -> Inspected:
    """Em uma thread: o loop de eventos que o banco exige no Windows não sabe iniciar processos.

    Cancelar encerra o processo. A thread não pode ser cancelada, e ele seguiria até o prazo com o arquivo aberto.
    """
    running: list[subprocess.Popen] = []
    gone = threading.Event()

    def started(process: subprocess.Popen) -> None:
        running.append(process)
        if gone.is_set():  # cancelado antes de ele existir
            process.kill()

    try:
        return await asyncio.to_thread(run, kind, content, seconds, memory, started)
    except asyncio.CancelledError:
        gone.set()
        for process in running:
            process.kill()
        raise
