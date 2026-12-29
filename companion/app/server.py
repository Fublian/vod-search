"""The companion: a local API for the browser extension. Start with: python -m app.server"""
import hmac
import logging
import logging.handlers
import secrets
import threading
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import config, db
from .jobs import Jobs
from .pipeline import remove
from .search.text import search
from .sites import SITES
from .transcript import lines

VERSION = "0.1.0"
PORT = 8765
ORIGIN = "chrome-extension://gkkmkhblfgenmiginhkllfidiendpiih"
IDLE_EXIT = 30 * 60
GPU_GB = {4: 2.3, 8: 2.9, 16: 3.8}  # measured on an RTX 3060 Ti, by batch size
log = logging.getLogger(__name__)


class VideoKey(BaseModel):
    site: str = Field(max_length=20)
    id: str = Field(max_length=40)


class SearchRequest(VideoKey):
    query: str = Field(min_length=1, max_length=200)
    mode: str = Field(default="text", pattern="^text$")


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


def describe(conn, jobs, site, video_id) -> dict:
    video = db.find_video(conn, site, video_id)
    if not video:
        return {"site": site, "id": video_id, "state": "not_indexed"}
    state = video["state"]
    active = (site, video_id) == jobs.active
    return {"site": site, "id": video_id, "state": state, "title": video["title"], "channel": video["channel"],
            "error": video["error"], "progress": round(jobs.fraction, 3) if active else 0, "stopping": active and jobs.stop_active,
            "coverage": db.coverage(conn, video)}


def create_app(jobs: Jobs, token: str, stop=lambda: None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app):
        jobs.start()
        yield
        jobs.close()

    app = FastAPI(title="VOD Search", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.last_used = time.monotonic()

    @app.middleware("http")
    async def guard(request: Request, call_next):
        """Only our own extension may talk to this program, not every website you visit."""
        origin = request.headers.get("origin")  # Chrome leaves it out for some requests
        sent = request.headers.get("authorization", "")
        if request.headers.get("host") != f"127.0.0.1:{PORT}" or origin not in (None, ORIGIN):
            return JSONResponse({"detail": "Not allowed"}, 403)
        if not hmac.compare_digest(sent.encode(), f"Bearer {token}".encode()):
            return JSONResponse({"detail": "Wrong token"}, 401)
        if request.url.path != "/v1/status":  # an open panel asks this all the time
            app.state.last_used = time.monotonic()
        return await call_next(request)

    def connection():
        return db.connect(config.data_dir() / "library.db")

    @app.get("/health")
    def health():
        return {"app": "vod-search", "version": VERSION}

    @app.get("/v1/status")
    def status():
        active, transcriber = jobs.active, jobs.transcriber
        return {"gpu_in_use": transcriber is not None,
                "gpu_gb": GPU_GB[transcriber.settings.batch_size] if transcriber else 0,
                "active": {"site": active[0], "id": active[1]} if active else None,
                "queued": len(jobs.queue)}

    @app.post("/v1/stop")
    def stop_program():
        """Closes the companion. A video that was being transcribed continues the next time."""
        jobs.close()
        stop()
        return {"stopped": True}

    @app.post("/v1/videos")
    def add(key: VideoKey):
        site, video_id = checked(key.site, key.id)
        conn = connection()
        try:
            jobs.add(conn, site, video_id)
            return describe(conn, jobs, site, video_id)
        finally:
            conn.close()

    @app.get("/v1/videos/{site}/{video_id}")
    def video_status(site: str, video_id: str):
        checked(site, video_id)
        conn = connection()
        try:
            return describe(conn, jobs, site, video_id)
        finally:
            conn.close()

    @app.delete("/v1/videos/{site}/{video_id}")
    def cancel_or_remove(site: str, video_id: str):
        """Cancels a running job. If nothing is running, deletes the transcript."""
        checked(site, video_id)
        conn = connection()
        try:
            video = db.find_video(conn, site, video_id)
            if video and not jobs.cancel(conn, site, video_id):
                remove(conn, video)
            return describe(conn, jobs, site, video_id)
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
            return search(conn, video, request.query, config.load(), jobs.embedder())
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        finally:
            conn.close()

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
    jobs = Jobs()

    def stop():
        server.should_exit = True

    app = create_app(jobs, get_token(), stop)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=PORT, log_config=None, access_log=False))

    def exit_when_idle():
        while True:
            time.sleep(30)
            if jobs.busy:
                app.state.last_used = time.monotonic()
            elif time.monotonic() - app.state.last_used > IDLE_EXIT:
                log.info("Idle, stopping")
                stop()
                return

    threading.Thread(target=exit_when_idle, daemon=True).start()
    server.run()


if __name__ == "__main__":
    main()
