import io
import json
import re
from datetime import datetime, timezone
from urllib.parse import parse_qs, quote, urlsplit

import av
import httpx
import yt_dlp

from .. import db
from .base import Metadata, Quiet, Recent, Site, SiteError, live_title, fetch, fetch_all, save_part

ID = re.compile(r"[A-Za-z0-9_-]{11}")
AUDIO = {".webm", ".m4a", ".mp4", ".opus", ".ogg", ".mp3"}
LONGEST = 16   # words in a sentence we make from captions without punctuation
GO_BACK = 12 * 3600  # seconds that the player can go back in a live stream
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


def piece_times(piece: bytes) -> tuple[float, float]:
    """When a piece of a live stream starts and ends, on the clock of the stream."""
    with av.open(io.BytesIO(piece)) as file:
        stream = file.streams.audio[0]
        packets = [(p.pts, p.duration or 0) for p in file.demux(stream) if p.pts is not None]
        return (float(min(a for a, _ in packets) * stream.time_base), float(max(a + b for a, b in packets) * stream.time_base))


class YouTube(Site):
    name = "youtube"
    logins = r"@[\w.·-]{1,60}|UC[A-Za-z0-9_-]{22}"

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
        info = self._extract(video_id, live_from_start=True)
        status = info.get("live_status")
        if status in ("is_live", "post_live"):
            return self._live_metadata(video_id, info)
        if not info.get("duration"):
            raise SiteError("YouTube does not say how long this video is, so it cannot be transcribed.")
        published = info.get("timestamp")
        return Metadata(
            title=info.get("title") or video_id, channel=info.get("channel") or info.get("uploader") or "",
            duration=float(info["duration"]),
            published_at=datetime.fromtimestamp(published, timezone.utc).isoformat() if published else None,
            captions=info)

    def _live_metadata(self, video_id, info):
        """The sound of a live stream comes in numbered pieces of a few seconds, from the start of the stream."""
        found = [f for f in info.get("formats") or [] if f.get("is_from_start") or f.get("target_duration")]
        found = [f for f in found if f.get("vcodec") == "none" and f.get("url")]
        if not found:
            raise SiteError("This stream cannot be opened from the start, so it cannot be transcribed while it is live.")
        best = max(found, key=lambda f: f.get("abr") or f.get("tbr") or 0)
        try:
            with self._client(best) as client:
                head = fetch(client, best["url"]).headers
            newest, until = int(head["x-head-seqnum"]), int(head["x-head-time-millis"]) / 1000
        except (SiteError, LookupError, ValueError):
            raise SiteError("YouTube did not say how far this stream is. Try again.") from None
        started = info.get("release_timestamp") or info.get("timestamp")
        return Metadata(
            title=live_title(info.get("title") or video_id), channel=info.get("channel") or info.get("uploader") or "", duration=until,
            published_at=datetime.fromtimestamp(started, timezone.utc).isoformat() if started else None,
            live=True, over=info["live_status"] == "post_live", begins=max(0.0, until - GO_BACK), parts=[best, newest])

    @staticmethod
    def _client(source):
        return httpx.Client(timeout=30, follow_redirects=True, headers=source.get("http_headers") or {})

    def get_part(self, meta, start, length, folder):
        """Pieces are not exactly as long as YouTube says, so we look at the times inside them."""
        source, newest = meta.parts
        size = source.get("target_duration") or 5

        def address(number):
            return f"{source['url']}&sq={number}"

        with self._client(source) as client:
            number, tried = max(0, newest - int((meta.duration - start) / size)), {}
            while number not in tried and len(tried) < 40:
                tried[number] = begins, ends = piece_times(fetch(client, address(number)).content)
                if begins <= start < ends:
                    break
                step = 1 + int((start - ends) / size) if start >= ends else -1 - int((begins - start) / size)
                number = min(newest, max(0, number + step))
            else:  # nothing at this moment, so the first piece after it
                later = [n for n, (begins, _) in tried.items() if begins > start]
                if not later:
                    raise SiteError("YouTube does not have this part of the stream yet")
                number = min(later)
            pieces = fetch_all(client, [address(n) for n in range(number, min(newest, number + int(length / size) + 1) + 1)])
        begins, until = piece_times(pieces[0])
        whole = 1
        for piece in pieces[1:]:  # stop where time is missing, or everything after it would be too early
            a, b = piece_times(piece)
            if abs(a - until) > 0.3:
                break
            until = b
            whole += 1
        return save_part(folder, pieces[:whole]), begins

    def recent(self, login):
        """Both its videos and its finished streams. YouTube only gives rough dates here, about a day off."""
        base = f"https://www.youtube.com/{'channel/' if login.startswith('UC') else ''}{quote(login)}"
        options = {"quiet": True, "logger": Quiet(), "extract_flat": True, "playlist_items": "1-15",
                   "extractor_args": {"youtubetab": {"approximate_date": [""]}}}
        name, found, problems = "", {}, []
        for tab in ("videos", "streams"):
            try:
                with yt_dlp.YoutubeDL(options) as ydl:
                    info = ydl.extract_info(f"{base}/{tab}", download=False)
            except yt_dlp.utils.YoutubeDLError as e:
                problems.append(str(e))
                continue
            name = name or info.get("channel") or info.get("uploader") or ""
            for v in info.get("entries") or []:
                if (v and self.valid_id(v.get("id") or "") and v.get("timestamp") and v.get("duration")
                        and v.get("live_status") in (None, "was_live", "not_live") and v.get("availability") in (None, "public")):
                    found[v["id"]] = Recent(v["id"], v.get("title") or v["id"], v["timestamp"], v["duration"])
        if len(problems) == 2:  # a channel without streams or without videos misses one of the two
            if any("404" in p for p in problems):
                return None
            if not all("does not have a" in p for p in problems):
                raise SiteError("YouTube did not answer. It is tried again later.")
        return name or login, list(found.values())

    def chat_command(self, video_id, target):
        """Only of streams that are over: the chat of a live stream would run until it ends. Other videos have none."""
        return ["--ignore-config", "--quiet", "--no-playlist", "--skip-download", "--match-filters", "live_status=was_live",
                "--write-subs", "--sub-langs", "live_chat", "--output", str(target).replace("%", "%%"),
                f"https://www.youtube.com/watch?v={video_id}"]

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
