import re
from datetime import datetime, timezone

import httpx
import yt_dlp
from yt_dlp.extractor.twitch import TwitchBaseIE

from . import hls
from .base import Metadata, Quiet, Recent, Site, SiteError, live_title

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


LIVE_VOD = """query($login: String!) { user(login: $login) { stream { id }
  videos(first: 3, type: ARCHIVE, sort: TIME) { edges { node { id status } } } } }"""


RECENT = """query($login: String!) { user(login: $login) { displayName
  videos(first: 15, type: ARCHIVE, sort: TIME) { edges { node { id status title lengthSeconds publishedAt } } } } }"""


class Twitch(Site):
    name = "twitch"
    logins = r"[a-z0-9_]{1,25}"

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
        parts = hls.playlist_parts(playlist, info["url"]) if info.get("is_live") else []
        published = info.get("timestamp")
        return Metadata(
            title=live_title(info.get("title") or video_id) if info.get("is_live") else info.get("title") or video_id, channel=info.get("uploader") or "", duration=sum(p[1] for p in parts) or float(info["duration"]), live=bool(info.get("is_live")), parts=parts,
            published_at=datetime.fromtimestamp(published, timezone.utc).isoformat() if published else None,
            muted=muted_ranges(playlist))

    @staticmethod
    def _ask(query, login):
        """What Twitch says about this user, or None if there is no such user."""
        with yt_dlp.YoutubeDL({"quiet": True, "logger": Quiet()}) as ydl:
            headers = {"Client-ID": TwitchBaseIE(ydl)._CLIENT_ID}  # the public one that the website uses
        answer = httpx.post("https://gql.twitch.tv/gql", timeout=15, headers=headers,
                            json={"query": query, "variables": {"login": login}}).raise_for_status().json()
        return answer["data"]["user"]

    def recent(self, login):
        try:
            user = self._ask(RECENT, login)
            if user is None:
                return None
            videos = [e["node"] for e in (user.get("videos") or {}).get("edges") or []]
            return user["displayName"], [
                Recent(v["id"], v["title"] or v["id"], datetime.fromisoformat(v["publishedAt"]).timestamp(), v["lengthSeconds"])
                for v in videos if v["status"] == "RECORDED" and self.valid_id(v["id"])]
        except (httpx.HTTPError, ValueError, LookupError, TypeError, AttributeError):
            raise SiteError("Twitch did not answer. It is tried again later.") from None

    def live_vod(self, login):
        try:
            user = self._ask(LIVE_VOD, login) or {}
            videos = [e["node"] for e in (user.get("videos") or {}).get("edges") or []]
        except (httpx.HTTPError, ValueError, LookupError, TypeError, AttributeError):
            raise SiteError("Twitch did not say whether this channel is live. Try again.") from None
        vod = next((v["id"] for v in videos if v["status"] == "RECORDING" and self.valid_id(v["id"])), None)
        return bool(user.get("stream")), vod

    def get_part(self, meta, start, length, folder):
        return hls.get_part(meta, start, length, folder)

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
