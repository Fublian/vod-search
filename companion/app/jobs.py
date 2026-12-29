"""One worker that transcribes queued videos, one at a time. The models stay loaded between jobs."""
import gc
import logging
import threading
import time

from . import config, db
from .pipeline import Busy, Cancelled, index_video
from .sites import SITES

log = logging.getLogger(__name__)
UNLOAD_AFTER = 5 * 60  # give the video memory back to games


def make_transcriber(settings):
    from .transcribe.faster_whisper import FasterWhisper
    return FasterWhisper(settings)


def make_embedder():
    from .search.embed import Embedder
    return Embedder()


class Jobs:
    def __init__(self):
        self.changed = threading.Condition()
        self.queue = []          # (site, id), the first one is next
        self.active = None
        self.fraction = 0.0      # of the current state
        self.stop_active = False
        self.closing = False
        self.transcriber = None
        self.transcriber_used = 0.0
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
                return True
        return False

    def embedder(self):
        with self._embedder_lock:
            if self._embedder is None:
                self._embedder = make_embedder()
            return self._embedder

    def _get_transcriber(self, settings):
        if self.transcriber is None:
            self.transcriber = make_transcriber(settings)
        self.transcriber.settings = settings
        return self.transcriber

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
            if self.active is None:
                if self.transcriber and time.monotonic() - self.transcriber_used > UNLOAD_AFTER:
                    self.transcriber = None
                    gc.collect()
                    log.info("Unloaded the speech model")
                continue
            self._index(conn)
        conn.close()

    def _index(self, conn):
        site, site_id = self.active
        settings = config.load()
        try:
            index_video(conn, SITES[site], site_id, settings, lambda: self._get_transcriber(settings),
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
        self.transcriber_used = time.monotonic()
        with self.changed:
            self.active = None
