"""Passages with a similar meaning, even when the word itself is never said."""
import numpy as np


def find_related(conn, video_id, vector, model, limit=3, minimum=0.0, since=0):
    rows = conn.execute("SELECT start_s, end_s, first_segment, last_segment, embedding FROM chunks "
                        "WHERE video_id=? AND model=? AND end_s>?", (video_id, model, since)).fetchall()
    if not rows:
        return []
    scores = np.frombuffer(b"".join(r["embedding"] for r in rows), np.float32).reshape(len(rows), -1) @ vector
    best = [i for i in np.argsort(-scores) if scores[i] >= minimum]
    picked = []
    for i in best:
        row = rows[i]
        if all(row["end_s"] <= p["start_s"] or row["start_s"] >= p["end_s"] for p, _ in picked):
            picked.append((row, float(scores[i])))
            if len(picked) == limit:
                break
    return picked
