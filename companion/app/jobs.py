"""Transcribes queued videos: one at a time, or more if the user chose that. Also keeps up with live streams."""
import logging
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field

from . import config, db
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
        conn = self._connect()
        for row in conn.execute("SELECT site, site_id FROM videos "
                                "WHERE state IN ('queued', 'downloading', 'transcribing') ORDER BY id"):
            self.queue.append((row["site"], row["site_id"]))
        conn.close()
        for thread in self.threads:
            thread.start()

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
        return bool(self.active or self.queue or self.following)

    @property
    def transcribers(self):
        """Everything that has graphics memory."""
        with self.changed:
            return [r.transcriber for r in self.active.values() if r.transcriber] + self.idle

    def ahead(self, key) -> int:
        """How many videos are done before this one gets its turn."""
        with self.changed:
            return self.queue.index(key) + len(self.active) if key in self.queue else 0

    def add(self, conn, site, site_id):
        key = (site, site_id)
        with self.changed:
            run = self.active.get(key)
            if run and not run.stopping or key in self.queue:
                return
            video_id = db.add_video(conn, site, site_id)
            if db.find_video(conn, site, site_id)["state"] == "ready":
                return
            db.update_video(conn, video_id, state="queued", error=None)
            self.queue.append(key)
            self.changed.notify_all()

    def cancel(self, conn, site, site_id) -> bool:
        """False if there was nothing to cancel."""
        key = (site, site_id)
        with self.changed:
            self.following.pop(key, None)
            if key in self.queue:
                self.queue.remove(key)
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
            elif now >= f.due and key not in self.active and key not in self.queue:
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
                if not self._may_start():
                    self.changed.wait(timeout=5)
                if self._may_start():
                    run = Run(self.queue.pop(0))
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
            if run.stopping or self.closing:
                raise Cancelled

        try:
            index_video(conn, SITES[site], site_id, settings, lambda: Shared(self, run, settings),
                        self.embedder, progress)
        except Cancelled:
            log.info("Stopped %s %s", site, site_id)
            if self.closing:  # not the user's choice, so continue it next time
                db.update_video(conn, db.find_video(conn, site, site_id)["id"], state="queued")
        except Busy:  # the command line version is working; try again shortly
            busy = True
        except Exception:
            failed = True
            log.exception("Failed %s %s", site, site_id)
        with self.changed:
            if run.transcriber:  # keep it loaded for the next video, if there is one
                self.idle.append(run.transcriber)
                run.transcriber = None
            del self.active[run.key]
            if busy:
                if not run.stopping:
                    self.queue.insert(0, run.key)
            else:
                self._updated(conn, run.key, failed)
            if self.idle and (not self.queue or self.closing or len(self.idle) + len(self.active) > settings.at_once):
                while self.idle:
                    self.idle.pop().close()
                if not self.active:
                    log.info("The graphics card is free")
            self.changed.notify_all()
        if busy:
            time.sleep(5)
