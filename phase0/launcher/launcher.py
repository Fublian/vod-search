"""Native messaging host: read one message, start the companion if needed, reply, exit."""
import json
import secrets
import struct
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

PORT = 8765
PHASE0 = Path(__file__).resolve().parent.parent
DATA = PHASE0 / "data"
PYTHON = PHASE0.parent / ".venv" / "Scripts" / "python.exe"


def get_token():
    DATA.mkdir(exist_ok=True)
    path = DATA / "token.txt"
    try:
        with open(path, "x") as f:
            f.write(secrets.token_urlsafe(32))
    except FileExistsError:
        pass
    return path.read_text().strip()


def health(token):
    request = urllib.request.Request(f"http://127.0.0.1:{PORT}/health",
                                     headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(request, timeout=1) as r:
            return json.load(r)
    except OSError:
        return None


def spawn():
    """Returns True if the companion could leave Chrome's job object."""
    # Not pythonw.exe with DETACHED_PROCESS: in Python 3.13.0 the venv's pythonw.exe starts the
    # console python.exe, which then opens a terminal window. A hidden console avoids that.
    hidden = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    options = dict(cwd=PHASE0, close_fds=True, stdin=subprocess.DEVNULL,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    command = [str(PYTHON), str(PHASE0 / "companion.py")]
    try:
        subprocess.Popen(command, creationflags=hidden | subprocess.CREATE_BREAKAWAY_FROM_JOB, **options)
        return True
    except PermissionError:
        subprocess.Popen(command, creationflags=hidden, **options)
        return False


def start():
    token = get_token()
    info, breakaway, already = health(token), None, True
    if not info:
        already, breakaway = False, spawn()
        deadline = time.time() + 10
        while not info and time.time() < deadline:
            time.sleep(0.1)
            info = health(token)
    if not info:
        return {"ok": False, "error": "The companion did not answer within 10 seconds"}
    return {"ok": True, "pid": info["pid"], "uptime_seconds": info["uptime_seconds"],
            "already_running": already, "breakaway": breakaway, "port": PORT, "token": token}


def main():
    size = struct.unpack("<I", sys.stdin.buffer.read(4))[0]
    message = json.loads(sys.stdin.buffer.read(size))
    try:
        if message.get("cmd") != "start":
            raise ValueError("unknown command")
        reply = start()
    except Exception as e:
        reply = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    data = json.dumps(reply).encode()
    sys.stdout.buffer.write(struct.pack("<I", len(data)) + data)
    sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
