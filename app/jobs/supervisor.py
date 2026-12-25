"""Mantém o worker de pé neste computador: se ele cair, outro começa. Na nuvem, quem faz isso é a hospedagem.

O supervisor não toca na fila nem no banco. Uma tarefa interrompida volta sozinha, como em qualquer queda do worker.
"""

import logging
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from typing import Protocol

logger = logging.getLogger("app.jobs")

STEADY_SECONDS = 60  # quem durou menos do que isto não chegou a trabalhar
MAX_QUICK_FALLS = 5
FIRST_DELAY, MAX_DELAY = 1.0, 60.0
LOOK_SECONDS = 0.3


class GaveUp(Exception):
    """O worker cai logo ao iniciar. Insistir esconderia a causa, que está nas mensagens dele."""


class Child(Protocol):
    def poll(self) -> int | None: ...

    def terminate(self) -> None: ...


def worker_process(arguments: Sequence[str]) -> Callable[[], Child]:
    return lambda: subprocess.Popen([sys.executable, "-m", "app.jobs", "worker", *arguments])  # noqa: S603


def supervise(
    start: Callable[[], Child],
    stopping: Callable[[], bool],
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Quantas vezes o worker precisou recomeçar até alguém pedir para parar."""
    falls = quick = 0
    while True:
        child, began, asked = start(), clock(), False
        while (code := child.poll()) is None:
            if stopping() and not asked:
                asked = True
                if sys.platform != "win32":  # no Windows, `terminate` mata, e o Ctrl+C já chegou aos dois
                    child.terminate()
            sleep(LOOK_SECONDS)
        if stopping() or code == 0:  # zero: alguém parou o próprio worker
            return falls
        falls += 1
        quick = quick + 1 if clock() - began < STEADY_SECONDS else 1
        if quick > MAX_QUICK_FALLS:
            raise GaveUp()
        delay = min(FIRST_DELAY * 2 ** (quick - 1), MAX_DELAY)
        logger.warning("O worker parou (código %s). Outro começa em %g s.", code, delay)
        until = clock() + delay
        while clock() < until:
            if stopping():
                return falls
            sleep(LOOK_SECONDS)
