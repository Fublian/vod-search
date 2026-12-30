import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import yt_dlp
from yt_dlp.networking import Request
from yt_dlp.networking.impersonate import ImpersonateTarget

from . import hls
from .base import Metadata, Quiet, Recent, Site, SiteError, live_title

UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
ID = re.compile(rf"([a-z0-9_-]{{1,40}})\.({UUID})")
VOD = re.compile(rf"(?:https?://)?(?:www\.)?kick\.com/([a-z0-9_-]{{1,40}})/videos/({UUID})(?:[/?#].*)?")


def ask(ydl, address):
    return json.loads(ydl.urlopen(Request(address, headers={"Accept": "application/json"}, extensions={
        "impersonate": ImpersonateTarget("chrome")})).read())  # as yt-dlp does for Kick


def clock_time(text) -> float:
    """Kick writes 2026-12-27 18:51:40 and means UTC."""
    return datetime.fromisoformat(text.replace(" ", "T")).replace(tzinfo=timezone.utc).timestamp()


CHAT_PAGE = 5      # seconds. Kick gives the chat in blocks of 5 seconds, with at most 25 messages of each
CHAT_REQUESTS = 2400  # at most. In a long video blocks are skipped evenly: enough for a hint
CHAT_AT_ONCE = 8


class Kick(Site):
    """The ID is channel.uuid, because the address of a video needs both."""
    name = "kick"
    logins = r"[a-z0-9_-]{1,40}"
    own_chat = True

    def valid_id(self, text):
        return ID.fullmatch(text) is not None

    def parse_url(self, text):
        match = VOD.fullmatch(text.strip().lower())
        return f"{match[1]}.{match[2]}" if match else None

    def link(self, video_id, seconds):
        channel, uuid = ID.fullmatch(video_id).groups()
        return f"https://kick.com/{channel}/videos/{uuid}?t={int(seconds)}"

    def _open(self, video_id):
        """What yt-dlp knows about a video, and its playlist."""
        # There is no sound without picture, so take the smallest picture.
        options = {"format": "bestaudio/worst", "noplaylist": True, "quiet": True, "logger": Quiet()}
        try:
            with yt_dlp.YoutubeDL(options) as ydl:
                info = ydl.extract_info(self.link(video_id, 0).partition("?")[0], download=False)
                return info, ydl.urlopen(info["url"]).read().decode()
        except yt_dlp.utils.YoutubeDLError as e:
            message = re.sub(r"\x1b\[[\d;]*m", "", str(e)).removeprefix("ERROR: ")
            raise SiteError(f"Kick: {message[:300]}") from e

    def get_metadata(self, video_id):
        info, playlist = self._open(video_id)
        parts = hls.playlist_parts(playlist, info["url"])
        if not parts:
            raise SiteError("Kick has no sound for this video (yet). Try again in a minute.")
        published = info.get("timestamp")
        return Metadata(
            title=live_title(info.get("title") or video_id) if info.get("is_live") else info.get("title") or video_id, channel=info.get("channel") or ID.fullmatch(video_id)[1],
            duration=sum(p[1] for p in parts), live=bool(info.get("is_live")), parts=parts,
            published_at=datetime.fromtimestamp(published, timezone.utc).isoformat() if published else None)

    def get_part(self, meta, start, length, folder):
        return hls.get_part(meta, start, length, folder)

    @staticmethod
    def _ask(path):
        """None if there is no such channel."""
        with yt_dlp.YoutubeDL({"quiet": True, "logger": Quiet()}) as ydl:
            try:
                return ask(ydl, f"https://kick.com/api/v2/channels/{path}")
            except yt_dlp.networking.exceptions.HTTPError as e:
                if e.status == 404:
                    return None
                raise

    def recent(self, login):
        try:
            channel = self._ask(login)
            if channel is None:
                return None
            found = []
            for v in self._ask(f"{login}/videos") or []:
                video = v.get("video") or {}
                key = f"{login}.{video.get('uuid')}"
                if not v.get("is_live") and not video.get("is_private") and self.valid_id(key):
                    found.append(Recent(key, v.get("session_title") or key, clock_time(v["start_time"]), v["duration"] / 1000))
            return channel["user"]["username"], found
        except (yt_dlp.utils.YoutubeDLError, yt_dlp.networking.exceptions.RequestError, ValueError, LookupError, TypeError, AttributeError):
            raise SiteError("Kick did not answer. It is tried again later.") from None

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

    def get_chat(self, video_id, progress, stopped):
        own = threading.local()  # a connection for each thread

        def get(address):
            if not hasattr(own, "ydl"):
                own.ydl = yt_dlp.YoutubeDL({"quiet": True, "logger": Quiet()})
            return ask(own.ydl, address)

        info, playlist = self._open(video_id)
        clock = re.search(r"#EXT-X-PROGRAM-DATE-TIME:(\S+)", playlist)  # exact; the other one can be some seconds off
        began = datetime.fromisoformat(clock[1]).timestamp() if clock else info["timestamp"]
        length = sum(p[1] for p in hls.playlist_parts(playlist, info["url"]))
        step = max(1, -(-int(length) // (CHAT_PAGE * CHAT_REQUESTS))) * CHAT_PAGE
        first = -(-began // CHAT_PAGE) * CHAT_PAGE  # the blocks start at whole 5 seconds of the clock
        blocks = range(int(first), int(began + length), step)
        channel, found, failed, done = int(info["channel_id"]), {}, 0, 0

        def block(at):
            for attempt in range(3):
                if stopped():
                    return None
                start = datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
                try:
                    return get(f"https://web.kick.com/api/v1/chat/{channel}/history?start_time={start}")["data"].get("messages") or []
                except (yt_dlp.networking.exceptions.RequestError, ValueError, LookupError, TypeError):
                    time.sleep(2 ** attempt)
            return None

        with ThreadPoolExecutor(CHAT_AT_ONCE) as pool:
            for messages in pool.map(block, blocks):
                if stopped() or failed > 20:
                    pool.shutdown(cancel_futures=True)
                    raise RuntimeError("Stopped" if stopped() else "Kick stopped answering")
                done += 1
                progress(done / len(blocks))
                failed += messages is None
                for m in messages or []:
                    try:
                        at = datetime.fromisoformat(m["created_at"]).timestamp() - began
                        text = re.sub(r"\[emote:\d+:[^\]]*\]", " ", m["content"])
                        if 0 <= at <= length:
                            found[m["id"]] = (m["sender"]["username"], text, at, m["sender"]["id"])
                    except (ValueError, LookupError, TypeError):
                        continue
        return sorted(found.values(), key=lambda m: m[2])
