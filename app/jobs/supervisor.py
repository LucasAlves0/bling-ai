"""Mantém o worker de pé neste computador: se ele cair, outro começa. Na nuvem, quem faz isso é a hospedagem.

O supervisor não toca na fila nem no banco. Uma tarefa interrompida volta sozinha, como em qualquer queda do worker.

Os dois ficam ligados por dois canos. O primeiro é a entrada do worker: fechá-lo é o pedido de parada, igual no Windows
e no Linux. Se o supervisor for morto à força, o sistema o fecha, e o worker termina em vez de ficar sozinho.

O segundo leva um sinal do worker a cada poucos segundos. Ele sai do laço de eventos, então uma tarefa longa não o
interrompe; um laço travado, sim. Só a falta dele por `SILENCE_SECONDS` encerra o processo à força. O outro caso, o
de um laço que gira sem pegar tarefas, o próprio worker reconhece, e termina com `STUCK`.
"""

import contextlib
import logging
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Sequence
from typing import Protocol

logger = logging.getLogger("app.jobs")

STEADY_SECONDS = 60  # quem durou menos do que isto não chegou a trabalhar
MAX_QUICK_FALLS = 5
FIRST_DELAY, MAX_DELAY = 1.0, 60.0
LOOK_SECONDS = 0.3
MARGIN_SECONDS = 15  # além da espera pelas tarefas, para fechar as conexões
STUCK = 70  # como termina um worker que não conseguiu parar, ou que viu a própria fila presa
SILENCE_SECONDS = 120.0  # nenhuma tarefa segura o laço de eventos por tanto tempo
PULSE_SECONDS = 5.0
RECOVERED_SECONDS = 1800  # quem travou só prova que voltou a trabalhar depois de meia hora
LONGEST_LOOK = 5.0  # um computador que dormiu não é um worker calado


class GaveUp(Exception):
    """O worker cai ou trava seguidas vezes. Insistir esconderia a causa, que está nas mensagens dele."""


class Child(Protocol):
    def poll(self) -> int | None: ...

    def ask(self) -> None:
        """Pede para terminar o que está em andamento e sair."""

    def kill(self) -> None: ...

    def pulses(self) -> int:
        """Quantos sinais já chegaram."""


class Process:
    def __init__(self, command: Sequence[str]) -> None:
        self._process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE)  # noqa: S603
        self.pid, self._pulses = self._process.pid, 0
        threading.Thread(target=self._listen, name="sinais do worker", daemon=True).start()

    def _listen(self) -> None:
        # Lê sempre: um cano cheio travaria o worker. O que chega não importa, só que chegou.
        with self._process.stdout as signals:
            while signals.read1(1024):
                self._pulses += 1

    def pulses(self) -> int:
        return self._pulses

    def poll(self) -> int | None:
        return self._process.poll()

    def ask(self) -> None:
        self._process.stdin.close()

    def kill(self) -> None:
        self._process.kill()
        self._process.wait()


def worker_process(arguments: Sequence[str]) -> Callable[[], Child]:
    return lambda: Process([sys.executable, "-m", "app.jobs", "worker", "--supervised", *arguments])


def pulse_line() -> Callable[[], None]:
    """No worker: o que chamar a cada `PULSE_SECONDS`. A saída comum passa a ser a de erros, e o cano é só para isto."""
    line = os.dup(1)
    os.dup2(2, 1)

    def beat() -> None:
        with contextlib.suppress(OSError):  # o supervisor não existe mais, e `when_released` cuida disso
            os.write(line, b".")

    return beat


def when_released(stop: Callable[[], None], patience: float, leave: Callable[[int], None] = os._exit) -> None:
    """No worker: chama `stop` quando o supervisor pede ou desaparece, e sai à força se nem assim ele terminar."""

    def wait() -> None:
        while os.read(0, 1024):  # nada é enviado: só o fim importa
            pass
        stop()
        leave_after(patience, leave)

    threading.Thread(target=wait, name="supervisor", daemon=True).start()


def leave_after(patience: float, leave: Callable[[int], None] = os._exit) -> None:
    """Em uma thread: o laço de eventos pode ser justamente o que não termina."""
    time.sleep(patience)
    logger.error("O worker não terminou a tempo e foi encerrado à força.")
    leave(STUCK)


def supervise(
    start: Callable[[], Child],
    stopping: Callable[[], bool],
    patience: float,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    silence: float = SILENCE_SECONDS,
) -> int:
    """Quantas vezes o worker precisou recomeçar até alguém pedir para parar.

    Quem não termina até `patience` segundos depois do pedido é encerrado à força: a tarefa dele volta à fila. O mesmo
    vale para quem fica `silence` segundos sem sinal. Esse é substituído, com as mesmas esperas e o mesmo limite.
    """
    falls = quick = 0
    while True:
        child, began, asked = start(), clock(), None
        heard, silent, looked, stuck = 0, 0.0, began, False
        while (code := child.poll()) is None:
            if asked is None and stopping():
                asked = clock()
                child.ask()
            elif asked is not None and clock() - asked >= patience:
                logger.error("O worker não terminou em %g s e foi encerrado à força. A tarefa volta à fila.", patience)
                child.kill()
                return falls
            now = clock()
            silent = 0.0 if child.pulses() != heard else silent + min(now - looked, LONGEST_LOOK)
            heard, looked = child.pulses(), now
            if asked is None and silent >= silence:
                logger.error("O worker está sem sinal há %g s e foi encerrado à força. A tarefa volta à fila.", silence)
                child.kill()
                stuck = True
                break
            sleep(LOOK_SECONDS)
        if stopping() or code == 0:  # zero: alguém parou o próprio worker
            return falls
        falls += 1
        needed = RECOVERED_SECONDS if stuck or code == STUCK else STEADY_SECONDS
        quick = quick + 1 if clock() - began < needed else 1
        if quick > MAX_QUICK_FALLS:
            raise GaveUp()
        delay = min(FIRST_DELAY * 2 ** (quick - 1), MAX_DELAY)
        logger.warning("O worker parou (%s). Outro começa em %g s.", "travado" if stuck else f"código {code}", delay)
        until = clock() + delay
        while clock() < until:
            if stopping():
                return falls
            sleep(LOOK_SECONDS)
