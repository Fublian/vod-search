"""Runs AI searches in the background, one at a time, so the panel can show progress and stop them."""
import json
import logging
import secrets
import threading

from .. import config, db
from ..search.text import search
from . import providers
from .base import AIError
from .find import all_lines, find

log = logging.getLogger(__name__)
VERSION = 2  # raise it when answers to the same question would change


class Stopped(Exception):
    pass


class Search:
    def __init__(self):
        self.id = secrets.token_hex(8)
        self.state = "working"  # done, failed or stopped
        self.step = "Starting"
        self.result = None
        self.stopping = False
        self.provider = None

    def describe(self):
        return {"id": self.id, "state": self.state, "step": self.step, "result": self.result}


def cache_key(conn, video, query, whole) -> str:
    return json.dumps([VERSION, *providers.in_use(), " ".join(query.lower().split()), whole,
                       db.transcribed_until(conn, video["id"]), config.load().start_early_seconds])


def cached(conn, video, query, whole) -> dict | None:
    row = conn.execute("SELECT answer FROM ai_answers WHERE video_id=? AND question=?",
                       (video["id"], cache_key(conn, video, query, whole))).fetchone()
    return json.loads(row["answer"]) if row else None


class Searches:
    def __init__(self, jobs):
        self.jobs = jobs
        self.lock = threading.Lock()   # guards self.latest
        self.running = threading.Lock()
        self.latest = None

    @property
    def busy(self):
        return self.latest is not None and self.latest.state == "working"

    @property
    def local_pid(self):
        """The process of the local AI, while it exists."""
        provider = self.latest and self.latest.provider
        return getattr(provider, "pid", None)

    def start(self, site, site_id, query, whole) -> Search:
        with self.lock:
            self._stop(self.latest)
            mine = self.latest = Search()
        threading.Thread(target=self._run, args=(mine, site, site_id, query, whole), daemon=True).start()
        return mine

    def get(self, search_id) -> Search | None:
        latest = self.latest
        return latest if latest and latest.id == search_id else None

    def stop(self, search_id=None):
        with self.lock:
            if search_id is None or self.get(search_id):
                self._stop(self.latest)

    @staticmethod
    def _stop(old):
        if old and old.state == "working":
            old.stopping = True
            if old.provider:
                old.provider.close()

    def _run(self, mine, site, site_id, query, whole):
        def step(text):
            mine.step = text
            if mine.stopping:
                raise Stopped

        conn = db.connect(config.data_dir() / "library.db")
        try:
            with self.running:  # an older search may still be cleaning up
                step("Starting")
                video = db.find_video(conn, site, site_id)
                settings, embedder = config.load(), self.jobs.embedder()
                result = search(conn, video, query, settings, embedder)
                key = cache_key(conn, video, query, whole)
                try:
                    found = self._ask(mine, conn, video, query, settings, embedder, whole, step)
                except AIError as e:
                    if mine.stopping:
                        raise Stopped from None
                    log.warning("AI search failed: %s", e)
                    mine.result = {**result, "ai": False, "notice": f"{str(e).rstrip('. ')}. These are the word matches instead."}
                else:
                    mine.result = combine(result, found, whole, conn, video)
                    with conn:
                        conn.execute("INSERT OR REPLACE INTO ai_answers VALUES (?, ?, ?)",
                                     (video["id"], key, json.dumps(mine.result)))
                mine.state = "done"
        except Stopped:
            mine.state = "stopped"
        except Exception as e:
            if mine.stopping:
                mine.state = "stopped"
            else:
                log.exception("AI search failed")
                mine.step, mine.state = f"The search failed: {type(e).__name__}", "failed"
        finally:
            conn.close()

    def _ask(self, mine, conn, video, query, settings, embedder, whole, step):
        def work():
            step("Starting the AI")
            provider = providers.make()
            with self.lock:
                mine.provider = provider
            try:
                step("Starting the AI")  # stopped just before we could be closed
                if hasattr(provider, "wait_until_ready"):
                    provider.wait_until_ready()
                return find(conn, video, query, settings, embedder, provider, whole, step)
            finally:
                provider.close()
                mine.provider = None

        if providers.in_use()[0] != providers.LOCAL:
            return work()
        with self.jobs.graphics_card_for_ai(step):
            return work()


def combine(text, found, whole, conn, video) -> dict:
    """The AI's places first. Where the word is said but the AI saw nothing, the user can judge."""
    left_out = [r for r in text["results"]
                if not any(r["start"] <= f["end"] + 15 and r["end"] >= f["start"] - 15 for f in found)]
    chat = [c for c in text["chat_only"]
            if not any(c["start"] - 60 < f["end"] and c["end"] + 5 > f["start"] for f in found)]
    sure = any(f["confidence"] == "strong" for f in found)
    lines = all_lines(conn, video["id"])
    words = sum(len(line["text"].split()) for line in lines)
    return {**text, "ai": True, "whole": whole, "results": found, "left_out": left_out, "related": [], "chat_only": chat,
            "outcome": "found" if sure else "possible" if found else "chat_only" if chat and not left_out else "not_found",
            "words": words}
