"""Runs Whisper in a process of its own.

Unloading the model inside a running program leaves about 140 MB of graphics memory in use. When the
process ends, Windows takes everything back. It can also be stopped at any moment.

Messages: 4 bytes length and JSON; a request is followed by the audio as float32."""
import dataclasses
import json
import os
import struct
import subprocess
import sys

import numpy as np

from .. import config, db
from .base import Cancelled, NoGraphicsCard, Transcriber


def _send(pipe, message, extra=b""):
    data = json.dumps(message).encode()
    pipe.write(struct.pack("<I", len(data)) + data + extra)
    pipe.flush()


def _receive(pipe):
    head = pipe.read(4)
    return json.loads(pipe.read(struct.unpack("<I", head)[0])) if len(head) == 4 else None


class WorkerTranscriber(Transcriber):
    name = "whisper:turbo"

    def __init__(self, settings):
        self.settings = settings
        self.closed = False
        self.pid = None  # of the process that uses the graphics card, known once it runs
        self.process = subprocess.Popen(
            [sys.executable, "-m", "app.transcribe.worker"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)

    def transcribe(self, audio):
        try:
            if self.pid is None:
                self.pid = _receive(self.process.stdout)["pid"]
            _send(self.process.stdin, {"settings": dataclasses.asdict(self.settings), "samples": len(audio)},
                  audio.tobytes())
            reply = _receive(self.process.stdout)
        except (OSError, ValueError, TypeError, struct.error):
            reply = None
        if self.closed:
            raise Cancelled
        if reply is None:
            raise RuntimeError("The transcriber stopped unexpectedly. Try again.")
        if "error" in reply:
            raise RuntimeError(reply["error"])
        return [db.Segment(s["start"], s["end"], s["text"], s["words"]) for s in reply["segments"]]

    def close(self):
        self.closed = True
        # The venv's python.exe is only a starter; Windows ends the real one along with it.
        self.process.kill()
        self.process.wait(10)


def main():
    # Libraries may print; only replies may go to the real stdout.
    replies = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    requests = sys.stdin.buffer
    _send(replies, {"pid": os.getpid()})  # the venv's python.exe is only a starter with another number
    transcriber = None
    while (request := _receive(requests)) is not None:
        audio = np.frombuffer(requests.read(request["samples"] * 4), np.float32)
        try:
            settings = config.Settings(**request["settings"])
            if transcriber is None:
                from .faster_whisper import FasterWhisper
                transcriber = FasterWhisper(settings)
            transcriber.settings = settings
            segments = [{"start": s.start, "end": s.end, "text": s.text, "words": s.words}
                        for s in transcriber.transcribe(audio)]
            _send(replies, {"segments": segments})
        except Exception as e:
            _send(replies, {"error": str(e) if isinstance(e, NoGraphicsCard) else f"{type(e).__name__}: {e}"})


if __name__ == "__main__":
    main()
