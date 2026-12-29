"""One worker that transcribes queued videos, one at a time."""
import logging
import threading
import time
from contextlib import contextmanager

from . import config, db
from .pipeline import Busy, index_video
from .sites import SITES
from .transcribe.base import Cancelled

log = logging.getLogger(__name__)


def make_transcriber(settings):
    from .transcribe.worker import WorkerTranscriber
    return WorkerTranscriber(settings)


def make_embedder():
    from .search.embed import Embedder
    return Embedder()


class Shared:
    """The transcriber as the pipeline sees it. Between two parts it makes room for an AI search."""

    def __init__(self, jobs, settings):
        self.jobs, self.settings = jobs, settings
        self.name = jobs._get_transcriber(settings).name

    def transcribe(self, sound):
        jobs = self.jobs
        with jobs.changed:
            while jobs.ai_searches and not (jobs.stop_active or jobs.closing):
                jobs.changed.wait(timeout=1)
            transcriber = jobs._get_transcriber(self.settings)
            jobs.transcribing = True
        try:
            return transcriber.transcribe(sound)
        finally:
            with jobs.changed:
                jobs.transcribing = False
                jobs.changed.notify_all()


class Jobs:
    def __init__(self):
        self.changed = threading.Condition()
        self.transcribing = False  # a part is on the graphics card right now
        self.ai_searches = 0       # that use or wait for the graphics card
        self.queue = []          # (site, id), the first one is next
        self.active = None
        self.fraction = 0.0      # of the current state
        self.stop_active = False
        self.closing = False
        self.transcriber = None  # exists only while the graphics card is in use
        self._embedder = None
        self._embedder_lock = threading.Lock()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        """Also continues what was unfinished when the companion last stopped."""
        conn = self._connect()
        for row in conn.execute("SELECT site, site_id FROM videos "
                                "WHERE state IN ('queued', 'downloading', 'transcribing') ORDER BY id"):
            self.queue.append((row["site"], row["site_id"]))
        conn.close()
        self.thread.start()

    def close(self):
        with self.changed:
            self.closing = True
            self._free_gpu()
            self.changed.notify_all()

    @staticmethod
    def _connect():
        return db.connect(config.data_dir() / "library.db")

    @property
    def busy(self):
        return self.active is not None or bool(self.queue)

    def add(self, conn, site, site_id):
        key = (site, site_id)
        with self.changed:
            if key == self.active and not self.stop_active or key in self.queue:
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
            if key in self.queue:
                self.queue.remove(key)
                db.update_video(conn, db.find_video(conn, site, site_id)["id"], state="cancelled")
                return True
            if key == self.active:
                self.stop_active = True
                self._free_gpu()
                return True
        return False

    def embedder(self):
        with self._embedder_lock:
            if self._embedder is None:
                self._embedder = make_embedder()
            return self._embedder

    def _get_transcriber(self, settings):
        with self.changed:
            if self.stop_active or self.closing:
                raise Cancelled
            if self.transcriber is None:
                self.transcriber = make_transcriber(settings)
            self.transcriber.settings = settings
            return self.transcriber

    @contextmanager
    def graphics_card_for_ai(self, step):
        """Never two models at once: 8 GB is not enough. Transcribing pauses after its current part."""
        with self.changed:
            self.ai_searches += 1
        try:
            with self.changed:
                while self.transcribing:
                    step("Pausing the transcription")
                    self.changed.wait(timeout=0.5)
                self._free_gpu()
            yield
        finally:
            with self.changed:
                self.ai_searches -= 1
                self.changed.notify_all()

    def _free_gpu(self):
        if self.transcriber:
            self.transcriber.close()
            self.transcriber = None
            log.info("The graphics card is free")

    def _progress(self, state, fraction):
        self.fraction = fraction
        if self.stop_active or self.closing:
            raise Cancelled

    def _run(self):
        conn = self._connect()
        while not self.closing:
            with self.changed:
                if not self.queue:
                    self.changed.wait(timeout=5)
                if self.queue and not self.closing:
                    self.active, self.fraction, self.stop_active = self.queue.pop(0), 0.0, False
            if self.active is not None:
                self._index(conn)
        conn.close()

    def _index(self, conn):
        site, site_id = self.active
        settings = config.load()
        try:
            index_video(conn, SITES[site], site_id, settings, lambda: Shared(self, settings),
                        self.embedder, self._progress)
        except Cancelled:
            log.info("Stopped %s %s", site, site_id)
            if self.closing:  # not the user's choice, so continue it next time
                db.update_video(conn, db.find_video(conn, site, site_id)["id"], state="queued")
        except Busy:  # the command line version is working; try again shortly
            with self.changed:
                self.queue.insert(0, self.active)
                self.active = None
            time.sleep(5)
        except Exception:
            log.exception("Failed %s %s", site, site_id)
        with self.changed:
            self.active = None
            if not self.queue:
                self._free_gpu()
