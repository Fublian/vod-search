"""Runs AI searches in the background, one at a time, so the panel can show progress and stop them."""
import json
import logging
import secrets
import threading
import time

from .. import config, db
from ..search.everywhere import describe_video
from ..search.text import search
from . import providers
from .base import AIError
from .find import all_lines, find, reading, related_words

log = logging.getLogger(__name__)
VERSION = 2  # raise it when answers to the same question would change
UNWATCHED = 120  # seconds. A search in many videos stops when the panel no longer asks how it goes
IN_A_ROW = 3     # so many videos may fail before we stop asking
OVERLAP = 60     # seconds that are read again when a live stream has grown, so nothing is cut in half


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
        self.done, self.total = 0, 1  # videos
        self.reading = None  # which one
        self.part = 0  # of that one, from 0 to 1
        self.began = None
        self.asked_at = time.monotonic()

    def left(self) -> float | None:
        """Seconds, from how fast the videos so far went."""
        if self.began is None or not self.done:
            return None
        return (time.monotonic() - self.began) / self.done * (self.total - self.done)

    def describe(self):
        return {"id": self.id, "state": self.state, "step": self.step, "result": self.result,
                "done": self.done, "total": self.total, "left": self.left(),
                "reading": self.reading, "fraction": (self.done + self.part) / self.total}


def asked(query, whole) -> list:
    """The same question to the same AI."""
    return [VERSION, *providers.in_use(), " ".join(query.lower().split()), whole]


def cache_key(conn, video, query, whole) -> str:
    # The 10 was once a setting. It stays, so answers from then are still found.
    return json.dumps([*asked(query, whole), db.transcribed_until(conn, video["id"]), 10])


def before_it_grew(conn, video, query, whole) -> tuple[float, dict] | None:
    """An answer from when less of this video was transcribed, and up to which second: a live stream goes on."""
    now, good, best = db.transcribed_until(conn, video["id"]), [asked(query, True)], None
    if not whole:
        good.append(asked(query, False))
    for row in conn.execute("SELECT question, answer FROM ai_answers WHERE video_id=?", (video["id"],)):
        *question, until, _ = json.loads(row["question"])
        if question in good and until < now and (best is None or until > best[0]):
            best = until, row["answer"]
    return best and (best[0], opened(best[1]))


def new_from(before) -> float:
    return max(0, before[0] - OVERLAP) if before else 0


def cached(conn, video, query, whole) -> dict | None:
    row = conn.execute("SELECT answer FROM ai_answers WHERE video_id=? AND question=?",
                       (video["id"], cache_key(conn, video, query, whole))).fetchone()
    return opened(row["answer"]) if row else None


def opened(stored) -> dict:
    answer, early = json.loads(stored), config.load().start_early_seconds
    for places in ("results", "left_out", "related", "chat_only"):
        for r in answer.get(places, ()):
            if r["match"] != "chat":  # that one starts before the viewers reacted
                r["seek_to"] = max(0, int(r["start"]) - early)
    return answer


def answered(conn, videos, query) -> tuple[list, list, int]:
    """What the AI said about these videos before, those it has not read for this subject, and the tokens for those."""
    found, unread, tokens = [], [], 0
    for video in videos:
        # An answer about everything is also good enough.
        answer = cached(conn, video, query, True) or cached(conn, video, query, False)
        if not answer:
            unread.append(video)
            tokens += reading(conn, video["id"], new_from(before_it_grew(conn, video, query, False)))
        elif answer["results"]:
            found.append(describe_video(conn, video, answer["results"]))
    return found, unread, tokens


