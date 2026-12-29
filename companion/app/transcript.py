"""The transcript as short lines to read along with the video."""
from . import db

MOST = 16   # words on a line
FEWEST = 5  # before a line may end at a comma or full stop


def split_line(segment) -> list[dict]:
    """People who talk without a pause give sentences of 100 words. Cut those at punctuation if possible."""
    if len(segment.words) <= MOST:
        return [{"start": segment.start, "end": segment.end, "text": segment.text}]
    lines, part = [], []
    for i, word in enumerate(segment.words):
        part.append(word)
        left = len(segment.words) - i - 1
        stop = word[2].rstrip()[-1:] in ".?!," and len(part) >= FEWEST
        if left == 0 or (stop or len(part) == MOST) and left >= FEWEST or len(part) >= MOST + FEWEST:
            lines.append({"start": part[0][0], "end": part[-1][1], "text": "".join(w[2] for w in part).strip()})
            part = []
    return lines


def lines(conn, video_id, after=0) -> dict:
    """Lines of the segments after this segment id, so a growing transcript can be fetched in parts."""
    rows = conn.execute("SELECT * FROM segments WHERE video_id=? AND id>? ORDER BY id", (video_id, after)).fetchall()
    muted = conn.execute("SELECT start_s, end_s FROM muted WHERE video_id=? ORDER BY start_s", (video_id,))
    return {"lines": [line for row in rows for line in split_line(db.as_segment(row))],
            "muted": [[r["start_s"], r["end_s"]] for r in muted],
            "last": rows[-1]["id"] if rows else after,
            "transcribed_until": db.transcribed_until(conn, video_id)}
