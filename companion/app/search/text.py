"""Text mode: words, close spellings and, separately, related moments. The result follows design section 6."""
from .. import db
from .chat import chat_only
from .fuzzy import find_close
from .group import group, matches
from .keyword import find_words, terms
from .related import find_related

QUOTES = 3
QUOTE_WORDS = 30
# On the first test VOD, subjects that came up scored 0.62 to 0.71 at best and absent ones 0.58 to 0.66.
# The two overlap, so this only removes the worst and related moments never count as an answer.
# To be tuned on the Phase 2 test set.
MINIMUM_RELATED = 0.62


def _quote(conn, segment_id, at, video_id, shown):
    """The matching sentence: cut around the match if long, with its neighbours if short.

    shown: sentences this result already quotes, so no neighbour appears twice."""
    s = db.as_segment(conn.execute("SELECT * FROM segments WHERE id=?", (segment_id,)).fetchone())
    parts = [s.text]
    if len(s.words) > QUOTE_WORDS:
        match = max(i for i, w in enumerate(s.words) if i == 0 or w[0] <= at)
        first = max(0, min(match - QUOTE_WORDS // 2, len(s.words) - QUOTE_WORDS))
        last = first + QUOTE_WORDS
        text = "".join(w[2] for w in s.words[first:last]).strip()
        parts = [("..." if first else "") + text + ("..." if last < len(s.words) else "")]
    elif len(s.text.split()) < 8:
        before = conn.execute("SELECT id, text FROM segments WHERE video_id=? AND id<? AND end_s>? ORDER BY id DESC LIMIT 1",
                              (video_id, s.id, s.start - 5)).fetchone()
        after = conn.execute("SELECT id, text FROM segments WHERE video_id=? AND id>? AND start_s<? ORDER BY id LIMIT 1",
                             (video_id, s.id, s.end + 5)).fetchone()
        before, after = (n if n and n["id"] not in shown else None for n in (before, after))
        shown.update(n["id"] for n in (before, after) if n)
        parts = [before["text"] if before else "", s.text, after["text"] if after else ""]
    return {"segment_id": s.id, "start": at, "text": " ".join(p for p in parts if p)}


def describe_group(conn, video_id, g, settings) -> dict:
    """One place where the subject is talked about, with quotes."""
    exact = [m for m in g if m[2] == "word"]
    # Prefer real matches, and quote each sentence once.
    sentences = {}
    for at, segment, _ in exact or g:
        sentences.setdefault(segment, at)
    quoted = list(sentences.items())[:QUOTES]
    shown = {segment for segment, _ in quoted}
    last = conn.execute("SELECT max(end_s) FROM segments WHERE id IN (?, ?)", (g[-1][1], g[0][1])).fetchone()[0]
    start = (exact or g)[0][0]
    return {"start": start, "end": last, "seek_to": max(0, int(start) - settings.start_early_seconds),
            "confidence": "strong" if exact else "possible",
            "match": "word" if exact else "close_spelling", "source": "speech", "summary": None,
            "times_said": len(g),
            "quotes": [_quote(conn, s, at, video_id, shown) for s, at in quoted]}


def search(conn, video, query, settings, embedder):
    query_terms = terms(query)
    if not query_terms:
        raise ValueError("Type a subject to search for")
    video_id = video["id"]
    hits = find_words(conn, video_id, query_terms)
    hits += find_close(conn, video_id, query_terms, hits, settings.close_spelling, embedder.is_common)

    results = [describe_group(conn, video_id, g, settings)
               for g in group(matches(hits, len(query_terms)), settings.group_gap_seconds)]

    related = []
    for row, score in find_related(conn, video_id, embedder.question(query), embedder.name,
                                   minimum=MINIMUM_RELATED):
        if any(r["start"] < row["end_s"] and r["end"] > row["start_s"] for r in results):
            continue
        text = " ".join(r["text"] for r in conn.execute(
            "SELECT text FROM segments WHERE video_id=? AND id BETWEEN ? AND ? ORDER BY id",
            (video_id, row["first_segment"], row["last_segment"])))
        related.append({
            "start": row["start_s"], "end": row["end_s"],
            "seek_to": max(0, int(row["start_s"]) - settings.start_early_seconds),
            "confidence": "possible", "match": "related", "source": "speech", "summary": None,
            "score": round(score, 3),
            "quotes": [{"segment_id": row["first_segment"], "start": row["start_s"], "text": text}]})

    chat = chat_only(conn, video_id, query, results) if settings.chat_hints else []
    strong = any(r["confidence"] == "strong" for r in results)
    return {"outcome": "found" if strong else "possible" if results else "chat_only" if chat else "not_found",
            "coverage": db.coverage(conn, video), "results": results, "related": related, "chat_only": chat}
