import re
from datetime import datetime, timezone

import yt_dlp

from .base import Metadata, Site, SiteError

VOD = re.compile(r"(?:https?://)?(?:www\.|m\.)?twitch\.tv/(?:videos|[^/?#]+/v(?:ideo)?)/(\d{1,20})(?:[/?#].*)?")


class _Quiet:
    def debug(self, message): pass
    info = warning = error = debug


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
        options = {"format": "bestaudio", "noplaylist": True, "quiet": True, "logger": _Quiet(), **options}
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
        if info.get("is_live"):
            raise SiteError("This stream is still live. Try again when it has ended.")
        published = info.get("timestamp")
        return Metadata(
            title=info.get("title") or video_id, channel=info.get("uploader") or "", duration=float(info["duration"]),
            published_at=datetime.fromtimestamp(published, timezone.utc).isoformat() if published else None,
            muted=muted_ranges(playlist))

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
