"""O leitor de arquivos em um contêiner só dele (DT-52): o serviço que roda lá dentro e quem o chama do worker.

O contêiner não tem rede, senhas nem privilégios, e o disco dele é só de leitura (compose.reader.yaml). Os dois se falam
por um socket local, em um volume que só eles alcançam. Cada arquivo ainda é aberto no processo isolado de sempre.

**Nada na aplicação usa isto ainda.** Ligar depende da decisão da DT-52 (docs/ATTACHMENTS.md). Este módulo só importa o
leitor: a imagem não leva o resto da aplicação.
"""

import asyncio
import json
import logging
import os
import socket
import sys
from collections.abc import Awaitable, Callable
from contextlib import suppress

from app.attachments import sandbox
from app.attachments.files import MAX_BYTES, FileKind
from app.attachments.sandbox import Broken, Inspected, ReaderUnavailable

logger = logging.getLogger(__name__)

AT_ONCE = 2  # cabe na memória do contêiner; quem chega depois volta para a quarentena, sem esperar aqui
HELLO_SECONDS = 5
SECONDS = 2 * HELLO_SECONDS + sandbox.SECONDS + 5
_READY, _BUSY = b"+", b"-"
_LINE = 64
# O que a imagem do Python e o Docker definem. Qualquer outra variável pode ser uma senha que não deveria estar ali.
_HARMLESS = {"PATH", "HOME", "HOSTNAME", "LANG", "LC_CTYPE", "GPG_KEY"}


class RemoteReader:
    """Do lado do worker. A resposta passa pela mesma conferência da de um processo daqui."""

    def __init__(self, path: str) -> None:
        self._path = path

    async def inspect(self, kind: FileKind, content: bytes) -> Inspected:
        """`ReaderUnavailable` se ninguém começou a ler: a culpa não é do arquivo. Depois disso, `Broken`."""
        writer = None
        try:
            try:
                async with asyncio.timeout(HELLO_SECONDS):
                    reader, writer = await asyncio.open_unix_connection(self._path)
                    if await reader.read(1) != _READY:
                        raise ReaderUnavailable
            except OSError as exc:  # inclusive o prazo
                raise ReaderUnavailable from exc
            try:
                async with asyncio.timeout(SECONDS):
                    writer.write(f"{kind} {len(content)}\n".encode() + content)
                    await writer.drain()
                    answer = await _until_the_end(reader, sandbox.MAX_ANSWER)
            except OSError as exc:
                raise Broken from exc
            return sandbox.accepted(kind, answer)
        finally:
            if writer is not None:  # também ao desistir: é assim que o outro lado sabe que pode parar
                writer.close()


async def _until_the_end(reader: asyncio.StreamReader, most: int) -> bytes:
    answer = bytearray()
    while part := await reader.read(64 * 1024):
        answer += part
        if len(answer) > most:
            raise Broken
    return bytes(answer)


