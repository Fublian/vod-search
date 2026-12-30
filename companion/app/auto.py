"""Looks for new videos of the channels that the user selected. Only finished ones; jobs.py decides when they are transcribed."""
import logging
import threading
import time

from . import config, db, presence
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
        self.thread = threading.Thread(target=self._run, daemon=True)

    def close(self):
        self.closing = True
        self.wake.set()

    def _run(self):
        while not self.closing:
            self.jobs.looking = True
            try:
                self.check()
            except Exception:
                log.exception("Could not look for new videos")
            if not self.wake.is_set():  # otherwise it looks again right away
                self.jobs.looking = False
                self.jobs.settle()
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
            if v.published < oldest or v.duration < SHORTEST or not self._wanted(conn, site, v.id):
                continue
            with conn:  # selected still, and not deleted by the user before
                added = conn.execute(
                    "INSERT INTO auto_seen SELECT ?, ?, ?, 1 WHERE EXISTS (SELECT 1 FROM channels WHERE site=? AND login=? AND auto=1) "
                    "ON CONFLICT DO UPDATE SET tries=tries+1 WHERE tries<?", (site, v.id, login, site, login, TRIES)).rowcount
            if added > 0:
                self.jobs.add_later(conn, site, v, name)


    def _wanted(self, conn, site, video_id) -> bool:
        """A new one, or one that the user transcribed a part of while it was live: the rest of that is still missing."""
        video = db.find_video(conn, site, video_id)
        return not video or video["state"] == "live" and (site, video_id) not in self.jobs.following


def sync(conn, jobs, looking, on):
    """Looks for new videos and transcribes everything that waits, now. Off: what is left waits until the user is away."""
    with conn:
        if on:
            conn.execute("UPDATE channels SET checked_at=0 WHERE auto=1")
    jobs.sync_now(on)
    if on:
        looking.wake.set()


def _progress(conn, jobs) -> tuple[dict | None, list, float]:
    """The video that is being done, those that wait, and how many seconds of video that is together.
    While automatic videos wait, what the user asked for is in it too, because that goes first."""
    active, later = list(jobs.active.items()), list(jobs.later)
    if not later and not any(r.auto for _, r in active):
        return None, [], 0
    current, waiting, left = None, [], 0
    # In the order they are done. One that makes room goes on after what the user asked for.
    runs = sorted(active, key=lambda item: (item[1].yielding, item[1].auto))
    first, paused = [i for i in runs if not i[1].yielding], [k for k, r in runs if r.yielding]
    for key, run in [*first, *((k, None) for k in [*jobs.queue, *paused, *later])]:
        video = db.find_video(conn, *key)
        if not video:
            continue
        done, duration = db.transcribed_until(conn, video["id"]), video["duration_s"] or 0
        about = {"site": key[0], "id": key[1], "title": video["title"], "channel": video["channel"], "asked": not video["auto"],
                 "percent": min(99, round(100 * done / duration)) if duration else 0}
        left += max(0, duration - done)
        if run:
            about |= {"state": video["state"], "percent": round(100 * run.fraction), "left": run.seconds_left()}
        if run and not current:
            current = about
        else:  # with more than one at a time, the others that are being done come first
            waiting.append(about)
    return current, waiting, left


def describe(conn, jobs) -> dict:
    """Everything the panel shows about channels."""
    settings = config.load()
    waiting = {}
    for site, site_id in list(jobs.later) + [k for k, r in list(jobs.active.items()) if r.auto]:
        row = conn.execute("SELECT login FROM auto_seen WHERE site=? AND site_id=?", (site, site_id)).fetchone()
        if row:
            waiting[(site, row["login"])] = waiting.get((site, row["login"]), 0) + 1
    current, videos, left = _progress(conn, jobs)
    blocked = jobs.syncing and bool(jobs.later) and not presence.may_use_card(settings, True)
    return {"when_away": settings.auto_when == config.AWAY, "away_minutes": settings.auto_away_minutes, "days": settings.auto_days, "keep_on": settings.keep_on,
            "waiting": len(videos), "videos": videos[:50], "left": round(left), "current": current, "syncing": jobs.syncing,
            "looking": jobs.looking, "full_screen": blocked, "busy": bool(jobs.queue) or any(not r.auto for r in list(jobs.active.values())),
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
