"""Transcribes queued videos: one at a time, or more if the user chose that. Also keeps up with live streams."""
import logging
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone

from . import config, db, presence
from .pipeline import Busy, index_video
from .sites import SITES
from .transcribe.base import Cancelled

log = logging.getLogger(__name__)

SIGN_OF_LIFE = 150  # seconds. The browser says every 30 s that the stream is still open in a tab
MOST_FAILURES = 3   # in a row, before we stop keeping up


def make_transcriber(settings):
    from .transcribe.worker import WorkerTranscriber
    return WorkerTranscriber(settings)


def make_embedder():
    from .search.embed import Embedder
    return Embedder()


@dataclass
class Run:
    """One video that is being worked on."""
    key: tuple                # (site, id)
    fraction: float = 0.0     # of the current state
    stopping: bool = False
    transcriber: object = None  # exists only while this run uses the graphics card
    transcribing: bool = False  # a part is on the graphics card right now
    state: str = ""
    auto: bool = False        # nobody asked for it now, so it makes room for everything else
    yielding: bool = False    # stopped to make room. It goes on later
    marks: list = field(default_factory=list)  # (time, fraction) of the first, second and last progress in this state

    def note(self, state, fraction):
        now, self.fraction = time.monotonic(), fraction
        if state != self.state:
            self.state, self.marks = state, [(now, fraction)]
        elif fraction > self.marks[-1][1]:
            self.marks[2 if len(self.marks) > 2 else len(self.marks):] = [(now, fraction)]

    def seconds_left(self) -> int | None:
        """Of the current state, from the speed so far. None until that is known."""
        if len(self.marks) < 2:
            return None
        # The first part also loads the model, so leave it out once there are more.
        (start, a), (end, b) = self.marks[-2 if len(self.marks) > 2 else 0], self.marks[-1]
        if end - start < 1:
            return None
        return max(0, round((1 - b) * (end - start) / (b - a) - (time.monotonic() - end)))


@dataclass
class Following:
    """A live stream that is brought up to date by itself. Only in memory: it never survives a restart."""
    ends: float               # so a stream that never ends does not use the graphics card forever
    seen: float = field(default_factory=time.monotonic)
    due: float = 0.0
    failures: int = 0


class Shared:
    """The transcriber as the pipeline sees it. Between two parts it makes room for an AI search."""

    def __init__(self, jobs, run, settings):
        self.jobs, self.run, self.settings = jobs, run, settings
        self.name = jobs._get_transcriber(run, settings).name

    def transcribe(self, sound):
        jobs, run = self.jobs, self.run
        with jobs.changed:
            while jobs.ai_searches and not (run.stopping or jobs.closing):
                jobs.changed.wait(timeout=1)
            transcriber = jobs._get_transcriber(run, self.settings)
            run.transcribing = True
        try:
            return transcriber.transcribe(sound)
        finally:
            with jobs.changed:
                run.transcribing = False
                jobs.changed.notify_all()


