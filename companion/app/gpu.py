"""How much graphics memory our own programs use right now, as counted by Windows (the same numbers as Task Manager)."""
import ctypes
import functools
import winreg
from ctypes import wintypes

FORMAT_LARGE = 0x400
MORE_DATA = 0x800007D2


class _Value(ctypes.Structure):
    _fields_ = [("status", wintypes.DWORD), ("large", ctypes.c_longlong)]


class _Item(ctypes.Structure):
    _fields_ = [("name", wintypes.LPWSTR), ("value", _Value)]


@functools.cache
def total_gb() -> float | None:
    """The graphics memory of the biggest graphics card in this PC."""
    most = 0
    cards = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
    for i in range(32):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, rf"{cards}\{i:04}") as card:
                size = winreg.QueryValueEx(card, "HardwareInformation.qwMemorySize")[0]
                most = max(most, size if isinstance(size, int) else 0)
        except OSError:
            continue
    return round(most / 1024 ** 3, 1) or None


def memory_gb(pids) -> float | None:
    """Dedicated graphics memory of these processes together. None if Windows cannot tell."""
    pids = [pid for pid in pids if pid]
    if not pids:
        return 0.0
    try:
        pdh = ctypes.WinDLL("pdh")
    except OSError:
        return None
    query = ctypes.c_void_p()
    if pdh.PdhOpenQueryW(None, None, ctypes.byref(query)):
        return None
    try:
        counters = []
        for pid in pids:
            counter = ctypes.c_void_p()
            path = f"\\GPU Process Memory(pid_{int(pid)}_*)\\Dedicated Usage"
            if pdh.PdhAddEnglishCounterW(query, path, None, ctypes.byref(counter)) == 0:
                counters.append(counter)
        if not counters or pdh.PdhCollectQueryData(query):
            return None
        total, seen = 0, False
        for counter in counters:
            size, count = wintypes.DWORD(0), wintypes.DWORD(0)
            status = pdh.PdhGetFormattedCounterArrayW(
                counter, FORMAT_LARGE, ctypes.byref(size), ctypes.byref(count), None)
            if status & 0xFFFFFFFF != MORE_DATA:
                continue
            buffer = ctypes.create_string_buffer(size.value)
            if pdh.PdhGetFormattedCounterArrayW(
                    counter, FORMAT_LARGE, ctypes.byref(size), ctypes.byref(count), buffer):
                continue
            items = ctypes.cast(buffer, ctypes.POINTER(_Item))
            total += sum(items[i].value.large for i in range(count.value))
            seen = True
        return round(total / 1024 ** 3, 1) if seen else None
    finally:
        pdh.PdhCloseQuery(query)
