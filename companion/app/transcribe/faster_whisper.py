import os
import sys
from pathlib import Path

from ..db import Segment
from .base import NoGraphicsCard, Transcriber

PAUSE = 1.5  # a longer pause between two words starts a new segment


def split_at_pauses(words) -> list[Segment]:
    """Whisper can put a 20 s stretch with long pauses in one segment. Quotes read better without."""
    groups = []
    for word in words:
        if groups and word[0] - groups[-1][-1][1] <= PAUSE:
            groups[-1].append(word)
        else:
            groups.append([word])
    segments = []
    for group in groups:
        group = [(group[0][0], group[0][1], group[0][2].lstrip()), *group[1:]]
        text = "".join(w[2] for w in group)
        if text.strip():
            segments.append(Segment(group[0][0], group[-1][1], text, group))
    return segments


class FasterWhisper(Transcriber):
    def __init__(self, settings, model="turbo"):
        # ctranslate2 looks for the CUDA libraries on PATH.
        nvidia = Path(sys.prefix) / "Lib" / "site-packages" / "nvidia"
        os.environ["PATH"] = os.pathsep.join([*map(str, nvidia.glob("*/bin")), os.environ["PATH"]])
        import ctranslate2
        if not ctranslate2.get_cuda_device_count():
            raise NoGraphicsCard("Transcribing needs an NVIDIA graphics card, and none was found. If this PC has one, update its driver. "
                                 "YouTube videos with captions work without.")
        from faster_whisper import BatchedInferencePipeline, WhisperModel
        self.name = f"whisper:{model}"
        self.settings = settings
        self.pipe = BatchedInferencePipeline(WhisperModel(model, device="cuda", compute_type="float16"))

    def transcribe(self, audio):
        # No hotwords: with the channel name as a hint, one VOD lost 80% of its speech without any error.
        found, _ = self.pipe.transcribe(
            audio, batch_size=self.settings.batch_size,
            language=None if self.settings.language == "auto" else self.settings.language,
            without_timestamps=False, word_timestamps=self.settings.word_timestamps,
            condition_on_previous_text=False)
        segments = []
        for s in found:
            if s.words:
                segments += split_at_pauses(
                    [(round(float(w.start), 2), round(float(w.end), 2), w.word) for w in s.words])
            elif s.text.strip():
                segments.append(Segment(round(float(s.start), 2), round(float(s.end), 2), s.text.strip()))
        return segments