class Jobs:
    def __init__(self):
        self.changed = threading.Condition()
        self.ai_searches = 0     # that use or wait for the graphics card
        self.queue = []          # (site, id), the first one is next
        self.later = []          # (site, id) of videos that were added automatically
        self.published = {}      # of those: (site, id): Unix time
        self.sync = False        # do them now, also when the user is not away. Only until they are done
        self.looking = False     # for new videos (auto.py)
        self.needs_card = set()  # of those, the ones without captions
        self.active = {}         # (site, id): Run
        self.following = {}      # (site, id): Following
        self.idle = []           # transcribers that wait for the next video in the queue
        self.closing = False
        self._embedder = None
        self._embedder_lock = threading.Lock()
        most = max(config.FIELDS["at_once"].metadata["choices"])
        self.threads = [threading.Thread(target=self._run, daemon=True) for _ in range(most)]

    def start(self):
        """Also continues what was unfinished when the companion last stopped."""
        for path in (config.data_dir() / "audio").glob("live-*"):
            if time.time() - path.stat().st_mtime > 3600:  # left behind when it was stopped halfway
                path.unlink(missing_ok=True)
        conn = self._connect()
        for row in conn.execute("SELECT site, site_id, auto, published_at FROM videos "
                                "WHERE state IN ('queued', 'downloading', 'transcribing') ORDER BY id"):
            key = (row["site"], row["site_id"])
            (self.later if row["auto"] else self.queue).append(key)
            if row["auto"] and row["published_at"]:
                self.published[key] = datetime.fromisoformat(row["published_at"]).timestamp()
        self._newest_first()
        conn.close()
        for thread in self.threads:
            thread.start()
        threading.Thread(target=self._watch_user, daemon=True).start()

    def _watch_user(self):
        """When the user is back, automatic work lets go of the graphics card at once. The part it was at is done again later."""
        while not self.closing:
            time.sleep(1)
            with self.changed:
                runs = [r for r in self.active.values() if r.auto and r.transcriber and not r.yielding]
                if runs and not presence.may_use_card(config.load(), self.sync):
                    for run in runs:
                        run.yielding = True
                        self._free(run)

    def close(self):
        with self.changed:
            self.closing = True
            self.following.clear()
            self._free_gpu()
            self.changed.notify_all()

    @staticmethod
    def _connect():
        return db.connect(config.data_dir() / "library.db")

    @property
    def busy(self):
        return bool(self.active or self.queue or self.later or self.following)

    @property
    def transcribers(self):
        """Everything that has graphics memory."""
        with self.changed:
            return [r.transcriber for r in self.active.values() if r.transcriber] + self.idle

    def ahead(self, key) -> int:
        """How many videos are done before this one gets its turn."""
        with self.changed:
            everything = self.queue + self.later
            running = [r for r in self.active.values() if not r.yielding]  # one that makes room is about to stop
            return everything.index(key) + len(running) if key in everything else 0

    def add(self, conn, site, site_id):
        key = (site, site_id)
        with self.changed:
            run = self.active.get(key)
            if run and run.auto:  # now the user asks for it
                run.auto = run.yielding = False
                db.update_video(conn, db.add_video(conn, site, site_id), auto=0)
            if run and not run.stopping or key in self.queue:
                return
            if key in self.later:
                self.later.remove(key)
            video_id = db.add_video(conn, site, site_id)
            if db.find_video(conn, site, site_id)["state"] == "ready":
                return
            db.update_video(conn, video_id, state="queued", error=None, auto=0)
            self.queue.append(key)
            self._make_room()
            self.changed.notify_all()

    def add_later(self, conn, site, found, channel):
        """A video of a channel that the user selected: a new one, or the rest of a stream that was live."""
        key = (site, found.id)
        with self.changed:
            video = db.find_video(conn, *key)
            if video and video["state"] != "live" or key in self.active or key in self.queue or key in self.later:
                return
            published = datetime.fromtimestamp(found.published, timezone.utc).isoformat()
            db.update_video(conn, db.add_video(conn, *key), auto=1, state="queued", title=found.title, channel=channel,
                            duration_s=found.duration, published_at=published)
            self.later.append(key)
            self.published[key] = found.published
            self._newest_first()
            self.changed.notify_all()

    def forget_later(self, conn, keys):
        """Its channel is no longer selected. Only drops what has not been started."""
        with self.changed:
            for key in [k for k in self.later if k in keys]:
                video = db.find_video(conn, *key)
                if not db.transcribed_until(conn, video["id"]):
                    self.later.remove(key)
                    db.remove_video(conn, video["id"])

    def _newest_first(self):
        self.later.sort(key=lambda k: -self.published.get(k, 0))

    def sync_now(self, on):
        with self.changed:
            self.sync = on
            self.looking = self.looking or on
            self.changed.notify_all()

    @property
    def syncing(self):
        return self.sync and bool(self.later or self.looking or any(r.auto for r in list(self.active.values())))

    def settle(self):
        """Sync now ends when everything is done, so what comes later waits for the user to be away again."""
        with self.changed:
            self.sync = self.syncing

    def _make_room(self):
        for run in self.active.values():
            if run.auto and not run.stopping:
                run.yielding = True

    def _next_later(self):
        """The next automatic video that may start now. Those with captions do not need the graphics card."""
        if not self.later or self.queue or self.active or self.closing:
            return None
        settings = config.load()
        if presence.may_use_card(settings, self.sync):
            return self.later[0]
        return next((k for k in self.later if k[0] == "youtube" and settings.youtube_captions and k not in self.needs_card), None)

    def cancel(self, conn, site, site_id) -> bool:
        """False if there was nothing to cancel."""
        key = (site, site_id)
        with self.changed:
            self.following.pop(key, None)
            waiting = self.queue if key in self.queue else self.later
            if key in waiting:
                waiting.remove(key)
                db.update_video(conn, db.find_video(conn, site, site_id)["id"], state="cancelled")
                return True
            run = self.active.get(key)
            if run:
                run.stopping = True
                self._free(run)
                return True
        return False

    # ---------- keeping up with a live stream ----------

    def follow(self, key, on):
        with self.changed:
            if on and key not in self.following:
                self.following[key] = Following(ends=time.monotonic() + config.load().live_hours * 3600)
                self.changed.notify_all()
            elif not on:
                self.following.pop(key, None)

    def seen(self, key) -> bool:
        """The stream is still open in the browser. False if we do not keep up with it (any more)."""
        with self.changed:
            following = self.following.get(key)
            if following:
                following.seen = time.monotonic()
            return following is not None

    def next_update(self, key) -> int | None:
        """Seconds until the next one."""
        following = self.following.get(key)
        return max(0, round(following.due - time.monotonic())) if following else None

    def _keep_up(self, conn):
        now = time.monotonic()
        for key, f in list(self.following.items()):
            if now > f.ends or now - f.seen > SIGN_OF_LIFE:
                log.info("No longer keeping up with %s %s", *key)
                del self.following[key]
            elif now >= f.due and key not in self.active and key not in self.queue and key not in self.later:
                self.add(conn, *key)

    def _updated(self, conn, key, failed):
        """Plans the next update, or stops when the stream has ended."""
        f = self.following.get(key)
        if not f:
            return
        f.failures = f.failures + 1 if failed else 0
        f.due = time.monotonic() + config.load().live_minutes * 60
        video = db.find_video(conn, *key)
        if not video or f.failures >= MOST_FAILURES or not failed and not (video["state"] == "live" and video["live"]):
            log.info("Done keeping up with %s %s", *key)
            del self.following[key]

    # ---------- the models ----------

    def embedder(self):
        with self._embedder_lock:
            if self._embedder is None:
                self._embedder = make_embedder()
            return self._embedder

    def _get_transcriber(self, run, settings):
        with self.changed:
            if run.stopping or self.closing:
                raise Cancelled
            if run.auto and not presence.may_use_card(settings, self.sync):
                self.needs_card.add(run.key)
                run.yielding = True
                raise Cancelled
            if run.transcriber is None:
                run.transcriber = self.idle.pop() if self.idle else make_transcriber(settings)
            run.transcriber.settings = settings
            return run.transcriber

    @contextmanager
    def graphics_card_for_ai(self, step):
        """Never Whisper and an AI model at once: 8 GB is not enough. Transcribing pauses after its current part."""
        with self.changed:
            self.ai_searches += 1
        try:
            with self.changed:
                while any(run.transcribing for run in self.active.values()):
                    step("Pausing the transcription")
                    self.changed.wait(timeout=0.5)
                self._free_gpu()
            yield
        finally:
            with self.changed:
                self.ai_searches -= 1
                self.changed.notify_all()

    def _free(self, run):
        if run.transcriber:
            run.transcriber.close()
            run.transcriber = None

    def _free_gpu(self):
        for run in self.active.values():
            self._free(run)
        while self.idle:
            self.idle.pop().close()
        log.info("The graphics card is free")

    # ---------- the work ----------

    def _run(self):
        conn = self._connect()
        while not self.closing:
            run = None
            with self.changed:
                self._keep_up(conn)
                if not self._may_start() and not self._next_later():
                    self.changed.wait(timeout=5)
                if self._may_start():
                    run = Run(self.queue.pop(0))
                elif later := self._next_later():
                    self.later.remove(later)
                    run = Run(later, auto=True)
                if run:
                    self.active[run.key] = run
            if run:
                self._index(conn, run)
        conn.close()

    def _may_start(self):
        return bool(self.queue) and not self.closing and len(self.active) < config.load().at_once

    def _index(self, conn, run):
        site, site_id = run.key
        settings = config.load()
        busy = failed = False

        def progress(state, fraction):
            run.note(state, fraction)
            if run.stopping or run.yielding or self.closing:
                raise Cancelled

        try:
            index_video(conn, SITES[site], site_id, settings, lambda: Shared(self, run, settings),
                        self.embedder, progress)
        except Cancelled:
            log.info("Stopped %s %s", site, site_id)
            if self.closing or run.yielding and not run.stopping:  # not the user's choice, so continue it later
                db.update_video(conn, db.find_video(conn, site, site_id)["id"], state="queued")
        except Busy:  # the command line version is working; try again shortly
            busy = True
        except Exception:
            failed = True
            log.exception("Failed %s %s", site, site_id)
        if run.auto:
            self._automatic_done(conn, run, failed)
        with self.changed:
            if run.transcriber:  # keep it loaded for the next video, if there is one
                self.idle.append(run.transcriber)
                run.transcriber = None
            del self.active[run.key]
            if run.yielding and not run.stopping:
                self.later.insert(0, run.key)
            elif busy:
                if not run.stopping:
                    (self.later if run.auto else self.queue).insert(0, run.key)
            else:
                self._updated(conn, run.key, failed)
            if self.idle and (not (self.queue or self._next_later()) or self.closing or len(self.idle) + len(self.active) > settings.at_once):
                while self.idle:
                    self.idle.pop().close()
                if not self.active:
                    log.info("The graphics card is free")
            self.sync = self.syncing
            self.changed.notify_all()
        if busy:
            time.sleep(5)

    @staticmethod
    def _automatic_done(conn, run, failed):
        video = db.find_video(conn, *run.key)
        if failed and video and not db.transcribed_until(conn, video["id"]):
            db.remove_video(conn, video["id"])  # nobody asked for it, so no failure in the list. The next check tries again
        elif video and video["state"] == "ready":
            db.never_again(conn, *run.key)
