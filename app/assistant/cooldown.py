"""Um provedor que falha seguidas vezes descansa um pouco, em vez de receber todas as perguntas da loja.

Vale para este processo. Com vários, cada um conclui sozinho: é uma economia, e não um limite.
"""

import time
from collections.abc import Callable

from app.assistant.contracts import Fault

FAILURES = 3
SECONDS = 60.0
# Só o que diz respeito ao provedor. Uma resposta fora do formato pode ser culpa da pergunta.
_ILL = frozenset({Fault.LIMITED, Fault.UNREACHABLE, Fault.TIMEOUT, Fault.OVERLOADED})


class Cooldown:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._failures: dict[str, int] = {}
        self._until: dict[str, float] = {}

    def resting(self, provider: str) -> bool:
        return self._until.get(provider, 0.0) > self._clock()

    def failed(self, provider: str, fault: Fault) -> None:
        if fault not in _ILL:
            return
        self._failures[provider] = self._failures.get(provider, 0) + 1
        if self._failures[provider] >= FAILURES:
            # Depois do descanso, uma só falha basta para descansar de novo.
            self._until[provider] = self._clock() + SECONDS

    def worked(self, provider: str) -> None:
        self._failures.pop(provider, None)
        self._until.pop(provider, None)
