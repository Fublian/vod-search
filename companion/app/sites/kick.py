import json
import re
from datetime import datetime, timezone

import yt_dlp
from yt_dlp.networking import Request
from yt_dlp.networking.impersonate import ImpersonateTarget

from . import hls
from .base import Metadata, Quiet, Site, SiteError

UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
ID = re.compile(rf"([a-z0-9_-]{{1,40}})\.({UUID})")
VOD = re.compile(rf"(?:https?://)?(?:www\.)?kick\.com/([a-z0-9_-]{{1,40}})/videos/({UUID})(?:[/?#].*)?")


class Kick(Site):
    """The ID is channel.uuid, because the address of a video needs both."""
    name = "kick"

    def valid_id(self, text):
        return ID.fullmatch(text) is not None

    def parse_url(self, text):
        match = VOD.fullmatch(text.strip().lower())
        return f"{match[1]}.{match[2]}" if match else None

    def link(self, video_id, seconds):
        channel, uuid = ID.fullmatch(video_id).groups()
        return f"https://kick.com/{channel}/videos/{uuid}?t={int(seconds)}"

    def get_metadata(self, video_id):
        # There is no sound without picture, so take the smallest picture.
        options = {"format": "bestaudio/worst", "noplaylist": True, "quiet": True, "logger": Quiet()}
        try:
            with yt_dlp.YoutubeDL(options) as ydl:
                info = ydl.extract_info(self.link(video_id, 0).partition("?")[0], download=False)
                playlist = ydl.urlopen(info["url"]).read().decode()
        except yt_dlp.utils.YoutubeDLError as e:
            message = re.sub(r"\x1b\[[\d;]*m", "", str(e)).removeprefix("ERROR: ")
            raise SiteError(f"Kick: {message[:300]}") from e
        parts = hls.playlist_parts(playlist, info["url"])
        if not parts:
            raise SiteError("Kick has no sound for this video (yet). Try again in a minute.")
        published = info.get("timestamp")
        return Metadata(
            title=info.get("title") or video_id, channel=info.get("channel") or ID.fullmatch(video_id)[1],
            duration=sum(p[1] for p in parts), live=bool(info.get("is_live")), parts=parts,
            published_at=datetime.fromtimestamp(published, timezone.utc).isoformat() if published else None)

    def get_part(self, meta, start, length, folder):
        return hls.get_part(meta, start, length, folder)

    @staticmethod
    def _ask(path):
        """None if there is no such channel."""
        request = Request(f"https://kick.com/api/v2/channels/{path}", headers={"Accept": "application/json"},
                          extensions={"impersonate": ImpersonateTarget("chrome")})  # as yt-dlp does for Kick
        with yt_dlp.YoutubeDL({"quiet": True, "logger": Quiet()}) as ydl:
            try:
                return json.loads(ydl.urlopen(request).read())
            except yt_dlp.networking.exceptions.HTTPError as e:
                if e.status == 404:
                    return None
                raise

    def live_vod(self, login):
        try:
            videos = self._ask(f"{login}/videos") or []
            for v in videos:
                video = v.get("video") or {}
                found = f"{login}.{video.get('uuid')}"
                if v.get("is_live") and not video.get("is_private") and self.valid_id(found):
                    return True, found
            return bool((self._ask(login) or {}).get("livestream")), None
        except (yt_dlp.utils.YoutubeDLError, yt_dlp.networking.exceptions.RequestError, ValueError, AttributeError):
            raise SiteError("Kick did not say whether this channel is live. Try again.") from None
