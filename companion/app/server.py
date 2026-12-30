"""The companion: a local API for the browser extension. Start with: python -m app.server"""
import hmac
import logging
import logging.handlers
import re
import secrets
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import auto, config, db, gpu, presence
from .ai import providers
from .ai.base import AIError
from .ai.find import EXPAND, Terms
from .ai.install import Installer
from .ai.searches import Searches, answered, cached, newest_first
from .chat import ChatDownloads
from .jobs import Jobs
from .pipeline import remove
from .search.everywhere import choose, describe_choice, ended, published, search_all
from .search.keyword import terms
from .search.text import search
from .sites import SITES
from .sites.base import SiteError
from .transcript import lines

VERSION = "0.1.0"
# The launcher compares this with the files, to replace a companion that still runs older code.
CODE = max(p.stat().st_mtime_ns for p in Path(__file__).parent.rglob("*.py"))
PORT = 8765
ORIGIN = "chrome-extension://gkkmkhblfgenmiginhkllfidiendpiih"
IDLE_EXIT = 30 * 60
UNUSED_EXIT = 3 * 60  # when it was only started to look for new videos, and there are none
log = logging.getLogger(__name__)


class VideoKey(BaseModel):
    site: str = Field(max_length=20)
    id: str = Field(max_length=80)


class AddRequest(VideoKey):
    again: bool = False  # throw the transcript away and use speech recognition, not captions


class LiveRequest(VideoKey):
    on: bool


class SearchRequest(VideoKey):
    query: str = Field(min_length=1, max_length=200)


class ChannelName(BaseModel):
    site: str = Field(max_length=20)
    login: str = Field(max_length=100)
    name: str = Field(default="", max_length=100)


class ReadChannel(BaseModel):
    """Read from a page, so the name may have more around it. One odd name must not stop the others."""
    site: str = Field(max_length=20)
    login: str = Field(max_length=1000)
    name: str = Field(default="", max_length=10_000)


class ChannelImport(BaseModel):
    channels: list[ReadChannel] = Field(max_length=3000)


class ChannelChange(ChannelName):
    on: bool


class SyncRequest(BaseModel):
    on: bool


class SearchedChannel(BaseModel):
    site: str = Field(max_length=20)
    channel: str = Field(max_length=200)


class SearchAllRequest(BaseModel):
    query: str = Field(min_length=1, max_length=200)
    channels: list[SearchedChannel] = Field(default=[], max_length=1000)  # none means all
    since: float | None = None  # Unix times. until itself is no longer included
    until: float | None = None


class AISearchAllRequest(SearchAllRequest):
    query: str = Field(default="", max_length=200)  # empty: only what it would take
    start: bool = False  # otherwise only say what is known already, and what the rest would take


class AISearchRequest(SearchRequest):
    whole: bool = False
    cached_only: bool = False


class AISettings(BaseModel):
    key: str | None = Field(default=None, max_length=500)
    model: str | None = Field(default=None, max_length=200)
    url: str | None = Field(default=None, max_length=300)
    activate: bool = False


class SettingChange(BaseModel):
    name: str = Field(max_length=40)
    value: str | int | bool


def get_token() -> str:
    """The launcher creates it; this is for running the companion by hand."""
    path = config.data_dir() / "token.txt"
    try:
        with open(path, "x") as f:
            f.write(secrets.token_urlsafe(32))
    except FileExistsError:
        pass
    return path.read_text().strip()


def checked(site, video_id):
    if site not in SITES or not SITES[site].valid_id(video_id):
        raise HTTPException(400, "That is not a video this program supports")
    return site, video_id


def checked_channel(site, login) -> tuple[str, str]:
    if site in SITES and not (site == "youtube" and login.startswith("UC")):  # those IDs have capitals that matter
        login = login.lower()
    if site not in SITES or not re.fullmatch(SITES[site].logins, login):
        raise HTTPException(400, "That is not the name of a channel")
    return site, login


def visible_state(video) -> str:
    """An automatic video that nobody asked for waits, possibly for hours. That is not the queue."""
    return "waiting" if video["auto"] and video["state"] == "queued" else video["state"]


