import threading
import time
from pathlib import Path

import numpy as np
import pytest
from conftest import FakeEmbedder, spoken
from fastapi.testclient import TestClient

from app import audio, chat, config, db, jobs as jobs_module, server
from app.sites import SITES
from app.sites.base import Metadata, SiteError
from app.transcribe.base import Cancelled

URL = "/v1/videos/twitch/1"


CHAT = "".join(f"[0:05:0{i}] viewer{i}: malenia: so hard\n" for i in range(4)) + (
    "[0:05:10] Nightbot: malenia\n[0:11:40] viewer1: !malenia\nstrange line\n" + "".join(
    f"[0:15:0{i}] viewer{i}: @elden_fan hello\n" for i in range(4)))


class FakeTranscriber:
    name = "fake"
    settings = config.Settings()
    closed = False

    def __init__(self):
        self.go = threading.Event()   # each window waits for this
        self.started = threading.Event()

    def transcribe(self, sound):
        self.started.set()
        assert self.go.wait(5)
        if self.closed:
            raise Cancelled
        return [spoken(1, "hello gpu")]


    def close(self):
        self.closed = True
        self.go.set()


@pytest.fixture
def fake(monkeypatch):
    transcriber = FakeTranscriber()
    site = SITES["twitch"]

    def get_audio(video_id, folder, progress):
        folder.mkdir(exist_ok=True)
        (folder / f"twitch-{video_id}.mp4").write_bytes(b"x")
        return folder / f"twitch-{video_id}.mp4"

    monkeypatch.setattr(site, "get_metadata", lambda video_id: Metadata(f"Title {video_id}", "Channel", 1500))
    monkeypatch.setattr(site, "get_audio", get_audio)
    monkeypatch.setattr(audio, "seconds", lambda path: 1500.0)
    monkeypatch.setattr(audio, "decode", lambda path, start, n:
                        np.zeros(int(min(n, 1500 - start) * audio.RATE), np.float32))
    monkeypatch.setattr(jobs_module, "make_transcriber", lambda settings: transcriber)
    monkeypatch.setattr(jobs_module, "make_embedder", FakeEmbedder)
    monkeypatch.setattr(chat.ChatDownloads, "_install", lambda self: None)  # no real downloads in tests
    monkeypatch.setattr(chat.ChatDownloads, "_download", lambda self, command: Path(
        command[command.index("--output") + 1]).write_text(CHAT))
    return transcriber


@pytest.fixture
def client(data, fake):
    app = server.create_app(jobs_module.Jobs(), "secret")
    with TestClient(app, base_url="http://127.0.0.1:8765", headers={"Authorization": "Bearer secret"}) as c:
        yield c
        fake.go.set()


def wait_for(client, state, url=URL):
    for _ in range(200):
        video = client.get(url).json()
        if video["state"] == state:
            return video
        time.sleep(0.02)
    raise AssertionError(f"expected {state}, got {video}")


@pytest.mark.parametrize("headers, status", [
    ({"Authorization": "Bearer wrong"}, 401), ({"Authorization": ""}, 401), ({"Host": "evil.example"}, 403),
    ({"Origin": "https://evil.example"}, 403), ({"Origin": server.ORIGIN}, 200), ({}, 200)])
def test_only_the_extension_gets_in(client, headers, status):
    assert client.get("/health", headers=headers).status_code == status


def test_only_real_video_ids(client):
    for site, video_id in (("twitch", "../x"), ("twitch", "12a"), ("twitch", "https://x"), ("other", "1"),
                           ("twitch", "١٢")):
        assert client.post("/v1/videos", json={"site": site, "id": video_id}).status_code == 400


def test_from_click_to_search(client, fake):
    assert client.get(URL).json()["state"] == "not_indexed"
    search = {"site": "twitch", "id": "1", "query": "gpu"}
    assert client.post("/v1/search", json=search).status_code == 409
    client.post("/v1/videos", json={"site": "twitch", "id": "1"})
    client.post("/v1/videos", json={"site": "twitch", "id": "1"})  # pressing twice does no harm
    fake.go.set()
    video = wait_for(client, "ready")
    assert video["title"] == "Title 1" and video["coverage"]["percent"] == 100
    r = client.post("/v1/search", json=search).json()
    assert r["outcome"] == "found" and r["results"][0]["start"] == 1.5
    assert client.delete(URL).json()["state"] == "not_indexed"


def test_cancel_and_continue(client, fake):
    client.post("/v1/videos", json={"site": "twitch", "id": "1"})
    client.post("/v1/videos", json={"site": "twitch", "id": "2"})
    assert fake.started.wait(5)
    assert client.get("/v1/videos/twitch/2").json()["state"] == "queued"
    assert client.delete("/v1/videos/twitch/2").json()["state"] == "cancelled"
    assert client.get("/v1/status").json()["gpu_in_use"] is True
    client.delete(URL)
    assert client.get("/v1/status").json()["gpu_in_use"] is False
    assert wait_for(client, "cancelled")["stopping"] is False
    fake.closed = False
    client.post("/v1/videos", json={"site": "twitch", "id": "1"})
    wait_for(client, "ready")


