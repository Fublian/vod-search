import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from urllib.parse import urljoin

import httpx
import yt_dlp
from yt_dlp.extractor.twitch import TwitchBaseIE

from .base import Metadata, Quiet, Site, SiteError

VOD = re.compile(r"(?:https?://)?(?:www\.|m\.)?twitch\.tv/(?:videos|[^/?#]+/v(?:ideo)?)/(\d{1,20})(?:[/?#].*)?")


def muted_ranges(playlist: str) -> list:
    """Twitch marks the parts it silenced in the playlist: 12-muted.ts or 12-muted.mp4."""
    ranges, at = [], 0.0
    for length, name in re.findall(r"#EXTINF:([\d.]+)[^\n]*\n(?:#[^\n]*\n)*([^#\s]+)", playlist):
        end = at + float(length)
        if "-muted" in name:
            if ranges and ranges[-1][1] == at:
                ranges[-1] = (ranges[-1][0], end)
            else:
                ranges.append((at, end))
        at = end
    return [(round(a, 1), round(b, 1)) for a, b in ranges]


def playlist_parts(playlist: str, address: str) -> list:
    """(start, seconds, address, address of the header it needs or None) of every piece in the playlist."""
    parts, at, length, header = [], 0.0, 0.0, None
    for line in playlist.splitlines():
        if line.startswith("#EXT-X-MAP:"):
            header = urljoin(address, re.search(r'URI="([^"]+)"', line)[1])
        elif line.startswith("#EXTINF:"):
            length = float(re.match(r"#EXTINF:([\d.]+)", line)[1])
        elif line and not line.startswith("#"):
            parts.append((at, length, urljoin(address, line), header))
            at += length
    return parts


LIVE_VOD = """query($login: String!) { user(login: $login) { stream { id }
  videos(first: 3, type: ARCHIVE, sort: TIME) { edges { node { id status } } } } }"""


class Twitch(Site):
    name = "twitch"

    def valid_id(self, text):
        return re.fullmatch(r"[0-9]{1,20}", text) is not None

    def parse_url(self, text):
        match = VOD.fullmatch(text.strip())
        return match[1] if match else None

    def link(self, video_id, seconds):
        s = int(seconds)
        return f"https://www.twitch.tv/videos/{video_id}?t={s // 3600}h{s // 60 % 60}m{s % 60}s"

    def _extract(self, video_id, download, **options):
        options = {"format": "bestaudio", "noplaylist": True, "quiet": True, "logger": Quiet(), **options}
        try:
            with yt_dlp.YoutubeDL(options) as ydl:
                info = ydl.extract_info(f"https://www.twitch.tv/videos/{video_id}", download=download)
                playlist = None if download else ydl.urlopen(info["url"]).read().decode()
                return info, playlist
        except yt_dlp.utils.YoutubeDLError as e:
            message = re.sub(r"\x1b\[[\d;]*m", "", str(e)).removeprefix("ERROR: ")
            raise SiteError(f"Twitch: {message}") from e

    def get_metadata(self, video_id):
        info, playlist = self._extract(video_id, download=False)
        parts = playlist_parts(playlist, info["url"]) if info.get("is_live") else []
        published = info.get("timestamp")
        return Metadata(
            title=info.get("title") or video_id, channel=info.get("uploader") or "", duration=sum(p[1] for p in parts) or float(info["duration"]), live=bool(info.get("is_live")), parts=parts,
            published_at=datetime.fromtimestamp(published, timezone.utc).isoformat() if published else None,
            muted=muted_ranges(playlist))

    def live_vod(self, login: str) -> tuple[bool, str | None]:
        """Whether this channel is live, and the VOD that is being made of it, if the streamer keeps those."""
        with yt_dlp.YoutubeDL({"quiet": True, "logger": Quiet()}) as ydl:
            headers = {"Client-ID": TwitchBaseIE(ydl)._CLIENT_ID}  # the public one that the website uses
        try:
            answer = httpx.post("https://gql.twitch.tv/gql", timeout=15, headers=headers,
                                json={"query": LIVE_VOD, "variables": {"login": login}}).raise_for_status().json()
            user = answer["data"]["user"] or {}
            videos = [e["node"] for e in (user.get("videos") or {}).get("edges") or []]
        except (httpx.HTTPError, ValueError, LookupError, TypeError, AttributeError):
            raise SiteError("Twitch did not say whether this channel is live. Try again.") from None
        vod = next((v["id"] for v in videos if v["status"] == "RECORDING" and self.valid_id(v["id"])), None)
        return bool(user.get("stream")), vod

    def get_part(self, meta, start, length, folder):
        wanted = [p for p in meta.parts if p[0] + p[1] > start and p[0] < start + length]
        wanted = [p for p in wanted if p[3] == wanted[0][3]]  # the rest needs another header: next time
        if not wanted:
            raise SiteError("Twitch does not have this part of the stream yet")
        folder.mkdir(parents=True, exist_ok=True)

        def fetch(address):
            for attempt in range(4):
                try:
                    return client.get(address).raise_for_status().content
                except httpx.HTTPError:
                    time.sleep(attempt + 0.5)
            raise SiteError("A part of the stream could not be downloaded. Try again.")

        with httpx.Client(timeout=30) as client, ThreadPoolExecutor(8) as pool:
            header = [wanted[0][3]] if wanted[0][3] else []
            pieces = list(pool.map(fetch, header + [p[2] for p in wanted]))
        path = folder / "live-part.mp4"
        path.write_bytes(b"".join(pieces))
        return path, wanted[0][0]

    def get_audio(self, video_id, folder, progress):
        folder.mkdir(parents=True, exist_ok=True)
        for path in folder.glob(f"twitch-{video_id}.*"):
            if path.suffix in {".mp4", ".m4a", ".ts", ".aac"}:  # yt-dlp renames it only when complete
                return path

        def hook(d):
            if d.get("fragment_count"):
                progress(d.get("fragment_index", 0) / d["fragment_count"])

        info, _ = self._extract(
            video_id, download=True, concurrent_fragment_downloads=8, progress_hooks=[hook], noprogress=True,
            outtmpl=str(folder / f"twitch-{video_id}.%(ext)s"),
            # By default yt-dlp skips parts it cannot fetch, and every later timestamp would be wrong.
            skip_unavailable_fragments=False)
        return type(folder)(info["requested_downloads"][0]["filepath"])

    def chat_command(self, video_id, target):
        # As text: for JSON it also fetches a profile of every viewer, which we do not need and takes minutes.
        return ["chatdownload", "--id", video_id, "--output", str(target), "--temp-path", str(target.parent),
                "--collision", "Overwrite"]