def describe(conn, jobs, chat, site, video_id) -> dict:
    video = db.find_video(conn, site, video_id)
    if not video:
        return {"site": site, "id": video_id, "state": "not_indexed"}
    state = visible_state(video)
    key = (site, video_id)
    run = jobs.active.get(key)
    until = db.transcribed_until(conn, video["id"])
    said_at = video["began_at"] + until if video["live"] and video["began_at"] and until else None
    return {"site": site, "id": video_id, "state": state, "title": video["title"], "channel": video["channel"],
            "published": published(video), "error": video["error"], "source": video["transcript_source"], "progress": round(run.fraction, 3) if run else 0,
            "left": run.seconds_left() if run else None, "stopping": run is not None and run.stopping, "ahead": jobs.ahead(key),
            "auto": bool(video["auto"]), "live": bool(video["live"]), "keep_up": key in jobs.following, "next_update": jobs.next_update(key),
            "coverage": db.coverage(conn, video), "until": until, "said_at": said_at, "chat": chat.describe(conn, video)}


def create_app(jobs: Jobs, token: str, stop=lambda: None) -> FastAPI:
    searches, installer, chat = Searches(jobs), Installer(), ChatDownloads()
    looking = auto.Auto(jobs)

    def close():
        looking.close()
        searches.stop()
        installer.stop()
        chat.close()
        jobs.close()

    @asynccontextmanager
    async def lifespan(app):
        jobs.start()
        looking.thread.start()
        yield
        close()

    app = FastAPI(title="VOD Search", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.last_used = time.monotonic()
    app.state.busy = lambda: jobs.busy or searches.busy or installer.busy or chat.busy

    @app.exception_handler(AIError)
    async def ai_problem(request, error):
        return JSONResponse({"detail": str(error)}, 400)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        """Only our own extension may talk to this program, not every website you visit."""
        origin = request.headers.get("origin")  # Chrome leaves it out for some requests
        sent = request.headers.get("authorization", "")
        if request.headers.get("host") != f"127.0.0.1:{PORT}" or origin not in (None, ORIGIN):
            return JSONResponse({"detail": "Not allowed"}, 403)
        if not hmac.compare_digest(sent.encode(), f"Bearer {token}".encode()):
            return JSONResponse({"detail": "Wrong token"}, 401)
        if request.url.path not in ("/v1/status", "/v1/live/seen"):  # the browser asks these all the time
            app.state.last_used = time.monotonic()
        return await call_next(request)

    def connection():
        return db.connect(config.data_dir() / "library.db")

    @app.get("/health")
    def health():
        return {"app": "vod-search", "version": VERSION, "code": CODE}

    @app.get("/v1/status")
    def status():
        transcribers, local_ai = jobs.transcribers, searches.local_pid
        used_for = "ai" if local_ai else "transcribing" if transcribers else None
        return {"gpu_in_use": used_for is not None, "used_for": used_for,
                "gpu_gb": gpu.memory_gb([local_ai, *(getattr(t, "pid", None) for t in transcribers)]),
                "gpu_total_gb": gpu.total_gb(), "at_once": config.load().at_once,
                "active": [{"site": site, "id": video_id} for site, video_id in list(jobs.active)],
                "automatic": sum(1 for run in list(jobs.active.values()) if run.auto),
                "queued": len(jobs.queue)}

    @app.post("/v1/stop")
    def stop_program():
        """Closes the companion. A video that was being transcribed continues the next time."""
        close()
        stop()
        return {"stopped": True}

    @app.get("/v1/channels")
    def channels():
        """Those the user follows or added, and what happens with the selected ones."""
        conn = connection()
        try:
            return auto.describe(conn, jobs)
        finally:
            conn.close()

    @app.post("/v1/channels/import")
    def import_channels(request: ChannelImport):
        """Only adds names to the list. None is selected."""
        wanted = []
        for c in request.channels:
            try:
                wanted.append((*checked_channel(c.site, c.login), " ".join(c.name.split())[:100] or c.login))
            except HTTPException:
                pass  # they were read from a page, so one may be something else
        conn = connection()
        try:
            with conn:
                before = conn.total_changes
                conn.executemany("INSERT INTO channels(site, login, name) VALUES (?, ?, ?) ON CONFLICT DO NOTHING", wanted)
                added = conn.total_changes - before
            return {**auto.describe(conn, jobs), "added": added}
        finally:
            conn.close()

    @app.post("/v1/channels")
    def add_channel(request: ChannelName):
        """One by name. The site is asked whether it exists."""
        site, login = checked_channel(request.site, request.login)
        try:
            found = SITES[site].recent(login)
        except SiteError as e:
            raise HTTPException(502, str(e).replace(" It is tried again later.", " Try again in a moment.")) from None
        if found is None:
            raise HTTPException(404, "There is no channel with this name")
        conn = connection()
        try:
            with conn:
                conn.execute("INSERT INTO channels(site, login, name) VALUES (?, ?, ?) ON CONFLICT DO UPDATE SET name=excluded.name", (site, login, found[0]))
            return {**auto.describe(conn, jobs), "added": 1}
        finally:
            conn.close()

    @app.put("/v1/channels")
    def select_channel(request: ChannelChange):
        """Whether new videos of this channel are transcribed automatically."""
        site, login = checked_channel(request.site, request.login)
        conn = connection()
        try:
            auto.select(conn, jobs, site, login, request.on)
            if request.on:
                looking.wake.set()
            return auto.describe(conn, jobs)
        finally:
            conn.close()

    @app.put("/v1/sync")
    def sync(request: SyncRequest):
        """The user does not want to wait until they are away."""
        conn = connection()
        try:
            auto.sync(conn, jobs, looking, request.on)
            return auto.describe(conn, jobs)
        finally:
            conn.close()

    @app.delete("/v1/channels/{site}/{login}")
    def forget_channel(site: str, login: str):
        """Its transcripts stay."""
        site, login = checked_channel(site, login)
        conn = connection()
        try:
            auto.select(conn, jobs, site, login, False)
            with conn:
                conn.execute("DELETE FROM channels WHERE site=? AND login=?", (site, login))
            return auto.describe(conn, jobs)
        finally:
            conn.close()

    @app.get("/v1/channels/{site}/{login}")
    def channel(site: str, login: str):
        """For the page of a channel: is it live, and which VOD is being made of it?"""
        if site not in ("twitch", "kick") or not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", login):
            raise HTTPException(400, "That is not a channel this program supports")
        try:
            live, vod = SITES[site].live_vod(login.lower())
        except SiteError as e:
            raise HTTPException(502, str(e)) from None
        return {"live": live, "id": vod}

    @app.get("/v1/videos")
    def library():
        """Every video, the last one added first. Without the automatic ones that have not been started."""
        conn = connection()
        try:
            return [{"site": v["site"], "id": v["site_id"], "title": v["title"], "channel": v["channel"], "state": visible_state(v),
                     "live": bool(v["live"]), "duration": v["duration_s"], "percent": percent, "published": published(v), "ended": ended(v)}
                    for v in conn.execute("SELECT * FROM videos ORDER BY id DESC").fetchall()
                    for percent in [db.coverage(conn, v)["percent"]] if percent or visible_state(v) != "waiting"]
        finally:
            conn.close()

    @app.post("/v1/videos")
    def add(key: AddRequest):
        site, video_id = checked(key.site, key.id)
        conn = connection()
        try:
            if key.again and (site, video_id) not in jobs.active:
                video = db.find_video(conn, site, video_id)
                if video:
                    jobs.cancel(conn, site, video_id)
                    remove(conn, video)
                db.update_video(conn, db.add_video(conn, site, video_id), transcript_source="whisper")
            jobs.add(conn, site, video_id)
            chat.want(conn, db.find_video(conn, site, video_id))
            return describe(conn, jobs, chat, site, video_id)
        finally:
            conn.close()

    @app.put("/v1/live")
    def keep_up(request: LiveRequest):
        """Brings a live stream up to date every few minutes, until it ends or the browser no longer shows it."""
        key = checked(request.site, request.id)
        conn = connection()
        try:
            video = db.find_video(conn, *key)
            if request.on and not (video and video["live"]):
                raise HTTPException(409, "This is not a live stream")
            jobs.follow(key, request.on)
            return describe(conn, jobs, chat, *key)
        finally:
            conn.close()

    @app.post("/v1/live/seen")
    def still_open(request: VideoKey):
        return {"keep_up": jobs.seen(checked(request.site, request.id))}

    @app.get("/v1/videos/{site}/{video_id}")
    def video_status(site: str, video_id: str):
        checked(site, video_id)
        conn = connection()
        try:
            return describe(conn, jobs, chat, site, video_id)
        finally:
            conn.close()

    @app.delete("/v1/videos/{site}/{video_id}")
    def cancel_or_remove(site: str, video_id: str):
        """Cancels a running job. If nothing is running, deletes the transcript."""
        checked(site, video_id)
        conn = connection()
        try:
            video = db.find_video(conn, site, video_id)
            chat.cancel(site, video_id)
            waited = (site, video_id) in jobs.later
            if video and (not jobs.cancel(conn, site, video_id) or waited):
                remove(conn, video)
                db.never_again(conn, site, video_id)
            return describe(conn, jobs, chat, site, video_id)
        finally:
            conn.close()

    @app.get("/v1/videos/{site}/{video_id}/transcript")
    def transcript(site: str, video_id: str, after: int = 0):
        checked(site, video_id)
        conn = connection()
        try:
            video = db.find_video(conn, site, video_id)
            if not video:
                raise HTTPException(404, "This video has not been transcribed yet")
            return lines(conn, video["id"], after)
        finally:
            conn.close()

    @app.post("/v1/search")
    def find(request: SearchRequest):
        site, video_id = checked(request.site, request.id)
        conn = connection()
        try:
            video = db.find_video(conn, site, video_id)
            if not video or not db.transcribed_until(conn, video["id"]):
                raise HTTPException(409, "This video has not been transcribed yet")
            chat.want(conn, video)  # also for videos from before we used chat
            return search(conn, video, request.query, config.load(), jobs.embedder())
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        finally:
            conn.close()

    @app.post("/v1/search/all")
    def find_everywhere(request: SearchAllRequest):
        """In all videos, or those of some channels and dates. Words only: quick, and without AI."""
        conn = connection()
        try:
            return search_all(conn, request.query, [(c.site, c.channel) for c in request.channels], request.since, request.until,
                              config.load(), jobs.embedder())
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        finally:
            conn.close()

    @app.post("/v1/ai/search")
    def ai_search(request: AISearchRequest):
        """Starts a search. cached_only never starts one: it returns an earlier answer or nothing."""
        site, video_id = checked(request.site, request.id)
        conn = connection()
        try:
            video = db.find_video(conn, site, video_id)
            if not video or not db.transcribed_until(conn, video["id"]):
                raise HTTPException(409, "This video has not been transcribed yet")
            if not request.cached_only:
                chat.want(conn, video)
            if not terms(request.query):
                raise HTTPException(400, "Type a subject to search for")
            # An answer about everything is also good enough when only the likely parts were asked for.
            earlier = cached(conn, video, request.query, True) or (
                None if request.whole else cached(conn, video, request.query, False))
        finally:
            conn.close()
        if earlier or request.cached_only:
            return {"id": "", "state": "done" if earlier else "none", "step": "", "result": earlier}
        return searches.start(site, video_id, request.query, request.whole).describe()

    @app.post("/v1/ai/search/all")
    def ai_search_everywhere(request: AISearchAllRequest):
        """The normal AI search in many videos, one by one. It takes long or costs money, so without start it only says so."""
        if (request.query or request.start) and not terms(request.query):
            raise HTTPException(400, "Type a subject to search for")
        conn = connection()
        try:
            videos, undated, waiting = choose(conn, [(c.site, c.channel) for c in request.channels], request.since, request.until)
            found, unread, tokens = answered(conn, videos, request.query)
        finally:
            conn.close()
        about = {**describe_choice(videos, undated, waiting), "unread": len(unread), "tokens": tokens, "ai": providers.describe_active()}
        if not request.start or not unread:
            return {**about, "id": "", "state": "done", "step": "", "result": {"videos": newest_first(found), "notice": ""}}
        if not about["ai"]["ready"]:
            raise HTTPException(409, "Set up an AI in Settings first")
        return {**about, **searches.start_many(request.query, found, [(v["site"], v["site_id"]) for v in unread]).describe()}

    @app.get("/v1/ai/search/{search_id}")
    def ai_search_status(search_id: str):
        found = searches.get(search_id)
        if not found:
            raise HTTPException(404, "That search was replaced by a newer one")
        return found.describe()

    @app.delete("/v1/ai/search/{search_id}")
    def stop_ai_search(search_id: str):
        searches.stop(search_id)
        return {"stopped": True}

    def ai():
        return {**providers.describe(), "local": installer.describe()}

    @app.get("/v1/ai")
    def ai_settings():
        """Says whether a key is stored, never what it is."""
        return ai()

    @app.post("/v1/ai/local")
    def install_local():
        installer.start()
        return ai()

    @app.delete("/v1/ai/local")
    def stop_or_remove_local():
        """Stops a running download. If nothing is running, deletes the local AI."""
        if installer.busy:
            installer.stop()
        else:
            searches.stop()
            with searches.running:  # until its files are no longer in use
                installer.remove()
        return ai()

    @app.put("/v1/ai/{name}")
    def change_ai(name: str, change: AISettings):
        providers.configure(name, change.key, change.model, change.url, change.activate)
        return ai()

    @app.delete("/v1/ai/{name}")
    def forget_ai(name: str):
        providers.forget(name)
        return ai()

    @app.get("/v1/ai/{name}/models")
    def models(name: str):
        """Asks the provider, which also shows that the key works."""
        if name == providers.LOCAL:
            raise HTTPException(400, "The AI on this PC has one model")
        provider = providers.make(name)
        try:
            return provider.models()
        finally:
            provider.close()

    @app.post("/v1/ai/{name}/test")
    def test_ai(name: str):
        """One tiny question, to see that the chosen model really answers in the right form."""
        if name == providers.LOCAL:
            raise HTTPException(400, "Just try a search")
        provider = providers.make(name)
        try:
            provider.complete(EXPAND, "Subject: cooking", Terms)
        finally:
            provider.close()
        return {"works": True}

    @app.get("/v1/settings")
    def settings():
        return config.describe()

    @app.put("/v1/settings")
    def change_setting(change: SettingChange):
        try:
            config.save(change.name, change.value)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        return config.describe()

    @app.delete("/v1/settings")
    def reset_settings():
        config.reset()
        return config.describe()

    return app


def main():
    import uvicorn
    handler = logging.handlers.RotatingFileHandler(
        config.data_dir() / "companion.log", maxBytes=1_000_000, backupCount=1, encoding="utf-8")
    logging.basicConfig(level=logging.INFO, handlers=[handler], format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # it logs every address
    jobs = Jobs()

    def stop():
        server.should_exit = True

    app = create_app(jobs, get_token(), stop)
    app.state.last_used -= IDLE_EXIT - UNUSED_EXIT
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=PORT, log_config=None, access_log=False))

    def exit_when_idle():
        chrome = presence.ChromeWatch()
        while True:
            if chrome.closed() and not config.load().keep_on:
                log.info("Chrome was closed, stopping")
                stop()
                return
            time.sleep(5)
            if app.state.busy():
                app.state.last_used = time.monotonic()
            elif time.monotonic() - app.state.last_used > IDLE_EXIT:
                log.info("Idle, stopping")
                stop()
                return

    threading.Thread(target=exit_when_idle, daemon=True).start()
    server.run()


if __name__ == "__main__":
    main()