class Service:
    """Do lado do contêiner. Não guarda nada, e o registro não diz nada do arquivo."""

    def __init__(self, inspect: Callable[[FileKind, bytes], Awaitable[Inspected]] = sandbox.inspect) -> None:
        self._inspect, self._busy = inspect, 0

    async def attend(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        free = self._busy < AT_ONCE
        self._busy += free
        try:
            writer.write(_READY if free else _BUSY)
            if free:
                async with asyncio.timeout(SECONDS):
                    writer.write(await self._answer(reader))
                    await writer.drain()
        except (Broken, OSError, EOFError, ValueError) as exc:  # fechar sem responder já diz que não deu certo
            logger.warning("Um arquivo não foi lido (%s).", type(exc).__name__)
        finally:
            self._busy -= free
            writer.close()

    async def _answer(self, reader: asyncio.StreamReader) -> bytes:
        async with asyncio.timeout(HELLO_SECONDS):
            if not (line := await reader.readline()):  # só veio saber se há alguém aqui
                return b""
            kind, size = line.split()
            if not 0 < int(size) <= MAX_BYTES:
                raise ValueError
            kind, content = FileKind(kind.decode()), await reader.readexactly(int(size))
        reading, left = asyncio.create_task(self._inspect(kind, content)), asyncio.create_task(reader.read(1))
        try:
            await asyncio.wait({reading, left}, return_when=asyncio.FIRST_COMPLETED)
            if not reading.done():
                raise ConnectionResetError  # quem pediu desistiu
            return _written(reading.result())
        finally:
            for one in (reading, left):
                one.cancel()
            await asyncio.gather(reading, left, return_exceptions=True)


def _written(found: Inspected) -> bytes:
    """O mesmo formato que o processo isolado usa, para haver uma só leitura dele."""
    if found.reason:
        return json.dumps({"ok": False, "reason": found.reason}).encode() + b"\n"
    names = ("pages", "width", "height", "texts", "missing")
    return json.dumps({"ok": True} | {one: getattr(found, one) for one in names}).encode() + b"\n" + found.content


# O maior limite que ainda é uma parede: 2 GB, 64 processos e 2 processadores.
_MOST = {"memory.max": 2 * 1024**3, "pids.max": 64, "cpu.max": 2}


def missing_walls() -> list[str]:
    """O que falta em volta deste processo. Um contêiner criado sem uma das paredes não pode abrir nada."""
    with open("/proc/self/status", encoding="ascii", errors="replace") as status:
        known = dict(line.split(":", 1) for line in status)
    checks = {
        "usuário comum": os.getuid() != 0,
        "nenhum privilégio": not any(int(known[one], 16) for one in ("CapBnd", "CapEff", "CapPrm")),
        "nenhum privilégio novo": known["NoNewPrivs"].strip() == "1",
        "disco só de leitura": bool(os.statvfs("/").f_flag & os.ST_RDONLY),
        # Uma rede "interna" do Docker não tem saída, mas tem vizinhos: só vale não ter nenhuma.
        "sem rede": [name for _, name in socket.if_nameindex()] == ["lo"],
        "limite de memória": _limited("memory.max"),
        "limite de processos": _limited("pids.max"),
        "limite de processador": _limited("cpu.max"),
        "sem outras variáveis": all(one in _HARMLESS or one.startswith("PYTHON") for one in os.environ),
    }
    return [name for name, stands in checks.items() if not stands]


def _limited(name: str) -> bool:
    """Sem um limite, o kernel escreve "max". Sem o arquivo, não há como saber, e vale como se não houvesse limite.

    Um número não basta: onde o systemd cuida dos contêineres, ele põe sozinho um limite de milhares de processos.
    """
    try:
        with open(f"/sys/fs/cgroup/{name}", encoding="ascii") as limit:
            most, *period = (int(one) for one in limit.read().split())
    except (OSError, ValueError):
        return False
    return 0 < most <= _MOST[name] * (period[0] if period else 1)


def _unseen() -> None:
    """Um processo isolado tem o mesmo usuário deste. O kernel deixa de mostrar a ele a memória daqui."""
    import ctypes

    not_dumpable = 4
    if ctypes.CDLL(None, use_errno=True).prctl(not_dumpable, 0, 0, 0, 0):
        raise OSError(ctypes.get_errno(), "prctl")


async def serve(path: str) -> None:
    before = os.umask(0o117)  # só o usuário e o grupo dos dois contêineres abrem o socket
    try:
        server = await asyncio.start_unix_server(Service().attend, path, limit=_LINE)
    finally:
        os.umask(before)  # a pasta vazia de cada processo não abriria com a outra
    async with server:
        logger.info("Leitor de arquivos pronto.")
        await server.serve_forever()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    if missing := missing_walls():
        sys.exit(f"O leitor não inicia sem: {', '.join(missing)}.")
    _unseen()
    with suppress(KeyboardInterrupt):
        asyncio.run(serve(sys.argv[1]))


if __name__ == "__main__":
    main()
