"""The SQLite library. Only choices that differ from the defaults are explained here; see design section 7."""
import json
import sqlite3
from dataclasses import dataclass, field

SCHEMA = """
CREATE TABLE IF NOT EXISTS videos (
  id INTEGER PRIMARY KEY, site TEXT NOT NULL, site_id TEXT NOT NULL,
  channel TEXT, title TEXT, published_at TEXT, duration_s REAL,
  language TEXT, transcript_source TEXT,
  state TEXT NOT NULL, error TEXT,
  UNIQUE (site, site_id)
);
CREATE TABLE IF NOT EXISTS windows (
  video_id INTEGER NOT NULL REFERENCES videos(id) ON DELETE CASCADE,
  start_s REAL NOT NULL, end_s REAL NOT NULL, PRIMARY KEY (video_id, start_s)
);
CREATE TABLE IF NOT EXISTS muted (
  video_id INTEGER NOT NULL REFERENCES videos(id) ON DELETE CASCADE,
  start_s REAL NOT NULL, end_s REAL NOT NULL, PRIMARY KEY (video_id, start_s)
);
CREATE TABLE IF NOT EXISTS segments (
  id INTEGER PRIMARY KEY, video_id INTEGER NOT NULL REFERENCES videos(id) ON DELETE CASCADE,
  start_s REAL NOT NULL, end_s REAL NOT NULL, text TEXT NOT NULL,
  words TEXT NOT NULL                        -- JSON [[start, end, word], ...], joined they give text
);
CREATE INDEX IF NOT EXISTS segments_video ON segments(video_id, start_s);
CREATE TABLE IF NOT EXISTS chunks (
  id INTEGER PRIMARY KEY, video_id INTEGER NOT NULL REFERENCES videos(id) ON DELETE CASCADE,
  start_s REAL NOT NULL, end_s REAL NOT NULL, first_segment INTEGER, last_segment INTEGER,
  model TEXT NOT NULL, embedding BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS chunks_video ON chunks(video_id);
CREATE TABLE IF NOT EXISTS chat_status (
  video_id INTEGER PRIMARY KEY REFERENCES videos(id) ON DELETE CASCADE, messages INTEGER NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS chat USING fts5(   -- user is only a number, to count different people
  message, video_id UNINDEXED, offset_s UNINDEXED, user UNINDEXED, tokenize='porter unicode61 remove_diacritics 2');
CREATE TRIGGER IF NOT EXISTS videos_delete_chat AFTER DELETE ON videos BEGIN
  DELETE FROM chat WHERE video_id = old.id;
END;
CREATE TABLE IF NOT EXISTS channels (        -- auto: the user chose to have its new videos transcribed
  site TEXT NOT NULL, login TEXT NOT NULL, name TEXT NOT NULL, auto INTEGER NOT NULL DEFAULT 0,
  checked_at REAL NOT NULL DEFAULT 0, error TEXT, PRIMARY KEY (site, login)
);
CREATE TABLE IF NOT EXISTS auto_seen (       -- so a video that was deleted or keeps failing does not come back
  site TEXT NOT NULL, site_id TEXT NOT NULL, login TEXT NOT NULL, tries INTEGER NOT NULL, PRIMARY KEY (site, site_id)
);
CREATE TABLE IF NOT EXISTS ai_answers (      -- so the same question costs nothing the second time
  video_id INTEGER NOT NULL REFERENCES videos(id) ON DELETE CASCADE,
  question TEXT NOT NULL, answer TEXT NOT NULL, PRIMARY KEY (video_id, question)
);
CREATE VIRTUAL TABLE IF NOT EXISTS segments_fts USING fts5(
  text, content='segments', content_rowid='id', tokenize='porter unicode61 remove_diacritics 2');
CREATE VIRTUAL TABLE IF NOT EXISTS segments_tri USING fts5(
  text, content='segments', content_rowid='id', tokenize='trigram');
CREATE TRIGGER IF NOT EXISTS segments_insert AFTER INSERT ON segments BEGIN
  INSERT INTO segments_fts(rowid, text) VALUES (new.id, new.text);
  INSERT INTO segments_tri(rowid, text) VALUES (new.id, new.text);
END;
CREATE TRIGGER IF NOT EXISTS segments_delete AFTER DELETE ON segments BEGIN
  INSERT INTO segments_fts(segments_fts, rowid, text) VALUES ('delete', old.id, old.text);
  INSERT INTO segments_tri(segments_tri, rowid, text) VALUES ('delete', old.id, old.text);
END;
CREATE TRIGGER IF NOT EXISTS segments_update AFTER UPDATE OF text ON segments BEGIN
  INSERT INTO segments_fts(segments_fts, rowid, text) VALUES ('delete', old.id, old.text);
  INSERT INTO segments_tri(segments_tri, rowid, text) VALUES ('delete', old.id, old.text);
  INSERT INTO segments_fts(rowid, text) VALUES (new.id, new.text);
  INSERT INTO segments_tri(rowid, text) VALUES (new.id, new.text);
END;
"""


@dataclass
class Segment:
    start: float
    end: float
    text: str
    words: list = field(default_factory=list)  # (start, end, word); empty without word timestamps
    id: int | None = None