def test_failure_is_shown_and_can_be_retried(client, fake, monkeypatch):
    def broken(video_id):
        raise SiteError("Twitch: Video does not exist")
    fake.go.set()
    with monkeypatch.context() as m:
        m.setattr(SITES["twitch"], "get_metadata", broken)
        client.post("/v1/videos", json={"site": "twitch", "id": "1"})
        assert wait_for(client, "failed")["error"] == "Twitch: Video does not exist"
    client.post("/v1/videos", json={"site": "twitch", "id": "1"})
    assert wait_for(client, "ready")["error"] is None


def test_unfinished_video_continues_after_restart(data, fake):
    conn = db.connect(config.data_dir() / "library.db")
    db.update_video(conn, db.add_video(conn, "twitch", "1"), state="transcribing")
    conn.close()
    fake.go.set()
    with TestClient(server.create_app(jobs_module.Jobs(), "secret"), base_url="http://127.0.0.1:8765",
                    headers={"Authorization": "Bearer secret"}) as c:
        wait_for(c, "ready")


def test_settings(client):
    by_name = {s["name"]: s for s in client.get("/v1/settings").json()}
    assert by_name["batch_size"]["value"] == 8 and by_name["batch_size"]["choices"] == [4, 8, 16]
    changed = client.put("/v1/settings", json={"name": "keep_audio", "value": True}).json()
    assert next(s for s in changed if s["name"] == "keep_audio")["value"] is True
    bad = client.put("/v1/settings", json={"name": "batch_size", "value": 5})
    assert bad.status_code == 400 and "4, 8, 16" in bad.json()["detail"]
    assert all(s["value"] == s["default"] for s in client.delete("/v1/settings").json())


def test_graphics_card_is_free_when_done(client, fake):
    fake.go.set()
    client.post("/v1/videos", json={"site": "twitch", "id": "1"})
    wait_for(client, "ready")
    for _ in range(100):
        status = client.get("/v1/status").json()
        if not status["active"]:
            break
        time.sleep(0.02)
    status.pop("gpu_total_gb")  # of this PC
    assert status == {"gpu_in_use": False, "used_for": None, "gpu_gb": 0, "active": [], "automatic": 0, "queued": 0, "at_once": 1}
    assert fake.closed


def test_transcript_can_be_fetched_in_parts(client, fake):
    assert client.get(URL + "/transcript").status_code == 404
    fake.go.set()
    client.post("/v1/videos", json={"site": "twitch", "id": "1"})
    wait_for(client, "ready")
    t = client.get(URL + "/transcript").json()
    assert t["lines"][0] == {"start": 1, "end": 2, "text": "hello gpu"} and t["transcribed_until"] == 1500
    assert client.get(f"{URL}/transcript?after={t['last']}").json()["lines"] == []


def test_stopping_the_program_keeps_the_job(data, fake):
    stopped = []
    app = server.create_app(jobs_module.Jobs(), "secret", lambda: stopped.append(1))
    with TestClient(app, base_url="http://127.0.0.1:8765", headers={"Authorization": "Bearer secret"}) as c:
        c.post("/v1/videos", json={"site": "twitch", "id": "1"})
        assert fake.started.wait(5)
        c.post("/v1/stop")
        assert stopped and wait_for(c, "queued")


def test_channel_page(client, monkeypatch):
    asked = []
    monkeypatch.setattr(SITES["twitch"], "live_vod", lambda login: asked.append(login) or (True, "123"))
    assert client.get("/v1/channels/twitch/Some_Channel").json() == {"live": True, "id": "123"} and asked == ["some_channel"]
    assert client.get("/v1/channels/youtube/name").status_code == 400
    assert client.get("/v1/channels/kick/bad.name").status_code == 400


def test_only_live_streams_can_be_kept_up_with(client, conn, fake):
    key = {"site": "twitch", "id": "1"}
    assert client.put("/v1/live", json={**key, "on": True}).status_code == 409
    fake.go.set()
    client.post("/v1/videos", json=key)
    wait_for(client, "ready")
    assert client.put("/v1/live", json={**key, "on": True}).status_code == 409
    assert client.post("/v1/live/seen", json=key).json() == {"keep_up": False}
    assert client.put("/v1/live", json={**key, "on": False}).json()["keep_up"] is False


