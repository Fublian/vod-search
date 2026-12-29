from ..db import Segment


class Transcriber:
    name: str

    def transcribe(self, audio) -> list[Segment]:
        """audio is 16 kHz mono float32. Times are relative to its start."""
        raise NotImplementedError
