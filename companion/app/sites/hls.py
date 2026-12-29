"""Sound that comes in pieces listed in a playlist (Twitch and Kick)."""
import re
from urllib.parse import urljoin

import httpx

from .base import SiteError, fetch_all, save_part


def playlist_parts(playlist: str, address: str) -> list:
    """(start, seconds, address, address of the header it needs or None, group) of every piece in the playlist.

    Only pieces of one group can be joined: they share a header and a clock."""
    parts, at, length, header, group = [], 0.0, 0.0, None, 0
    for line in playlist.splitlines():
        if line.startswith("#EXT-X-MAP:"):
            new = urljoin(address, re.search(r'URI="([^"]+)"', line)[1])
            group += new != header
            header = new
        elif line.strip() == "#EXT-X-DISCONTINUITY":
            group += 1
        elif line.startswith("#EXTINF:"):
            length = float(re.match(r"#EXTINF:([\d.]+)", line)[1])
        elif line and not line.startswith("#"):
            parts.append((at, length, urljoin(address, line), header, group))
            at += length
    return parts


def get_part(meta, start, length, folder):
    wanted = [p for p in meta.parts if p[0] + p[1] > start and p[0] < start + length]
    wanted = [p for p in wanted if p[4] == wanted[0][4]]  # the rest is for next time
    if not wanted:
        raise SiteError("This part of the stream is not available yet")
    header = [wanted[0][3]] if wanted[0][3] else []
    with httpx.Client(timeout=30) as client:
        pieces = fetch_all(client, header + [p[2] for p in wanted])
    return save_part(folder, pieces), wanted[0][0]
