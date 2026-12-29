"""Test 4: do transcript times match the player?   timing.py <twitch vod link>"""
import os
import re
import subprocess
import sys
import time

from common import AUDIO_TYPES, DATA, clock, decode, load_pipeline, media_seconds, transcribe

VOD = re.compile(r"(?:https?://)?(?:www\.|m\.)?twitch\.tv/(?:videos|[^/]+/v(?:ideo)?)/(\d+)(?:[/?#].*)?")


def download(vod_id):
    """Returns (audio path, length according to Twitch or None if already downloaded)."""
    for path in DATA.glob(f"{vod_id}.*"):
        if path.suffix in AUDIO_TYPES:
            print(f"Using {path.name}, already downloaded")
            return path, None
    import yt_dlp
    options = {"format": "bestaudio", "concurrent_fragment_downloads": 8, "noplaylist": True,
               "outtmpl": str(DATA / "%(id)s.%(ext)s"), "quiet": True, "progress": True}
    started = time.time()
    with yt_dlp.YoutubeDL(options) as ydl:
        info = ydl.extract_info(f"https://www.twitch.tv/videos/{vod_id}")
    path = info["requested_downloads"][0]["filepath"]
    final = DATA / f"{vod_id}{path[path.rindex('.'):]}"  # yt-dlp's Twitch IDs start with "v"
    if str(final) != path:
        os.replace(path, final)
    print(f"\nDownloaded in {time.time() - started:.0f} s")
    return final, info.get("duration")


def longest_silence(path, total):
    """End of the longest silent part of 20 s or more, away from the edges. Usually a muted section."""
    log = subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-vn", "-ac", "1", "-ar", "8000",
         "-af", "silencedetect=noise=-60dB:d=20", "-f", "null", "-"],
        check=True, capture_output=True, text=True, errors="replace").stderr
    found = [(float(length), float(end)) for end, length in
             re.findall(r"silence_end: ([\d.]+) \| silence_duration: ([\d.]+)", log)]
    return max((s for s in found if s[1] < total - 120), default=None)


def phrases(pipe, path, start, total):
    """Up to 3 clear phrases near start. Moves on 2 minutes at a time if nobody is talking."""
    for attempt in range(6):
        at = start + attempt * 120
        if at + 60 > total:
            break
        found = [s for s in transcribe(pipe, decode(path, at, 60), 8) if len(s.text.split()) >= 5]
        # The first phrase may be cut off by the start of the window, so its time means little.
        found = [s for s in found if s.start >= 1] or found
        if found:
            picks = found[:: max(1, len(found) // 3)][:3]
            return [(at + s.start, " ".join(s.text.split()[:14])) for s in picks]
    return []


def main():
    match = VOD.fullmatch(sys.argv[1].strip()) if len(sys.argv) == 2 else None
    if not match:
        sys.exit("Usage: timing.py https://www.twitch.tv/videos/1234567890")
    path, expected = download(match[1])
    total = media_seconds(path)
    print(f"Audio length:  {clock(total)}")
    if expected:
        print(f"Twitch says:   {clock(expected)}  (difference {total - expected:+.1f} s)")

    print("Looking for muted parts...")
    silence = longest_silence(path, total)
    places = [("START", min(300, total * 0.1)), ("MIDDLE", total / 2), ("END", max(0, total - 900))]
    if silence:
        print(f"Longest silence: {silence[0]:.0f} s, ending at {clock(silence[1])}")
        places.append(("AFTER SILENCE", silence[1]))
    else:
        print("No silence of 20 s or more found")

    pipe = load_pipeline()
    for name, start in places:
        print(f"\n{name}")
        for at, text in phrases(pipe, path, start, total) or [(None, "(no speech found here)")]:
            print(f"  {clock(at) if at is not None else '-':>10}  {text}")


if __name__ == "__main__":
    main()
