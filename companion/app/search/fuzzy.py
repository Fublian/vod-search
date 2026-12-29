"""Finds names that speech recognition misspelled: "nvidea" for "nvidia"."""
import re

from rapidfuzz import fuzz

from .keyword import Hit, word_time

PAIR = 92


def find_close(conn, video_id, query_terms, exact, threshold, is_common) -> list[Hit]:
    """exact: hits already found, so a sentence is not counted twice for the same word.
    is_common(word): ordinary words are not misspellings. Without it "letter" would match "better"."""
    hits = []
    done = {(h.term, h.segment) for h in exact}
    for number, term in enumerate(query_terms):
        if len(term) < 4:
            continue
        pieces = {term[i:i + 3] for i in range(len(term) - 2)}
        rows = conn.execute(
            "SELECT s.id, s.start_s, s.text, s.words FROM segments_tri JOIN segments s ON s.id = segments_tri.rowid "
            "WHERE segments_tri MATCH ? AND s.video_id = ? ORDER BY bm25(segments_tri) LIMIT 200",
            (" OR ".join(f'"{p}"' for p in sorted(pieces)), video_id))
        for row in rows:
            if (number, row["id"]) in done:
                continue
            words = [(m.start(), m[0].lower()) for m in re.finditer(r"\w+", row["text"])]
            options = [(at, w, threshold) for at, w in words if not is_common(w)]
            # Two words together catch a name that was heard as two: "mine craft". Stricter, because
            # ordinary pairs come close by chance: "letter word" for "letterboxd".
            options += [(at, a + b, max(threshold, PAIR)) for (at, a), (_, b) in zip(words, words[1:])]
            for at, word, needed in options:
                if fuzz.ratio(term, word) >= needed:
                    hits.append(Hit(number, row["id"], word_time(row, at), close=True))
                    break
    return hits
