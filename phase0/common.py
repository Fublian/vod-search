"""Shared by timing.py and bench.py. Import before faster_whisper."""
import os
import subprocess
import sys
from pathlib import Path

os.environ["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"
DATA = Path(__file__).parent / "data"
DATA.mkdir(exist_ok=True)
AUDIO_TYPES = {".mp4", ".m4a", ".ts", ".aac", ".wav"}

# ctranslate2 looks for the CUDA libraries on PATH.
_nvidia = Path(sys.prefix) / "Lib" / "site-packages" / "nvidia"
os.environ["PATH"] = os.pathsep.join([*map(str, _nvidia.glob("*/bin")), os.environ["PATH"]])


def clock(seconds):
    t = round(seconds, 1)
    return f"{int(t // 3600)}:{int(t // 60 % 60):02}:{t % 60:04.1f}"


def decode(path, start, length):
    """One window as 16 kHz mono float32, the same way the real pipeline will do it."""
    import numpy as np
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-ss", str(start), "-t", str(length), "-i", str(path),
         "-vn", "-ac", "1", "-ar", "16000", "-f", "s16le", "-"],
        check=True, stdout=subprocess.PIPE).stdout
    return np.frombuffer(raw, np.int16).astype(np.float32) / 32768


def media_seconds(path):
    """Length of the audio itself. Twitch files can have a clock that starts at, say, 62 s, and
    ffprobe's own duration then comes out 62 s too long. Measure first to last packet instead."""
    times = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "packet=pts_time",
         "-of", "csv=p=0", str(path)],
        check=True, capture_output=True, text=True).stdout.replace(",", " ").split()
    times = [float(t) for t in times if t != "N/A"]
    return max(times) - min(times)


def load_pipeline():
    from faster_whisper import BatchedInferencePipeline, WhisperModel
    return BatchedInferencePipeline(model=WhisperModel("turbo", device="cuda", compute_type="float16"))


def transcribe(pipe, audio, batch_size):
    segments, _ = pipe.transcribe(audio, batch_size=batch_size, language="en",
                                  without_timestamps=False, condition_on_previous_text=False)
    return list(segments)