def test_says_when_the_last_moment_of_a_live_stream_was_said(client, conn, fake):
    fake.go.set()
    client.post("/v1/videos", json={"site": "twitch", "id": "1"})
    wait_for(client, "ready")
    assert client.get(URL).json()["said_at"] is None
    db.update_video(conn, db.find_video(conn, "twitch", "1")["id"], live=1, began_at=1_000_000)
    assert client.get(URL).json()["said_at"] == 1_001_500


def test_library(client, conn, fake):
    assert client.get("/v1/videos").json() == []
    db.add_video(conn, "youtube", "1")
    fake.go.set()
    client.post("/v1/videos", json={"site": "twitch", "id": "2"})
    wait_for(client, "ready", "/v1/videos/twitch/2")
    videos = client.get("/v1/videos").json()
    assert [v["id"] for v in videos] == ["2", "1"]
    assert videos[0] == {"site": "twitch", "id": "2", "title": "Title 2", "channel": "Channel", "state": "ready", "live": False,
                         "duration": 1500, "percent": 100, "published": None, "ended": None}


# ---------- channels and searching everywhere ----------

def test_channels(client, monkeypatch):
    monkeypatch.setattr(SITES["twitch"], "recent", lambda login: ("Lirik", []) if login == "lirik" else None)
    monkeypatch.setattr(SITES["youtube"], "recent", lambda login: ("Some One", []))
    many = {"channels": [{"site": "twitch", "login": "Shroud", "name": "shroud"}, {"site": "youtube", "login": "@Some.One", "name": "Some  One"}]}
    assert client.post("/v1/channels/import", json=many).json()["added"] == 2
    assert client.post("/v1/channels/import", json=many).json()["added"] == 0
    odd = {"channels": [{"site": "youtube", "login": "@long", "name": "A name \n  " * 30}, {"site": "youtube", "login": "@" + "x" * 300, "name": "No"}]}
    assert client.post("/v1/channels/import", json=odd).json()["added"] == 1  # neither stops the import
    assert len(client.get("/v1/channels").json()["channels"][0]["name"]) == 100
    client.delete("/v1/channels/youtube/%40long")
    found = client.post("/v1/channels", json={"site": "twitch", "login": "LIRIK"}).json()
    assert [(c["login"], c["name"], c["auto"]) for c in found["channels"]] == [
        ("lirik", "Lirik", False), ("shroud", "shroud", False), ("@some.one", "Some One", False)]  # none is selected
    assert client.post("/v1/channels", json={"site": "twitch", "login": "nobody"}).status_code == 404
    for site, login in (("twitch", "a/../b"), ("evil", "a"), ("youtube", "noat"), ("kick", "a.b")):
        assert client.post("/v1/channels", json={"site": site, "login": login}).status_code == 400
    on = client.put("/v1/channels", json={"site": "twitch", "login": "lirik", "on": True}).json()
    assert [c["login"] for c in on["channels"] if c["auto"]] == ["lirik"]
    left = client.delete("/v1/channels/youtube/%40some.one").json()
    assert [c["login"] for c in left["channels"]] == ["lirik", "shroud"]


def test_a_waiting_video_is_not_in_the_list_and_can_be_deleted(client, conn, monkeypatch):
    from app import presence
    from app.sites.base import Recent
    monkeypatch.setattr(presence, "may_use_card", lambda settings, sync=False: False)
    monkeypatch.setattr(SITES["twitch"], "recent", lambda login: ("Lirik", [Recent("77", "New", time.time() - 60, 5000)]))
    client.post("/v1/channels", json={"site": "twitch", "login": "lirik"})
    client.put("/v1/channels", json={"site": "twitch", "login": "lirik", "on": True})
    for _ in range(300):
        if (v := client.get("/v1/videos/twitch/77").json())["state"] == "waiting":
            break
        time.sleep(0.01)
    assert v["state"] == "waiting" and v["auto"] and client.get("/v1/videos").json() == []
    assert client.get("/v1/channels").json()["waiting"] == 1
    assert client.put("/v1/sync", json={"on": True}).json()["syncing"]
    assert not client.put("/v1/sync", json={"on": False}).json()["syncing"]
    assert client.delete("/v1/videos/twitch/77").json()["state"] == "not_indexed"
    client.put("/v1/channels", json={"site": "twitch", "login": "lirik", "on": True})  # looks again
    time.sleep(0.2)
    assert client.get("/v1/videos/twitch/77").json()["state"] == "not_indexed"


def test_search_everywhere(client, video):
    video(spoken(10, "the new patch is bad"))
    found = client.post("/v1/search/all", json={"query": "patch"}).json()
    assert found["videos"][0]["id"] == "1" and found["videos"][0]["results"][0]["quotes"]
    assert client.post("/v1/search/all", json={"query": "?!"}).status_code == 400
    assert client.post("/v1/search/all", json={"query": "patch", "channels": [{"site": "twitch", "channel": "Nobody"}]}).json()["searched"] == 0
