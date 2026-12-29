"""The AI on this PC: llama.cpp with one small model, started for a search and stopped right after."""
import ctypes
import secrets
import socket
import subprocess
import time
from ctypes import wintypes

import httpx

from ..config import data_dir
from .base import AIError
from .openai_compatible import OpenAICompatible

CONTEXT = 12288  # tokens the model can see at once; more needs more graphics memory


def folder():
    return data_dir() / "local-ai"


def _end_with_us(process):
    """Windows stops the process when the companion ends, however it ends. Or it would keep the graphics memory."""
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
        raise AIError("The local AI could not be started safely")
    return lambda: kernel.CloseHandle(job)


class Local(OpenAICompatible):
    part_words = 4000

    def __init__(self, engine, model_file, label="AI on this PC"):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        key = secrets.token_urlsafe(24)
        self.stopped = False
        self.process = subprocess.Popen(
            [str(engine), "--model", str(model_file), "--host", "127.0.0.1", "--port", str(port), "--api-key", key,
             "--ctx-size", str(CONTEXT), "--parallel", "1", "--n-gpu-layers", "99", "--no-ui",
             "--cache-ram", "0"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW)
        self._release = _end_with_us(self.process)
        self.pid = self.process.pid
        super().__init__(label, f"http://127.0.0.1:{port}/v1", key, "local",
                         {"temperature": 0, "max_tokens": 2000, "chat_template_kwargs": {"enable_thinking": False}})
        self.health = f"http://127.0.0.1:{port}/health"

    def wait_until_ready(self):
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            if self.stopped or self.process.poll() is not None:
                raise AIError("The local AI stopped. There may not be enough free graphics memory.")
            try:
                if httpx.get(self.health, timeout=2).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.2)
        raise AIError("The local AI took too long to start")

    def close(self):
        if self.stopped:
            return
        self.stopped = True
        self.process.kill()
        self.process.wait(10)
        self._release()
        super().close()
