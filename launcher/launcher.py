"""Chrome starts this for every message. It reads one, replies and exits. Standard library only.

{"cmd": "start"}                                 start the companion if needed, or again if its code has changed;
                                                 reply with port and token
{"cmd": "status", "videos": [{"site", "id"}]}    how these videos are doing; never starts anything

Only the reply may go to stdout, or Chrome drops the connection."""
import json
import os
import secrets
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote

PORT = 8765
ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("VOD_SEARCH_DATA") or Path(os.environ["LOCALAPPDATA"]) / "vod-search")


def get_token():
    DATA.mkdir(parents=True, exist_ok=True)
    path = DATA / "token.txt"
    try:
        with open(path, "x") as f:
            f.write(secrets.token_urlsafe(32))
    except FileExistsError:
        pass
    return path.read_text().strip()


def newest_code():
    """The same as in server.py: changes when the program is updated."""
    return max(p.stat().st_mtime_ns for p in (ROOT / "companion" / "app").rglob("*.py"))


def get(path, token, method="GET"):
    """The companion's answer, or None if it is not running."""
    request = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", method=method,
                                     headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(request, timeout=2) as r:
            return json.load(r)
    except (urllib.error.HTTPError, json.JSONDecodeError):
        raise RuntimeError(f"Another program is using port {PORT}") from None
    except OSError:
        return None


def spawn():
    # Not pythonw.exe with DETACHED_PROCESS: in Python 3.13.0 the venv's pythonw.exe starts the
    # console python.exe, which then opens a terminal window. A hidden console avoids that.
    hidden = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    options = dict(cwd=ROOT / "companion", close_fds=True, stdin=subprocess.DEVNULL,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    command = [str(ROOT / ".venv" / "Scripts" / "python.exe"), "-m", "app.server"]
    try:  # leave Chrome's job object, or Chrome would stop the companion too
        subprocess.Popen(command, creationflags=hidden | subprocess.CREATE_BREAKAWAY_FROM_JOB, **options)
    except PermissionError:
        subprocess.Popen(command, creationflags=hidden, **options)


def start():
    token = get_token()
    health = get("/health", token)
    if health and health.get("app") == "vod-search" and health.get("code") != newest_code():
        get("/v1/stop", token, "POST")  # it still runs the old code; what it was transcribing continues afterwards
        deadline = time.time() + 20
        while health and time.time() < deadline:
            time.sleep(0.2)
            health = get("/health", token)
        if health:
            raise RuntimeError("VOD Search was updated, but the old background program does not close. "
                               "Press Close it now in Settings, or restart the PC.")
    if not health:
        spawn()  # two at once do no harm: the second cannot open the port and stops
        deadline = time.time() + 20
        while not health and time.time() < deadline:
            time.sleep(0.2)
            health = get("/health", token)
    if not health:
        raise RuntimeError(f"The companion did not start. See {DATA / 'companion.log'}")
    return {"port": PORT, "token": token, "version": health["version"]}


def status(videos):
    token = get_token()
    if not get("/health", token):
        return {"running": False, "videos": []}
    return {"running": True, "videos": [
        get(f"/v1/videos/{quote(str(v['site']), safe='')}/{quote(str(v['id']), safe='')}", token)
        for v in videos[:20]]}


def main():
    size = struct.unpack("<I", sys.stdin.buffer.read(4))[0]
    message = json.loads(sys.stdin.buffer.read(size))
    try:
        if message.get("cmd") == "start":
            reply = {"ok": True, **start()}
        elif message.get("cmd") == "status":
            reply = {"ok": True, **status(message["videos"])}
        else:
            raise ValueError("unknown command")
    except Exception as e:
        reply = {"ok": False, "error": str(e) or type(e).__name__}
    data = json.dumps(reply).encode()
    sys.stdout.buffer.write(struct.pack("<I", len(data)) + data)
    sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
