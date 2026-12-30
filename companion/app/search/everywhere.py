"""Text mode in all videos at once, or in those of some channels or dates. Words and close spellings only."""
import json
from datetime import datetime

from .. import db
from .fuzzy import find_close
from .group import group, matches
from .keyword import find_words, terms
from .text import describe_group

PLACES = 30  # shown of each video. The count is always complete


def published(video) -> float | None:
    """Unix time, or None if the site did not say."""
    try:
        return datetime.fromisoformat(video["published_at"]).timestamp()
    except (TypeError, ValueError):
        return None


def ended(video) -> float | None:
    """Unix time. A stream of 9 hours that began yesterday morning still belongs to the last 24 hours."""
    at = published(video)
    return None if at is None else at + (video["duration_s"] or 0)


def choose(conn, channels, since, until) -> tuple[list, int, int]:
    """The videos to search, how many have no date and were left out, and how many have no transcript yet.

    channels: (site, name) pairs, none means all. since and until: Unix times or None. A video counts when a part of
    it is in between."""
    wanted, chosen, undated, waiting = set(channels), [], 0, 0
    for video in conn.execute("SELECT *, EXISTS (SELECT 1 FROM windows WHERE video_id=v.id) AS has_text FROM videos v"):
        if wanted and (video["site"], video["channel"]) not in wanted:
            continue
        at = published(video)
        if since is not None or until is not None:
            if at is None:
                undated += video["has_text"]
                continue
            if since is not None and ended(video) < since or until is not None and at >= until:
                continue
        if video["has_text"]:
            chosen.append(video)
        elif video["state"] in ("queued", "downloading", "transcribing"):
            waiting += 1
    return sorted(chosen, key=lambda v: (-(published(v) or 0), v["id"])), undated, waiting


def describe_video(conn, video, results, exact=True, count=None) -> dict:
    return {"site": video["site"], "id": video["site_id"], "title": video["title"], "channel": video["channel"],
            "published": published(video), "percent": db.coverage(conn, video)["percent"], "exact": exact,
            "count": len(results) if count is None else count, "results": results}


def describe_choice(videos, undated, waiting) -> dict:
    return {"searched": len(videos), "unfinished": sum(1 for v in videos if v["state"] != "ready"),
            "undated": undated, "waiting": waiting}


def search_all(conn, query, channels, since, until, settings, embedder) -> dict:
    query_terms = terms(query)
    if not query_terms:
        raise ValueError("Type a subject to search for")
    videos, undated, waiting = choose(conn, channels, since, until)
    ids = json.dumps([v["id"] for v in videos])
    hits = find_words(conn, ids, query_terms)
    hits += find_close(conn, ids, query_terms, hits, settings.close_spelling, embedder.is_common)
    by_video = {}
    for hit in hits:
        by_video.setdefault(hit.video, []).append(hit)

    found = []
    for video in videos:
        groups = group(matches(by_video.get(video["id"], []), len(query_terms)), settings.group_gap_seconds)
        # A misspelling somewhere is no news in a video where the word itself is said.
        exact = [g for g in groups if any(m[2] == "word" for m in g)]
        groups = exact or groups
        if groups:
            found.append(describe_video(conn, video, [describe_group(conn, video["id"], g, settings) for g in groups[:PLACES]],
                                        bool(exact), len(groups)))
    return {"videos": sorted(found, key=lambda f: not f["exact"]), **describe_choice(videos, undated, waiting)}
