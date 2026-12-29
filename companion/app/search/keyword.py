"""Finds where each word of the subject is spoken. A Hit is one spoken word."""
import json
import re
from dataclasses import dataclass

STOPWORDS = set("a an and are as at be been but by did do does for from had has have he her his how i if in into is "
                "it its me my of on or our she so that the their them they this to was we were what when where who "
                "why will with you your about any there talk talks talked talking say says said mention".split())


@dataclass
class Hit:
    term: int            # which word of the subject
    segment: int
    start: float
    close: bool = False  # a close spelling, not the word itself
    video: int = 0


def terms(query) -> list[str]:
    words = list(dict.fromkeys(w.lower() for w in re.findall(r"\w+", re.sub(r"['’](s\b)?", "", query))))
    return [w for w in words if w not in STOPWORDS] or words


def word_time(row, offset) -> float:
    """When the word at this position in the text is spoken; the segment start without word times."""
    position = 0
    for start, _, word in json.loads(row["words"]):
        position += len(word)
        if offset < position:
            return start
    return row["start_s"]


def find_words(conn, videos, query_terms) -> list[Hit]:
    """videos: the number of a video, or a JSON list of them."""
    hits = []
    for number, term in enumerate(query_terms):
        rows = conn.execute(
            "SELECT s.id, s.video_id, s.start_s, s.words, highlight(segments_fts, 0, char(1), char(2)) AS marked "
            "FROM segments_fts JOIN segments s ON s.id = segments_fts.rowid "
            "WHERE segments_fts MATCH ? AND s.video_id IN (SELECT value FROM json_each(?))", (f'"{term}"', videos))
        for row in rows:
            clean = row["marked"].replace("\2", "")
            for i, part in enumerate(re.finditer("\1", clean)):
                hits.append(Hit(number, row["id"], word_time(row, part.start() - i), video=row["video_id"]))
    return hits
