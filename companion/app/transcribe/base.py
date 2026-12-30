from ..db import Segment


class Cancelled(Exception):
    """Stopped on purpose. What is finished stays, so the video can be continued."""


class NoGraphicsCard(RuntimeError):
    """The message is meant for the user."""


class Transcriber:
    name: str

    def transcribe(self, audio) -> list[Segment]:
        """audio is 16 kHz mono float32. Times are relative to its start."""
        raise NotImplementedError

    def close(self):
        """Gives the graphics memory back. May be called from another thread, also during transcribe."""
