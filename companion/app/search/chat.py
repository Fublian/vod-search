"""Moments when several viewers wrote about the subject. A hint where to look, never proof that it was said."""
from .keyword import terms

GAP = 60        # seconds without a message about it ends the moment
VIEWERS = 3     # fewer different people is mostly noise
DELAY = 30      # viewers react after something was said
SAMPLES = 2


def chat_moments(conn, video_id, query) -> list[dict]:
    """Most viewers first. A message counts if it has all words of the subject."""
    words = terms(query)
    if not words:
        return []
    rows = conn.execute("SELECT message, offset_s, user FROM chat WHERE chat MATCH ? AND video_id=? ORDER BY offset_s",
                        (" AND ".join(f'"{w}"' for w in words), video_id)).fetchall()
    moments = []
    for row in rows:
        if not moments or row["offset_s"] - moments[-1][-1]["offset_s"] > GAP:
            moments.append([])
        moments[-1].append(row)
    found = []
    for moment in moments:
        first_of_each = {}
        for row in moment:
            first_of_each.setdefault(row["user"], row)
        if len(first_of_each) >= VIEWERS:
            found.append({"start": moment[0]["offset_s"], "end": moment[-1]["offset_s"], "viewers": len(first_of_each),
                          "messages": [(r["offset_s"], r["message"]) for r in first_of_each.values()][:SAMPLES]})
    return sorted(found, key=lambda m: -m["viewers"])


def chat_only(conn, video_id, query, results, limit=5) -> list[dict]:
    """Moments in chat where we found nothing spoken, in the same form as other results."""
    left = [m for m in chat_moments(conn, video_id, query)
            if not any(r["start"] < m["end"] + 5 and r["end"] > m["start"] - 2 * DELAY for r in results)]
    return [{"start": m["start"], "end": m["end"], "seek_to": max(0, int(m["start"]) - DELAY),
             "confidence": "possible", "match": "chat", "source": "chat", "summary": None, "viewers": m["viewers"],
             "quotes": [{"segment_id": 0, "start": at, "text": text} for at, text in m["messages"]]}
            for m in sorted(left[:limit], key=lambda m: m["start"])]
