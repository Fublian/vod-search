"""Downloads the local AI: llama.cpp and one model. Fixed versions, checked against known checksums."""
import hashlib
import logging
import shutil
import threading
import zipfile

import httpx

from .base import AIError
from .local import folder

log = logging.getLogger(__name__)

ENGINE = ("llama-b13799-bin-win-vulkan-x64.zip",
          "https://github.com/ggml-org/llama.cpp/releases/download/b13799/llama-b13799-bin-win-vulkan-x64.zip",
          "beb10e8a3fc3319606796edf76b3d0798a97619b5e78a48014bd33037d1eec5b")
MODEL = ("Qwen3.5-4B-Q4_K_M.gguf",
         "https://huggingface.co/unsloth/Qwen3.5-4B-GGUF/resolve/e87f176479d0855a907a41277aca2f8ee7a09523/"
         "Qwen3.5-4B-Q4_K_M.gguf",
         "00fe7986ff5f6b463e62455821146049db6f9313603938a70800d1fb69ef11a4")
MODEL_NAME = "Qwen3.5 4B"
SIZE = 2_770_000_000  # both downloads, for the progress bar


def engine_path():
    return folder() / "engine-b13799" / "llama-server.exe"


def model_path():
    return folder() / MODEL[0]


def installed() -> bool:
    return engine_path().is_file() and model_path().is_file()


class Stopped(Exception):
    pass


class Installer:
    def __init__(self):
        self.lock = threading.Lock()
        self.thread = None
        self.stopping = False
        self.done = 0
        self.error = None

    @property
    def busy(self):
        return self.thread is not None and self.thread.is_alive()

    def describe(self) -> dict:
        return {"state": "downloading" if self.busy else "ready" if installed() else "missing",
                "progress": round(min(1, self.done / SIZE), 3) if self.busy else 0, "error": self.error,
                "model": MODEL_NAME, "size_gb": round(SIZE / 1e9, 1)}

    def start(self):
        with self.lock:
            if self.busy or installed():
                return
            self.stopping, self.done, self.error = False, 0, None
            self.thread = threading.Thread(target=self._run, daemon=True)
            self.thread.start()

    def stop(self):
        self.stopping = True
        if self.thread:
            self.thread.join(30)

    def remove(self):
        self.stop()
        if folder().exists():
            shutil.rmtree(folder())

    def _run(self):
        try:
            folder().mkdir(parents=True, exist_ok=True)
            if not engine_path().is_file():
                archive = folder() / ENGINE[0]
                self._download(ENGINE[1], archive, ENGINE[2])
                unpacked = folder() / "unpacking"
                shutil.rmtree(unpacked, ignore_errors=True)
                with zipfile.ZipFile(archive) as z:
                    z.extractall(unpacked)
                shutil.rmtree(engine_path().parent, ignore_errors=True)
                unpacked.rename(engine_path().parent)
                archive.unlink()
            if not model_path().is_file():
                self._download(MODEL[1], model_path(), MODEL[2])
            log.info("The local AI is installed")
        except Stopped:
            pass
        except Exception as e:
            log.exception("Installing the local AI failed")
            self.error = str(e) if isinstance(e, AIError) else \
                "No space left on the disk" if getattr(e, "errno", 0) == 28 else \
                "The download was interrupted. Try again; it continues where it was."

    def _download(self, url, target, checksum):
        """Continues a partial file. The real name only appears once the checksum is right."""
        part = target.with_name(target.name + ".part")
        digest = hashlib.sha256()
        have = part.stat().st_size if part.exists() else 0
        with open(part, "ab") as f, httpx.stream(
                "GET", url, follow_redirects=True, timeout=30,
                headers={"Range": f"bytes={have}-"} if have else {}) as response:
            if response.status_code == 416:  # it was already complete
                pass
            else:
                response.raise_for_status()
                if have and response.status_code != 206:  # the server sends everything again
                    f.truncate(0)
                    have = 0
                self.done += have
                for block in response.iter_bytes(1 << 20):
                    if self.stopping:
                        raise Stopped
                    f.write(block)
                    self.done += len(block)
        with open(part, "rb") as f:
            while block := f.read(1 << 22):
                if self.stopping:
                    raise Stopped
                digest.update(block)
        if digest.hexdigest() != checksum:
            part.unlink()
            raise AIError("The download was damaged, so it was deleted. Try again.")
        part.replace(target)
