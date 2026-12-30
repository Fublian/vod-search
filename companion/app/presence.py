"""Whether the user is at the PC, so automatic work never takes the graphics card from a game, and whether Chrome is open."""
import ctypes
import time
from ctypes import wintypes

from . import config

# What Windows says about a full-screen program: busy, full-screen game, presentation.
FULL_SCREEN = (2, 3, 4)


class LastInput(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


def idle_seconds() -> float:
    """Since the last use of the mouse or keyboard."""
    last = LastInput(ctypes.sizeof(LastInput), 0)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(last)):
        return 0
    return ((ctypes.windll.kernel32.GetTickCount() - last.dwTime) & 0xFFFFFFFF) / 1000  # the count starts over after 49 days


def full_screen() -> bool:
    state = ctypes.c_int()
    return ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state)) == 0 and state.value in FULL_SCREEN


def chrome_open() -> bool:
    """Has a window, also a minimized one. Its processes say nothing: Chrome can leave some behind when it is closed."""
    user, kernel = ctypes.WinDLL("user32"), ctypes.WinDLL("kernel32")
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    found = False

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def look(window, _):
        nonlocal found
        kind = ctypes.create_unicode_buffer(64)
        user.GetClassNameW(window, kind, 64)
        if not user.IsWindowVisible(window) or not kind.value.startswith("Chrome_WidgetWin"):
            return True  # the next window
        number = wintypes.DWORD()
        user.GetWindowThreadProcessId(window, ctypes.byref(number))
        process = kernel.OpenProcess(0x1000, False, number.value)  # PROCESS_QUERY_LIMITED_INFORMATION
        if process:
            path, size = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
            kernel.QueryFullProcessImageNameW(process, 0, path, ctypes.byref(size))
            kernel.CloseHandle(process)
            found = path.value.lower().endswith("\\chrome.exe")  # Discord and others have the same kind of window
        return not found

    user.EnumWindows(look, 0)
    return found


class ChromeWatch:
    """Notices that Chrome was closed. Only if it was open before: the companion can also be started without it."""
    WAIT = 10  # seconds. Chrome closes for a moment when it restarts for an update

    def __init__(self):
        self.last_seen = None

    def closed(self) -> bool:
        if chrome_open():
            self.last_seen = time.monotonic()
        return self.last_seen is not None and time.monotonic() - self.last_seen >= self.WAIT


def may_use_card(settings, now=False) -> bool:
    """For work that nobody is waiting for. now: the user pressed Sync now. Even then not next to a full-screen game."""
    if settings.auto_when == config.ANY_TIME:
        return True
    return (now or idle_seconds() >= settings.auto_away_minutes * 60) and not full_screen()