def newest_first(videos) -> list:
    return sorted(videos, key=lambda v: -(v["published"] or 0))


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
        return self._start(self._one, site, site_id, query, whole)

    def start_many(self, query, found, unread) -> Search:
        """found: what is known already, unread: (site, id) of the other videos."""
        return self._start(self._many, query, found, unread)

    def _start(self, work, *args) -> Search:
        with self.lock:
            self._stop(self.latest)
            mine = self.latest = Search()
        threading.Thread(target=self._run, args=(mine, work, *args), daemon=True).start()
        return mine

    def get(self, search_id) -> Search | None:
        latest = self.latest
        if not latest or latest.id != search_id:
            return None
        latest.asked_at = time.monotonic()
        return latest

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

    def _run(self, mine, work, *args):
        def step(text):
            mine.step = text
            if mine.stopping:
                raise Stopped

        conn = db.connect(config.data_dir() / "library.db")
        try:
            with self.running:  # an older search may still be cleaning up
                step("Starting")
                work(mine, conn, step, *args)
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

    def _one(self, mine, conn, step, site, site_id, query, whole):
        video = db.find_video(conn, site, site_id)
        settings, embedder = config.load(), self.jobs.embedder()
        result = search(conn, video, query, settings, embedder)
        key = cache_key(conn, video, query, whole)
        try:
            found = self._with_ai(mine, step, lambda provider: read_new(conn, video, query, settings, embedder, provider, whole, step=step))
        except AIError as e:
            if mine.stopping:
                raise Stopped from None
            log.warning("AI search failed: %s", e)
            mine.result = {**result, "ai": False, "notice": f"{str(e).rstrip('. ')}. These are the word matches instead."}
        else:
            mine.result = combine(result, found, whole, conn, video)
            remember(conn, video, key, mine.result)

    def _many(self, mine, conn, step, query, found, unread):
        """One video after the other. Each answer is remembered, so nothing is read twice, also after stopping."""
        settings, embedder = config.load(), self.jobs.embedder()
        mine.total, failed = len(unread), []
        mine.result = {"videos": newest_first(found), "notice": ""}

        def watched(text):
            if time.monotonic() - mine.asked_at > UNWATCHED:
                log.info("Nobody is looking at this search any more")
                raise Stopped
            step(text)

        def work(provider):
            watched("Thinking of related words")
            extra = related_words(provider, query)
            mine.began, in_a_row = time.monotonic(), 0
            for number, (site, site_id) in enumerate(unread, 1):
                watched(f"Reading video {number} of {mine.total}")
                mine.part = 0
                video = db.find_video(conn, site, site_id)
                if video:  # not deleted in the meantime
                    mine.reading = {"title": video["title"], "channel": video["channel"], "site": site}
                    try:
                        key = cache_key(conn, video, query, False)
                        places = read_new(conn, video, query, settings, embedder, provider, False, step=lambda text: watched(mine.step), extra=extra,
                                      read=lambda fraction: setattr(mine, "part", fraction))
                        answer = combine(search(conn, video, query, settings, embedder), places, False, conn, video)
                        remember(conn, video, key, answer)
                        in_a_row = 0
                        if places:
                            mine.result = {**mine.result, "videos": newest_first(
                                [*mine.result["videos"], describe_video(conn, video, places)])}
                    except AIError:
                        in_a_row += 1
                        failed.append(video["id"])
                        if mine.stopping or in_a_row == IN_A_ROW:
                            raise
                mine.part, mine.done = 0, number

        try:
            self._with_ai(mine, step, work)
        except AIError as e:
            if mine.stopping:
                raise Stopped from None
            log.warning("AI search in many videos failed: %s", e)
            mine.result = {**mine.result, "notice": f"{str(e).rstrip('. ')}. The search stopped there."}
        else:
            if failed:
                mine.result = {**mine.result, "notice": f"The AI gave no usable answer about {len(failed)} of these videos."}

    def _with_ai(self, mine, step, ask):
        """Starts the AI, and closes it again whatever happens."""
        def work():
            step("Starting the AI")
            provider = providers.make()
            with self.lock:
                mine.provider = provider
            try:
                step("Starting the AI")  # stopped just before we could be closed
                if hasattr(provider, "wait_until_ready"):
                    provider.wait_until_ready()
                return ask(provider)
            finally:
                provider.close()
                mine.provider = None

        if providers.in_use()[0] != providers.LOCAL:
            return work()
        with self.jobs.graphics_card_for_ai(step):
            return work()


def read_new(conn, video, query, settings, embedder, provider, whole, **options) -> list[dict]:
    """The places in a video. What this AI read earlier for the same question is not read again."""
    before = before_it_grew(conn, video, query, whole)
    places = find(conn, video, query, settings, embedder, provider, whole, since=new_from(before), **options)
    return join(before[1]["results"], places) if before else places


def join(old, new) -> list[dict]:
    """Two lists of places. One that goes on where the other stopped becomes one place."""
    out = []
    for place in sorted([*old, *new], key=lambda r: r["start"]):
        last = out[-1] if out else None
        if not last or place["start"] - last["end"] >= 20:
            out.append(dict(place))
            continue
        if place["confidence"] == "strong" != last["confidence"]:
            last.update(confidence="strong", summary=place["summary"], quotes=place["quotes"])
        last["end"] = max(last["end"], place["end"])
    return out


def remember(conn, video, key, answer):
    """Takes the place of answers to the same question from when less was transcribed."""
    same = json.loads(key)[:-2]
    with conn:
        for row in conn.execute("SELECT question FROM ai_answers WHERE video_id=?", (video["id"],)).fetchall():
            if json.loads(row["question"])[:-2] == same:
                conn.execute("DELETE FROM ai_answers WHERE video_id=? AND question=?", (video["id"], row["question"]))
        conn.execute("INSERT OR REPLACE INTO ai_answers VALUES (?, ?, ?)", (video["id"], key, json.dumps(answer)))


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
