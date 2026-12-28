"""Os limites do Windows: o processo morre ao passar da memória ou do processador e não cria outros nem altera arquivos.

Ler arquivos e usar a rede continuam possíveis para um código nativo. Medido em tests/test_attachment_isolation.py.
"""

import ctypes
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from ctypes import wintypes

_ACTIVE_PROCESS, _PROCESS_MEMORY, _PROCESS_TIME = 0x8, 0x100, 0x2
_DIE_ON_EXCEPTION, _KILL_ON_CLOSE = 0x400, 0x2000
_EXTENDED = 9  # JobObjectExtendedLimitInformation
_QUERY, _ADJUST_DEFAULT = 0x8, 0x80
_LOW, _INTEGRITY, _INTEGRITY_LEVEL = "S-1-16-4096", 0x20, 25  # SE_GROUP_INTEGRITY e TokenIntegrityLevel


class _Basic(ctypes.Structure):
    _fields_ = (
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    )


class _Extended(ctypes.Structure):
    _fields_ = (
        ("Basic", _Basic),
        ("IoInfo", ctypes.c_uint64 * 6),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    )


class _Label(ctypes.Structure):
    _fields_ = (("Sid", wintypes.LPVOID), ("Attributes", wintypes.DWORD))


def _lower(process: subprocess.Popen, kernel) -> None:
    """Integridade baixa: o que é do usuário só pode ser lido."""
    rights = ctypes.WinDLL("advapi32", use_last_error=True)
    rights.OpenProcessToken.argtypes = (wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE))
    rights.ConvertStringSidToSidW.argtypes = (wintypes.LPCWSTR, ctypes.POINTER(wintypes.LPVOID))
    rights.SetTokenInformation.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
    rights.GetLengthSid.argtypes = (wintypes.LPVOID,)
    kernel.LocalFree.argtypes = (wintypes.LPVOID,)
    token, level = wintypes.HANDLE(), wintypes.LPVOID()
    if not rights.OpenProcessToken(int(process._handle), _QUERY | _ADJUST_DEFAULT, ctypes.byref(token)):  # noqa: SLF001
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if not rights.ConvertStringSidToSidW(_LOW, ctypes.byref(level)):
            raise ctypes.WinError(ctypes.get_last_error())
        label = _Label(level, _INTEGRITY)
        size = ctypes.sizeof(label) + rights.GetLengthSid(level)
        if not rights.SetTokenInformation(token, _INTEGRITY_LEVEL, ctypes.byref(label), size):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel.LocalFree(level)
        kernel.CloseHandle(token)


def _kernel():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
    kernel.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
    kernel.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    return kernel


@contextmanager
def limited(process: subprocess.Popen, seconds: float, memory: int) -> Iterator[None]:
    kernel = _kernel()
    job = kernel.CreateJobObjectW(None, None)
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        limits = _Extended()
        limits.Basic.LimitFlags = _ACTIVE_PROCESS | _PROCESS_MEMORY | _PROCESS_TIME | _DIE_ON_EXCEPTION | _KILL_ON_CLOSE
        limits.Basic.ActiveProcessLimit = 1
        limits.Basic.PerProcessUserTimeLimit = int(seconds * 10_000_000)  # em centenas de nanossegundos
        limits.ProcessMemoryLimit = memory
        if not kernel.SetInformationJobObject(job, _EXTENDED, ctypes.byref(limits), ctypes.sizeof(limits)):
            raise ctypes.WinError(ctypes.get_last_error())
        if not kernel.AssignProcessToJobObject(job, int(process._handle)):  # noqa: SLF001 (não há outro acesso)
            raise ctypes.WinError(ctypes.get_last_error())
        _lower(process, kernel)
        yield
    finally:
        kernel.CloseHandle(job)  # fechar encerra o que ainda estiver rodando
