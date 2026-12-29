from dataclasses import dataclass, field
from pathlib import Path


class SiteError(Exception):
    """A problem with the video or site, worded for the user."""


@dataclass
class Metadata:
    title: str
    channel: str
    duration: float
    published_at: str | None = None
    muted: list = field(default_factory=list)  # (start, end) in seconds


class Site:
    name: str

    def valid_id(self, text: str) -> bool:
        raise NotImplementedError

    def parse_url(self, text: str) -> str | None:
        """The video ID, or None if this is not a video on this site."""
        raise NotImplementedError

    def link(self, video_id: str, seconds: float) -> str:
        raise NotImplementedError

    def get_metadata(self, video_id: str) -> Metadata:
        raise NotImplementedError

    def get_audio(self, video_id: str, folder: Path, progress) -> Path:
        """Downloads the audio, or returns it if it is already there. progress(0..1) may be called often."""
        raise NotImplementedError

    def chat_command(self, video_id: str, target: Path) -> list[str] | None:
        """Arguments for TwitchDownloaderCLI that save the chat, or None if this site has no chat we can get."""
        return None
