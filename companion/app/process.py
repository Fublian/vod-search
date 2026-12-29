"""Programs we start may not outlive us."""
import ctypes
from ctypes import wintypes


def end_with_us(process):
    """Windows stops the process when the companion ends, however it ends. Or it could keep running,
    and keep the graphics memory. Returns a function to call when the process has ended."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    job = kernel.CreateJobObjectW(None, None)
    limits = (ctypes.c_ubyte * 144)()  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
    ctypes.c_uint32.from_buffer(limits, 16).value = 0x2000  # LimitFlags: KILL_ON_JOB_CLOSE
    if not (kernel.SetInformationJobObject(job, 9, limits, len(limits))
            and kernel.AssignProcessToJobObject(job, int(process._handle))):
        process.kill()
        raise RuntimeError("Windows could not tie the program to this one")
    return lambda: kernel.CloseHandle(job)
