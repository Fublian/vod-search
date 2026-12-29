"""Whether the user is at the PC, so automatic work never takes the graphics card from a game."""
import ctypes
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


def may_use_card(settings, now=False) -> bool:
    """For work that nobody is waiting for. now: the user pressed Sync now. Even then not next to a full-screen game."""
    if settings.auto_when == config.ANY_TIME:
        return True
    return (now or idle_seconds() >= settings.auto_away_minutes * 60) and not full_screen()
