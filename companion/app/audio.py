"""Reading audio with ffmpeg."""
import subprocess

import numpy as np

RATE = 16000


def seconds(path) -> float:
    """Length of the audio itself: from the first packet to the last.

    Not the duration in the file: Twitch files can have a clock that starts at, say, 62 s, and that
    duration is then 62 s too long. Not ffprobe with -read_intervals either: on such a file it
    returned nothing about one time in three."""
    import av
    with av.open(str(path)) as file:
        stream = file.streams.audio[0]
        times = [p.pts for p in file.demux(stream) if p.pts is not None]
        if not times:
            raise RuntimeError("The audio file has no sound in it")
        return float((max(times) - min(times)) * stream.time_base)


def decode(path, start, length) -> np.ndarray:
    """One window as 16 kHz mono float32."""
    done = subprocess.run(
        ["ffmpeg", "-v", "error", "-nostdin", "-ss", f"{start:.6f}", "-t", f"{length:.6f}", "-i", str(path),
         "-vn", "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-"], capture_output=True)
    if done.returncode:
        raise RuntimeError(f"ffmpeg could not read the audio: {done.stderr.decode(errors='replace').strip()[-300:]}")
    return np.frombuffer(done.stdout, np.int16).astype(np.float32) / 32768


def quiet_cut(audio, search_seconds=60, frame_seconds=0.3) -> int:
    """Sample index of the quietest moment in the last part, so no sentence is split."""
    size = int(frame_seconds * RATE)
    first = max(0, len(audio) - search_seconds * RATE)
    frames = audio[first:first + (len(audio) - first) // size * size].reshape(-1, size)
    if len(frames) == 0:
        return len(audio)
    return first + int((frames ** 2).mean(axis=1).argmin()) * size + size // 2
