"""Contadores e tempos do experimento, só em memória e sem identificadores reais."""

import ctypes
import hashlib
import hmac
import math
import secrets
import statistics
import sys
import time
from collections import Counter, deque
from collections.abc import Iterable
from ctypes import wintypes
from datetime import UTC, datetime

# Com menos amostras, um percentil alto é só o valor máximo com outro nome.
MIN_SAMPLES = {"p95": 20, "p99": 100}


class Clock:
    """Relógio de parede (UTC) para correlacionar máquinas; monotônico para durações neste processo."""

    def now(self) -> datetime:
        return datetime.now(UTC)

    def monotonic(self) -> float:
        return time.perf_counter()


class Pseudonyms:
    """Apelidos estáveis só durante a execução: a chave nasce e morre com o processo."""

    def __init__(self) -> None:
        self._key = secrets.token_bytes(32)

    def of(self, prefix: str, value: object) -> str:
        return f"{prefix}-{hmac.new(self._key, f'{prefix}:{value}'.encode(), hashlib.sha256).hexdigest()[:6]}"


def _percentile(ordered: list[float], fraction: float) -> float:
    return ordered[max(0, math.ceil(fraction * len(ordered)) - 1)]


def summarize(samples: Iterable[float]) -> dict[str, float | int | None]:
    ordered = sorted(samples)
    if not ordered:
        return {"amostras": 0, "media": None, "mediana": None, "p95": None, "p99": None, "maximo": None}
    count = len(ordered)
    return {
        "amostras": count,
        "media": round(statistics.fmean(ordered), 1),
        "mediana": round(statistics.median(ordered), 1),
        "p95": round(_percentile(ordered, 0.95), 1) if count >= MIN_SAMPLES["p95"] else None,
        "p99": round(_percentile(ordered, 0.99), 1) if count >= MIN_SAMPLES["p99"] else None,
        "maximo": round(ordered[-1], 1),
    }


def rate(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


# Etapas, na ordem do fluxo. "estimado" depende de relógios de máquinas diferentes.
STAGES = {
    "acao_ate_receber": "T0 → T2 · da marcação manual ao recebimento (margem humana de ±1 s)",
    "evento_ate_receber": "T1 → T2 · do horário do evento ao recebimento (estimado; o Bling informa só segundos)",
    "validar": "T2 → T3 · assinatura, leitura e registro",
    "obter_detalhe": "T3 → T4 · do primeiro evento do grupo ao detalhe atual: fila, consulta e novas leituras",
    "consulta_bling": "Uma consulta ao Bling, sem a espera na fila",
    "decidir": "T4 → T5 · diferenças e regra",
    "enviar": "T5 → T6 · até a escrita no canal do navegador",
    "receptor": "T2 → T6 · tudo o que depende do experimento, com a consulta e o agrupamento",
    "ate_navegador": "T6 → T7 · até a página receber (estimado pela diferença de relógio medida)",
    "ida_e_volta": "T6 → recibo · limite superior de T6 → T8, em um só relógio",
    "exibir": "T7 → T8 · do recebimento ao evento de exibição do Chrome",
    "total_estimado": "T1 → T8 · do evento à exibição (estimado)",
    "total_desde_acao": "T0 → T8 · da marcação manual à exibição (estimado, ±1 s)",
}


class Metrics:
    def __init__(self) -> None:
        self.started = time.perf_counter()
        self.counters: Counter[str] = Counter()
        self.suppressed: Counter[str] = Counter()
        self.rejected: Counter[str] = Counter()
        self._samples: dict[str, deque[float]] = {stage: deque(maxlen=5000) for stage in STAGES}

    def add(self, stage: str, seconds: float) -> float:
        milliseconds = round(seconds * 1000, 1)
        self._samples[stage].append(milliseconds)
        return milliseconds

    def rates(self) -> dict[str, float | None]:
        c, sent = self.counters, self.counters["avisos_enviados"]
        return {
            "exibidos_por_enviado": rate(c["avisos_exibidos"], sent),
            "duplicidade": rate(c["duplicados"], c["aceitos"] + c["duplicados"]),
            "falha_de_identificacao": rate(self.suppressed["sem_vendedor"], c["oportunidades"]),
            "avisos_incorretos_por_avaliado": rate(
                c["avaliados_incorretos"], c["avaliados_corretos"] + c["avaliados_incorretos"]
            ),
        }

    def report(self) -> dict[str, object]:
        minutes = (time.perf_counter() - self.started) / 60
        return {
            "minutos": round(minutes, 1),
            "contadores": dict(self.counters),
            "rejeitados": dict(self.rejected),
            "suprimidos": dict(self.suppressed),
            "taxas": self.rates(),
            "tempos_ms": {stage: {"descricao": STAGES[stage], **summarize(v)} for stage, v in self._samples.items()},
            "processo": {
                "cpu_segundos": round(time.process_time(), 2),
                "memoria_mb": memory_mb(),
                "tokens_de_ia": 0,  # o experimento não importa nenhum cliente de modelo
            },
        }


class _MemoryCounters(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        *[
            (name, ctypes.c_size_t)
            for name in (
                "PeakWorkingSetSize",
                "WorkingSetSize",
                "QuotaPeakPagedPoolUsage",
                "QuotaPagedPoolUsage",
                "QuotaPeakNonPagedPoolUsage",
                "QuotaNonPagedPoolUsage",
                "PagefileUsage",
                "PeakPagefileUsage",
            )
        ],
    ]


def memory_mb() -> float | None:
    """Memória residente deste processo, sem uma dependência só para isso."""
    if sys.platform == "win32":
        kernel32 = ctypes.WinDLL("kernel32")
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
        counters = _MemoryCounters(cb=ctypes.sizeof(_MemoryCounters))
        if not kernel32.K32GetProcessMemoryInfo(kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
            return None
        return round(counters.WorkingSetSize / 2**20, 1)
    try:
        with open("/proc/self/status", encoding="ascii") as status:
            return next((round(int(line.split()[1]) / 1024, 1) for line in status if line.startswith("VmRSS")), None)
    except OSError:
        return None
