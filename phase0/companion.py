"""Phase 0 stand-in for the companion: one /health endpoint, standard library only."""
import hmac
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PORT = 8765
ORIGIN = "chrome-extension://lgpiifpllnabmjkdhdnneloofpkiccbd"
DATA = Path(__file__).parent / "data"
TOKEN = (DATA / "token.txt").read_text().strip()
STARTED = time.time()
MAX_SECONDS = 30 * 60


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        origin = self.headers.get("Origin")  # Chrome may leave it out; the token is always needed
        sent = self.headers.get("Authorization", "")
        if self.headers.get("Host") != f"127.0.0.1:{PORT}":
            self.reply(403, {"error": "wrong Host"})
        elif origin not in (None, ORIGIN):
            self.reply(403, {"error": "wrong Origin"})
        elif not hmac.compare_digest(sent.encode(), f"Bearer {TOKEN}".encode()):
            self.reply(401, {"error": "wrong token"})
        elif self.path != "/health":
            self.reply(404, {"error": "not found"})
        else:
            self.reply(200, {"ok": True, "pid": os.getpid(),
                             "uptime_seconds": round(time.time() - STARTED), "origin_seen": origin})

    def reply(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format, *args):
        with open(DATA / "companion.log", "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%H:%M:%S')} pid={os.getpid()} {format % args}\n")


class Server(ThreadingHTTPServer):
    # On Windows, address reuse would let a second companion bind the same port.
    allow_reuse_address = False


if __name__ == "__main__":
    server = Server(("127.0.0.1", PORT), Handler)
    timer = threading.Timer(MAX_SECONDS, server.shutdown)
    timer.daemon = True
    timer.start()
    server.serve_forever()