def connect(path) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(videos)")}
    # live: still going on. began_at: the clock time (Unix) of 0:00:00 in a live stream. starts_s: what was said before this could no longer be fetched.
    # auto: added because of its channel, so it waits for everything the user asked for.
    for name, kind in (("live", "INTEGER"), ("starts_s", "REAL"), ("began_at", "REAL"), ("auto", "INTEGER")):
        if name not in columns:  # older libraries
            try:
                conn.execute(f"ALTER TABLE videos ADD COLUMN {name} {kind} NOT NULL DEFAULT 0")
            except sqlite3.OperationalError:
                pass  # another connection was first
    return conn


def find_video(conn, site, site_id):
    return conn.execute("SELECT * FROM videos WHERE site=? AND site_id=?", (site, site_id)).fetchone()


def add_video(conn, site, site_id) -> int:
    with conn:
        conn.execute("INSERT INTO videos(site, site_id, state) VALUES (?, ?, 'queued') "
                     "ON CONFLICT DO NOTHING", (site, site_id))
    return find_video(conn, site, site_id)["id"]


def update_video(conn, video_id, **values):
    columns = ", ".join(f"{name}=?" for name in values)  # names come from our own code only
    with conn:
        conn.execute(f"UPDATE videos SET {columns} WHERE id=?", (*values.values(), video_id))


def remove_video(conn, video_id):
    with conn:
        conn.execute("DELETE FROM videos WHERE id=?", (video_id,))


def never_again(conn, site, site_id):
    """Do not add this video automatically (any more)."""
    with conn:
        conn.execute("INSERT INTO auto_seen VALUES (?, ?, '', 99) ON CONFLICT DO UPDATE SET tries=99", (site, site_id))


def stream_ended(conn, video_id, muted) -> list:
    """Get the chat again, now with everything. Returns the muted parts that we did not hear while it was live."""
    with conn:
        conn.execute("DELETE FROM chat_status WHERE video_id=?", (video_id,))
    return [(a, b) for a, b in muted if not conn.execute(
        "SELECT 1 FROM segments WHERE video_id=? AND start_s BETWEEN ? AND ? LIMIT 1", (video_id, a, b)).fetchone()]


def set_muted(conn, video_id, ranges):
    with conn:
        conn.execute("DELETE FROM muted WHERE video_id=?", (video_id,))
        conn.executemany("INSERT INTO muted VALUES (?, ?, ?)", [(video_id, a, b) for a, b in ranges])


def transcribed_until(conn, video_id) -> float:
    return conn.execute("SELECT coalesce(max(end_s), 0) FROM windows WHERE video_id=?",
                        (video_id,)).fetchone()[0]


def save_window(conn, video_id, start, end, segments, chunks, model):
    """Everything about one window in one transaction, so a restart never sees half of it.

    chunks: (first index, last index, embedding) with indexes into segments."""
    with conn:
        for s in segments:
            s.id = conn.execute(
                "INSERT INTO segments(video_id, start_s, end_s, text, words) VALUES (?, ?, ?, ?, ?)",
                (video_id, s.start, s.end, s.text, json.dumps(s.words))).lastrowid
        conn.executemany(
            "INSERT INTO chunks(video_id, start_s, end_s, first_segment, last_segment, model, embedding) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            [(video_id, segments[a].start, segments[b].end, segments[a].id, segments[b].id, model,
              vector.astype("float32").tobytes()) for a, b, vector in chunks])
        conn.execute("INSERT INTO windows VALUES (?, ?, ?)", (video_id, start, end))


def save_chat(conn, video_id, messages):
    """messages: (text, seconds, number of the user)"""
    with conn:
        conn.execute("DELETE FROM chat WHERE video_id=?", (video_id,))
        conn.executemany("INSERT INTO chat(message, video_id, offset_s, user) VALUES (?, ?, ?, ?)",
                         [(text, video_id, at, user) for text, at, user in messages])
        conn.execute("INSERT OR REPLACE INTO chat_status VALUES (?, ?)", (video_id, len(messages)))


def as_segment(row) -> Segment:
    return Segment(row["start_s"], row["end_s"], row["text"], json.loads(row["words"]), row["id"])


def coverage(conn, video) -> dict:
    windows = conn.execute("SELECT start_s, end_s FROM windows WHERE video_id=?", (video["id"],)).fetchall()
    muted = conn.execute("SELECT start_s, end_s FROM muted WHERE video_id=?", (video["id"],)).fetchall()
    done = sum(b - a for a, b in windows)
    muted_done = sum(max(0, min(b, d) - max(a, c)) for a, b in windows for c, d in muted)
    duration = max(0, (video["duration_s"] or 0) - video["starts_s"])
    muted_total = sum(b - a for a, b in muted)
    spoken = done - muted_done
    return {"transcribed_seconds": round(spoken, 1), "duration_seconds": duration,
            "muted_seconds": round(muted_total, 1),
            # Of the audio that can be heard. Rounded down, so 100 means everything.
            "percent": min(100, int(100 * (spoken + 1) / max(1, duration - muted_total))) if done else 0}
