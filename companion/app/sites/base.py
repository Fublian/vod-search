import re
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import httpx


class Quiet:
    """Keeps yt-dlp from printing."""
    def debug(self, message): pass
    info = warning = error = debug


class SiteError(Exception):
    """A problem with the video or site, worded for the user."""


WAITS = (0.5, 2, 5, 10, 15)  # seconds before trying again. YouTube refuses for a moment (401) after many requests


def fetch(client, address) -> httpx.Response:
    for wait in (*WAITS, None):
        try:
            return client.get(address).raise_for_status()
        except httpx.HTTPError as e:
            missing = isinstance(e, httpx.HTTPStatusError) and e.response.status_code in (404, 410)
            if missing or wait is None:
                break
            time.sleep(wait)
    raise SiteError("A part of the stream could not be downloaded. Try again.")


def fetch_all(client, addresses) -> list[bytes]:
    with ThreadPoolExecutor(8) as pool:
        return list(pool.map(lambda a: fetch(client, a).content, addresses))


def save_part(folder, pieces) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"live-{uuid.uuid4().hex}.mp4"
    path.write_bytes(b"".join(pieces))
    return path


def live_title(title: str) -> str:
    """yt-dlp puts the time at which it was asked behind the title of a live stream."""
    return re.sub(r" \d{4}-\d\d-\d\d \d\d:\d\d$", "", title)


@dataclass
class Metadata:
    title: str
    channel: str
    duration: float
    published_at: str | None = None
    muted: list = field(default_factory=list)  # (start, end) in seconds
    live: bool = False                         # still going on: get_part instead of get_audio
    over: bool = False                         # a live video that has ended, but is not a normal video yet
    begins: float = 0.0                        # of a live video, the earliest moment that can be fetched
    parts: list = field(default_factory=list)  # what get_part needs. If filled, it is used for finished videos too
    captions: dict | None = None               # what get_transcript needs, if the site has captions


@dataclass
class Recent:
    """A video in the list of a channel."""
    id: str
    title: str
    published: float  # Unix time
    duration: float   # seconds


class Site:
    name: str
    logins: str  # pattern of the names of channels

    def valid_id(self, text: str) -> bool:
        raise NotImplementedError

    def parse_url(self, text: str) -> str | None:
        """The video ID, or None if this is not a video on this site."""
        raise NotImplementedError

    def link(self, video_id: str, seconds: float) -> str:
        raise NotImplementedError

    def get_metadata(self, video_id: str) -> Metadata:
        raise NotImplementedError

    def get_transcript(self, meta: Metadata, language: str):
        """(source, segments) if the site has a usable transcript of its own, or None."""
        return None

    def get_audio(self, video_id: str, folder: Path, progress) -> Path:
        """Downloads the audio, or returns it if it is already there. progress(0..1) may be called often."""
        raise NotImplementedError

    def get_part(self, meta: Metadata, start: float, length: float, folder: Path) -> tuple[Path, float]:
        """A piece of a live video that has start in it, and the time at which that piece begins.

        It begins later than start if there is nothing at start. It may be shorter than length."""
        raise NotImplementedError

    def live_vod(self, login: str) -> tuple[bool, str | None]:
        """Whether this channel is live, and the VOD that is being made of it, if the streamer keeps those."""
        raise NotImplementedError

    def recent(self, login: str) -> tuple[str, list[Recent]] | None:
        """The name of a channel and its newest finished videos that everybody can watch. None if there is no such channel."""
        raise NotImplementedError

    own_chat = False  # get_chat works

    def get_chat(self, video_id: str, progress, stopped) -> list | None:
        """(name, text, seconds, user) of each message, for a site without a program for it. stopped() says when to give up."""
        return None

    def chat_command(self, video_id: str, target: Path) -> list[str] | None:
        """Arguments for the program that saves the chat (see chat.py), or None if this site has no chat we can get."""
        return None
