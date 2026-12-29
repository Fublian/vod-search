"""Looks for new videos of the channels that the user selected. Only finished ones; jobs.py decides when they are transcribed."""
import logging
import threading
import time

from . import config, db
from .sites import SITES
from .sites.base import SiteError

log = logging.getLogger(__name__)

EVERY = 30 * 60
SHORTEST = 60  # seconds. Leaves out most clips
TRIES = 5


class Auto:
    def __init__(self, jobs):
        self.jobs = jobs
        self.wake = threading.Event()
        self.closing = False
        self.busy = False
        self.thread = threading.Thread(target=self._run, daemon=True)

    def close(self):
        self.closing = True
        self.wake.set()

    def _run(self):
        while not self.closing:
            self.busy = True
            try:
                self.check()
            except Exception:
                log.exception("Could not look for new videos")
            finally:
                self.busy = False
            self.wake.wait(60)
            self.wake.clear()

    def check(self):
        conn = db.connect(config.data_dir() / "library.db")
        try:
            due = conn.execute("SELECT * FROM channels WHERE auto=1 AND checked_at<? ORDER BY checked_at", (time.time() - EVERY,)).fetchall()
            for channel in due:
                if self.closing:
                    return
                self._check(conn, channel)
        finally:
            conn.close()

    def _check(self, conn, channel):
        site, login = channel["site"], channel["login"]
        error, found = None, None
        try:
            found = SITES[site].recent(login)
            if found is None:
                error = "This channel no longer exists"
        except SiteError as e:
            error = str(e)
        except Exception:
            log.exception("Could not read %s %s", site, login)
            error = "Something went wrong. It is tried again later."
        with conn:
            conn.execute("UPDATE channels SET checked_at=?, error=?, name=coalesce(?, name) WHERE site=? AND login=?",
                         (time.time(), error, found[0] if found else None, site, login))
        if not found:
            return
        name, videos = found
        oldest = time.time() - config.load().auto_days * 86400
        for v in sorted(videos, key=lambda v: -v.published):
            if v.published < oldest or v.duration < SHORTEST or db.find_video(conn, site, v.id):
                continue
            with conn:  # selected still, and not deleted by the user before
                added = conn.execute(
                    "INSERT INTO auto_seen SELECT ?, ?, ?, 1 WHERE EXISTS (SELECT 1 FROM channels WHERE site=? AND login=? AND auto=1) "
                    "ON CONFLICT DO UPDATE SET tries=tries+1 WHERE tries<?", (site, v.id, login, site, login, TRIES)).rowcount
            if added > 0:
                self.jobs.add_later(conn, site, v, name)


def describe(conn, jobs) -> dict:
    """Everything the panel shows about channels."""
    settings = config.load()
    waiting = {}
    for site, site_id in list(jobs.later) + [k for k, r in list(jobs.active.items()) if r.auto]:
        row = conn.execute("SELECT login FROM auto_seen WHERE site=? AND site_id=?", (site, site_id)).fetchone()
        if row:
            waiting[(site, row["login"])] = waiting.get((site, row["login"]), 0) + 1
    return {"when_away": settings.auto_when == config.AWAY, "away_minutes": settings.auto_away_minutes, "days": settings.auto_days,
            "waiting": len(jobs.later),
            "channels": [{"site": c["site"], "login": c["login"], "name": c["name"], "auto": bool(c["auto"]), "error": c["error"],
                          "checked_at": c["checked_at"] or None, "waiting": waiting.get((c["site"], c["login"]), 0)}
                         for c in conn.execute("SELECT * FROM channels ORDER BY name COLLATE NOCASE")]}


def select(conn, jobs, site, login, on):
    with conn:
        conn.execute("UPDATE channels SET auto=?, checked_at=0, error=NULL WHERE site=? AND login=?", (int(on), site, login))
    if not on:
        rows = conn.execute("SELECT site, site_id FROM auto_seen WHERE site=? AND login=? AND tries<99", (site, login)).fetchall()
        keys = {(r["site"], r["site_id"]) for r in rows}
        jobs.forget_later(conn, keys)
        with conn:  # so they are found again if the user changes their mind
            conn.executemany("DELETE FROM auto_seen WHERE site=? AND site_id=? AND NOT EXISTS "
                             "(SELECT 1 FROM videos v WHERE v.site=auto_seen.site AND v.site_id=auto_seen.site_id)", list(keys))
