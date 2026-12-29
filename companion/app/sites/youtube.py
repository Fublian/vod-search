import json
import re
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit

import yt_dlp

from .. import db
from .base import Metadata, Quiet, Site, SiteError

ID = re.compile(r"[A-Za-z0-9_-]{11}")
AUDIO = {".webm", ".m4a", ".mp4", ".opus", ".ogg", ".mp3"}
LONGEST = 16   # words in a sentence we make from captions without punctuation
PAUSE = 1.2    # seconds of silence that end a sentence


def read_captions(data: dict) -> list[db.Segment]:
    """Sentences from YouTube's json3 captions. Automatic ones have a time for each word, others for each line."""
    words = []  # [start, end, word]
    for event in data.get("events", []):
        parts = [p for p in event.get("segs") or [] if p.get("utf8", "").strip()]
        if not parts:
            continue
        start = event.get("tStartMs", 0) / 1000
        end = start + event.get("dDurationMs", 0) / 1000
        text = "".join(p["utf8"] for p in parts)
        if len(parts) > 1 or "tOffsetMs" in parts[0]:
            timed = [(start + p.get("tOffsetMs", 0) / 1000, w) for p in parts for w in p["utf8"].split()]
        else:  # spread the words over the time the line is shown
            plain = text.split()
            timed = [(start + (end - start) * i / len(plain), w) for i, w in enumerate(plain)]
        if words:  # lines stay on the screen after the next one starts
            words[-1][1] = min(words[-1][1], max(words[-1][0], timed[0][0]))
        for i, (at, word) in enumerate(timed):
            until = timed[i + 1][0] if i + 1 < len(timed) else end
            words.append([round(at, 2), round(max(at, min(until, at + 2)), 2), word])

    segments, part = [], []

    def close():
        if part:
            timed = [(a, b, w if i == 0 else " " + w) for i, (a, b, w) in enumerate(part)]
            segments.append(db.Segment(part[0][0], part[-1][1], "".join(w for _, _, w in timed), timed))
            part.clear()

    in_brackets = False
    for a, b, word in words:
        if word.startswith("[") or in_brackets:  # [Music], [ __ ]
            in_brackets = "]" not in word
            continue
        word = word.removeprefix(">>").removeprefix("&gt;&gt;")
        if not word:
            close()  # another speaker
            continue
        if part and (a - part[-1][1] > PAUSE or len(part) >= LONGEST or part[-1][2][-1] in ".?!" and len(part) >= 4):
            close()
        part.append((a, b, word))
    close()
    return segments


class YouTube(Site):
    name = "youtube"

    def valid_id(self, text):
        return ID.fullmatch(text) is not None

    def parse_url(self, text):
        text = text.strip()
        try:
            url = urlsplit(text if "://" in text else "https://" + text)
        except ValueError:
            return None
        host = (url.hostname or "").removeprefix("www.").removeprefix("m.")
        path = (url.path or "/").split("/")
        found = None
        if host == "youtu.be":
            found = path[1]
        elif host == "youtube.com" and url.path == "/watch":
            found = parse_qs(url.query).get("v", [""])[0]
        elif host == "youtube.com" and len(path) > 2 and path[1] in ("live", "shorts", "embed"):
            found = path[2]
        return found if found and self.valid_id(found) else None

    def link(self, video_id, seconds):
        return f"https://www.youtube.com/watch?v={video_id}&t={int(seconds)}s"

    def _extract(self, video_id, download=False, **options):
        options = {"format": "bestaudio", "noplaylist": True, "quiet": True, "logger": Quiet(), **options}
        try:
            with yt_dlp.YoutubeDL(options) as ydl:
                return ydl.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=download)
        except yt_dlp.utils.YoutubeDLError as e:
            message = re.sub(r"\x1b\[[\d;]*m", "", str(e)).removeprefix("ERROR: ")
            raise SiteError(f"YouTube: {message[:300]}") from e

    def get_metadata(self, video_id):
        info = self._extract(video_id)
        if info.get("live_status") in ("is_live", "is_upcoming", "post_live") or not info.get("duration"):
            raise SiteError("This stream is live or still being processed by YouTube. Try again later.")
        published = info.get("timestamp")
        return Metadata(
            title=info.get("title") or video_id, channel=info.get("channel") or info.get("uploader") or "",
            duration=float(info["duration"]),
            published_at=datetime.fromtimestamp(published, timezone.utc).isoformat() if published else None,
            captions=info)

    def get_transcript(self, meta, language):
        """Captions the maker wrote are best. Automatic ones only in the language that is spoken: the rest are translations."""
        info = meta.captions or {}
        spoken = (info.get("language") or "").split("-")[0]
        if language != "auto" and spoken not in ("", language):
            return None
        wanted = spoken or (language if language != "auto" else "")
        choices = [("youtube:captions", tracks) for name, tracks in (info.get("subtitles") or {}).items()
                   if wanted and re.fullmatch(rf"{re.escape(wanted)}(-[A-Z]{{2}})?", name)]
        automatic = info.get("automatic_captions") or {}
        choices += [("youtube:auto", tracks) for name, tracks in automatic.items() if name.endswith("-orig")]
        for source, tracks in choices:
            url = next((t["url"] for t in tracks if t.get("ext") == "json3" and t.get("url")), None)
            if not url:
                continue
            try:
                with yt_dlp.YoutubeDL({"quiet": True, "logger": Quiet()}) as ydl:
                    segments = read_captions(json.loads(ydl.urlopen(url).read() or b"{}"))
            except (yt_dlp.utils.YoutubeDLError, OSError, ValueError):
                continue
            # YouTube sometimes answers with nothing. That is a failure, not a video without speech.
            if segments and segments[-1].end > min(60, meta.duration / 4):
                return source, segments
        return None

    def get_audio(self, video_id, folder, progress):
        folder.mkdir(parents=True, exist_ok=True)
        for path in folder.glob(f"youtube-{video_id}.*"):
            if path.suffix in AUDIO:  # yt-dlp renames it only when complete
                return path

        def hook(d):
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            if total:
                progress(min(1, d.get("downloaded_bytes", 0) / total))

        info = self._extract(video_id, download=True, progress_hooks=[hook], noprogress=True,
                             outtmpl=str(folder / f"youtube-{video_id}.%(ext)s"), concurrent_fragment_downloads=4,
                             skip_unavailable_fragments=False)
        return type(folder)(info["requested_downloads"][0]["filepath"])
