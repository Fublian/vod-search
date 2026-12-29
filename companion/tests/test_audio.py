import wave
import subprocess

import numpy as np
import pytest

from app import audio


@pytest.fixture(params=["0", "62"])
def tone(tmp_path, request):
    """20 s of tone, 5 s of silence, 5 s of tone. One file has a clock that starts at 62 s, like Twitch."""
    path = tmp_path / "a.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                    "aevalsrc='if(between(t,20,25),0,0.5*sin(2000*t))':d=30:s=48000", "-c:a", "aac",
                    "-output_ts_offset", request.param, "-movflags", "frag_keyframe+empty_moov", str(path)],
                   check=True)
    return path


def test_length_and_positions(tone):
    assert audio.seconds(tone) == pytest.approx(30, abs=0.1)
    sound = audio.decode(tone, 15, 10)
    assert len(sound) == 10 * audio.RATE
    loud = np.abs(sound) > 0.05
    assert np.flatnonzero(loud)[-1] / audio.RATE == pytest.approx(5, abs=0.1)


def test_decode_from_a_tiny_fraction(tmp_path):
    """Python writes 0.0000099 as 9.9e-06, which ffmpeg does not understand."""
    path = tmp_path / "tone.wav"
    with wave.open(str(path), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(audio.RATE)
        f.writeframes(b"\1\0" * audio.RATE * 3)
    assert len(audio.decode(path, 9.920629963744432e-06, 2)) == 2 * audio.RATE
    assert len(audio.decode(path, 1, 0.5)) == audio.RATE // 2
