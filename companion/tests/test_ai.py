import hashlib
import http.server
import json
import threading
import time

import httpx
import numpy as np
import pytest
from conftest import FakeEmbedder, spoken
from test_api import client, fake, wait_for  # noqa: F401 (fixtures)

from app import config, db
from app.ai import find as finding, install, providers, searches
from app.ai.base import AIError, Provider, parse
from app.ai.find import Place, Places, Terms
from app.ai.openai_compatible import OpenAICompatible
from app.search.text import search

SEARCH = {"site": "twitch", "id": "1", "query": "pets"}


class FakeAI(Provider):
    label = "Fake"
    part_words = 5000

    def __init__(self, *places, error=None, wait=None):
        self.places, self.error, self.wait = places, error, wait
        self.asked, self.closed = [], threading.Event()

    def complete(self, system, user, answer):
        self.asked.append(user)
        if self.wait:
            self.wait.set()
            self.closed.wait(5)
            raise AIError("closed")
        if self.error:
            raise AIError(self.error)
        return Terms(terms=["dog"]) if answer is Terms else Places(places=list(self.places))

    def close(self):
        self.closed.set()


def place(first, last, certain=True, summary="about a dog"):
    return Place(first=first, last=last, summary=summary, certain=certain)


def run(conn, video, ai, whole=False, query="pets"):
    return finding.find(conn, video, query, config.load(), FakeEmbedder(), ai, whole)


def test_places_come_from_the_database(conn, video):
    v = video(spoken(10, "my dog is great"), spoken(100, "something else"))
    found = run(conn, v, FakeAI(place(0, 0)))
    assert [(r["start"], r["end"], r["seek_to"], r["quotes"][0]["text"]) for r in found] == [(10, 12, 5, "my dog is great")]
    assert found[0]["match"] == "ai" and found[0]["summary"] == "about a dog"


def test_line_numbers_it_was_not_given_are_rejected(conn, video):
    v = video(spoken(10, "my dog is great"), spoken(100, "something else"))
    assert run(conn, v, FakeAI(place(0, 7), place(-1, 0), place(99, 99))) == []


def test_quotes_are_the_lines_that_show_it(conn, video, monkeypatch):
    v = video(spoken(10, "so anyway that was fun"), spoken(13, "my dog is great"), spoken(16, "right"),
              spoken(18, "he is a good dog"), spoken(100, "bye"))
    # A stand-in for meaning: a line is close to the subject if it has "dog" in it.
    monkeypatch.setattr(FakeEmbedder, "passages", lambda self, texts: np.array(
        [[float("dog" in t)] * 4 for t in texts], np.float32))
    found = run(conn, v, FakeAI(place(0, 3)), whole=True)
    assert [q["text"] for q in found[0]["quotes"]] == ["my dog is great", "he is a good dog"]


def test_places_close_together_become_one(conn, video):
    v = video(spoken(10, "a dog"), spoken(15, "that dog"), spoken(300, "a cat"))
    found = run(conn, v, FakeAI(place(1, 1), place(0, 0, certain=False), place(2, 2)), whole=True)
    assert [(r["start"], r["end"]) for r in found] == [(10, 16), (300, 301)]
    assert found[0]["confidence"] == "strong"


def test_whole_video_is_read_in_overlapping_parts(conn, video):
    v = video(*[spoken(i * 5, f"line number {i} of this stream") for i in range(100)])
    ai = FakeAI()
    ai.part_words = 200
    run(conn, v, ai, whole=True)
    numbers = [[int(x.split(":")[0]) for x in text.split("\n") if x[:1].isdigit()] for text in ai.asked]
    assert sorted({n for part in numbers for n in part}) == list(range(100))
    assert all(set(a) & set(b) for a, b in zip(numbers, numbers[1:])) and len(numbers) > 2


@pytest.mark.parametrize("text", ['{"terms": ["a"]}', '```json\n{"terms": ["a"]}\n```', 'Sure! {"terms": ["a"]}'])
def test_answers_in_extra_text_are_read(text):
    assert parse(text, Terms).terms == ["a"]


@pytest.mark.parametrize("text", ["", "no", '{"terms": "a"}', '{"other": 1}', None])
def test_unreadable_answers_are_an_error(text):
    with pytest.raises(AIError):
        parse(text, Terms)


def compatible(handler):
    ai = OpenAICompatible("Test", "https://ai.example/v1", "key1", "m")
    ai.client = httpx.Client(base_url="https://ai.example/v1/", transport=httpx.MockTransport(handler),
                             headers=ai.client.headers)
    return ai


def test_provider_without_fixed_forms_still_works():
    forms = []

    def handler(request):
        body = json.loads(request.content)
        assert request.url.path == "/v1/chat/completions" and request.headers["authorization"] == "Bearer key1"
        forms.append((body.get("response_format") or {}).get("type"))
        if forms[-1]:
            return httpx.Response(400, json={"error": {"message": "response_format is not supported"}})
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"terms": ["x"]}'}}]})
    assert compatible(handler).complete("s", "u", Terms).terms == ["x"]
    assert forms == ["json_schema", "json_object", None]


@pytest.mark.parametrize("status, text", [(401, "key was not accepted"), (429, "Too many requests"), (500, "error 500")])
def test_provider_errors_are_readable(status, text):
    with pytest.raises(AIError, match=text):
        compatible(lambda r: httpx.Response(status, json=[{"error": {"message": "x"}}])).complete("s", "u", Terms)


def test_only_models_that_can_answer_are_listed():
    names = ["models/gemini-x", "text-embedding-3", "gpt-x", "whisper-1"]
    ai = compatible(lambda r: httpx.Response(200, json={"data": [{"id": n} for n in names]}))
    assert ai.models() == ["gemini-x", "gpt-x"]


def test_external_ai_is_used_once_it_is_complete(keys):
    assert providers.in_use()[0] == "local"
    providers.configure("openai", key="sk-1")
    assert providers.in_use()[0] == "local"
    providers.configure("openai", model="gpt-x")
    assert providers.in_use() == ("openai", "gpt-x")
    providers.configure("gemini", key="g", model="gemini-x")
    providers.configure("openai", activate=True)
    providers.configure("gemini", model="gemini-y")  # a change does not switch by itself
    assert providers.in_use()[0] == "openai"
    providers.forget("openai")
    assert providers.in_use()[0] == "local" and "sk-1" not in keys.values()


@pytest.mark.parametrize("url", ["http://evil.example/v1", "ftp://localhost", "localhost:1", "https://a:b@x.example", ""])
def test_bad_addresses(url):
    with pytest.raises(AIError):
        providers.configure("custom", url=url)


def test_key_is_not_sent_to_another_address(keys):
    providers.configure("custom", url="https://a.example/v1", key="k", model="m")
    providers.configure("custom", url="https://b.example/v1")
    assert not keys and not providers.is_ready("custom")


def test_api_never_returns_a_key(client):
    r = client.put("/v1/ai/openai", json={"key": "sk-secret", "model": "m"})
    assert r.json()["active"] == "openai"
    for text in (r.text, client.get("/v1/ai").text, client.get("/v1/settings").text):
        assert "sk-secret" not in text
    assert "sk-secret" not in (config.data_dir() / "ai.json").read_text()
    assert client.put("/v1/ai/custom", json={"url": "http://x.example"}).status_code == 400
    assert client.put("/v1/ai/nobody", json={"key": "x"}).status_code == 400


@pytest.fixture
def ready(client, fake, monkeypatch):
    """A transcribed video; call with the AI to use."""
    fake.go.set()
    client.post("/v1/videos", json={"site": "twitch", "id": "1"})
    wait_for(client, "ready")

    def use(ai, name="openai"):
        monkeypatch.setattr(providers, "make", lambda n=None: ai)
        monkeypatch.setattr(providers, "in_use", lambda: (name, "m"))
        monkeypatch.setattr(providers, "describe_active", lambda: {"label": "Fake", "ready": True, "private": True})
        return ai
    return use


def finish(client, search):
    for _ in range(200):
        r = client.get(f"/v1/ai/search/{search['id']}").json()
        if r["state"] != "working":
            return r
        time.sleep(0.02)
    raise AssertionError(r)


def test_ai_search_and_its_memory(client, ready):
    ai = ready(FakeAI(place(0, 0)))
    assert client.post("/v1/ai/search", json={**SEARCH, "cached_only": True}).json()["state"] == "none"
    done = finish(client, client.post("/v1/ai/search", json=SEARCH).json())
    assert done["state"] == "done" and done["result"]["outcome"] == "found" and done["result"]["ai"]
    assert ai.closed.is_set()
    asked = len(ai.asked)
    again = client.post("/v1/ai/search", json={**SEARCH, "query": " Pets", "cached_only": True}).json()
    assert again["result"] == done["result"] and len(ai.asked) == asked


def test_answer_about_everything_is_remembered_too(client, ready):
    ready(FakeAI(place(0, 0)))
    whole = finish(client, client.post("/v1/ai/search", json={**SEARCH, "whole": True}).json())["result"]
    assert whole["whole"]
    assert client.post("/v1/ai/search", json={**SEARCH, "cached_only": True}).json()["result"] == whole


def test_words_the_ai_left_out_are_shown(client, ready):
    ready(FakeAI())
    r = finish(client, client.post("/v1/ai/search", json={**SEARCH, "query": "gpu"}).json())["result"]
    assert r["outcome"] == "not_found" and r["results"] == [] and len(r["left_out"]) == 3  # once in each part


def test_word_matches_when_the_ai_fails(client, ready):
    ready(FakeAI(error="No credit left."))
    r = finish(client, client.post("/v1/ai/search", json={**SEARCH, "query": "gpu"}).json())["result"]
    assert r["outcome"] == "found" and not r["ai"] and "No credit left" in r["notice"]
    assert client.post("/v1/ai/search", json={**SEARCH, "query": "gpu", "cached_only": True}).json()["state"] == "none"


def test_ai_search_can_be_stopped(client, ready):
    asked = threading.Event()
    ai = ready(FakeAI(wait=asked))
    search = client.post("/v1/ai/search", json=SEARCH).json()
    assert asked.wait(5)
    client.delete(f"/v1/ai/search/{search['id']}")
    assert finish(client, search)["state"] == "stopped" and ai.closed.is_set()


def test_an_answer_follows_the_setting_for_starting_early(client, ready):
    """It was paid for, so changing how early a click starts must not throw it away."""
    ready(FakeAI(place(0, 0)))
    finish(client, client.post("/v1/ai/search", json=SEARCH).json())
    config.save("start_early_seconds", 0)
    again = client.post("/v1/ai/search", json={**SEARCH, "cached_only": True}).json()["result"]["results"][0]
    assert again["seek_to"] == int(again["start"]) > 0


ALL = "/v1/ai/search/all"


@pytest.fixture
def three(client, conn, ready):
    """Three transcribed videos of two channels, the first one the oldest."""
    for n, channel in ((2, "Ann"), (3, "Bob")):
        v = db.add_video(conn, "twitch", str(n))
        db.update_video(conn, v, state="ready", duration_s=1000, channel=channel, published_at=f"2026-12-0{n}T00:00:00+00:00")
        db.save_window(conn, v, 0, 1000, [spoken(50, "a dog walks by")], [], "fake")
    return ready


def test_ai_in_all_videos_asks_first(client, three):
    ai = three(FakeAI(place(0, 0)))
    before = client.post(ALL, json={}).json()  # what it takes, before there is a question
    assert before["tokens"] > 0 and not before["id"] and client.post(ALL, json={"start": True}).status_code == 400
    first = client.post(ALL, json={"query": "pets"}).json()
    assert first["searched"] == first["unread"] == 3 and first["tokens"] > 0 and not first["id"] and not ai.asked
    done = finish(client, client.post(ALL, json={"query": "pets", "start": True}).json())
    assert done["state"] == "done" and [v["id"] for v in done["result"]["videos"]] == ["3", "2", "1"] and done["done"] == 3 and done["fraction"] == 1
    assert done["result"]["videos"][0]["results"][0]["summary"] == "about a dog" and ai.closed.is_set()
    assert sum(user.startswith("Subject") for user in ai.asked) == 1  # the related words, once for all of them


def test_ai_reads_no_video_twice(client, three):
    ai = three(FakeAI(place(0, 0)))
    ann = [{"site": "twitch", "channel": "Ann"}]
    finish(client, client.post(ALL, json={"query": "pets", "channels": ann, "start": True}).json())
    asked = len(ai.asked)
    rest = client.post(ALL, json={"query": "pets"}).json()
    assert rest["unread"] == 2 and [v["id"] for v in rest["result"]["videos"]] == ["2"]
    nothing_left = client.post(ALL, json={"query": "pets", "channels": ann, "start": True}).json()
    assert nothing_left["state"] == "done" and not nothing_left["id"] and len(ai.asked) == asked
    # And the video itself knows the answer too.
    assert client.post("/v1/ai/search", json={**SEARCH, "id": "2", "cached_only": True}).json()["state"] == "done"


def test_ai_in_all_videos_keeps_what_it_found(client, three):
    class Breaks(FakeAI):
        def complete(self, system, user, answer):
            if len(self.asked) == 2:
                self.error = "No credit left."
            return super().complete(system, user, answer)
    three(Breaks(place(0, 0)))
    done = finish(client, client.post(ALL, json={"query": "pets", "start": True}).json())
    assert done["state"] == "done" and len(done["result"]["videos"]) == 1 and "2 of these videos" in done["result"]["notice"]
    assert client.post(ALL, json={"query": "pets"}).json()["unread"] == 2


def test_ai_in_all_videos_stops(client, three, monkeypatch):
    asked = threading.Event()
    ai = three(FakeAI(wait=asked))
    search = client.post(ALL, json={"query": "pets", "start": True}).json()
    assert asked.wait(5)
    client.delete(f"/v1/ai/search/{search['id']}")
    assert finish(client, search)["state"] == "stopped" and ai.closed.is_set()
    monkeypatch.setattr(searches, "UNWATCHED", -1)  # the panel was closed
    three(FakeAI(place(0, 0)))
    assert finish(client, client.post(ALL, json={"query": "pets", "start": True}).json())["state"] == "stopped"


def test_only_the_new_part_of_a_live_stream_is_read(conn, video, keys):
    v, ai = video(spoken(10, "my dog is great"), spoken(900, "a dog again"), spoken(980, "that dog of mine")), FakeAI(place(0, 0), place(2, 2))
    embedder, settings = FakeEmbedder(), config.load()

    def ask():
        key = searches.cache_key(conn, v, "pets", False)
        places = searches.read_new(conn, v, "pets", settings, embedder, ai, False)
        searches.remember(conn, v, key, searches.combine(search(conn, v, "pets", settings, embedder), places, False, conn, v))
        return [(r["start"], r["end"]) for r in places]

    assert ask() == [(10, 12), (980, 982)]
    full = searches.answered(conn, [v], "pets")
    assert full[1] == [] and full[2] == 0

    db.save_window(conn, v["id"], 1000, 1400, [spoken(1001, "still that dog"), spoken(1300, "one more dog")], [], "fake")
    _, unread, tokens = searches.answered(conn, [v], "pets")
    assert len(unread) == 1 and 0 < tokens < finding.reading(conn, v["id"])
    ai.asked, ai.places = [], [place(3, 3), place(4, 4), place(0, 0)]  # the last one was not given this time
    assert ask() == [(10, 12), (980, 1002.5), (1300, 1301.5)]
    assert len(ai.asked) == 1 and "my dog is great" not in ai.asked[0] and "still that dog" in ai.asked[0]
    assert len(searches.cached(conn, v, "pets", False)["results"]) == 3
    assert conn.execute("SELECT count(*) FROM ai_answers").fetchone()[0] == 1


def test_another_question_or_ai_reads_everything(conn, video, keys):
    v = video(spoken(10, "my dog is great"))
    searches.remember(conn, v, searches.cache_key(conn, v, "pets", False), {"results": []})
    db.save_window(conn, v["id"], 1000, 1100, [spoken(1001, "still")], [], "fake")
    assert searches.before_it_grew(conn, v, " PETS ", False)[0] == 1000
    assert searches.before_it_grew(conn, v, "pets", True) is None  # only the likely parts were read
    assert searches.before_it_grew(conn, v, "cats", False) is None
    providers.configure("openai", key="sk-1", model="gpt-x")
    assert providers.in_use()[0] == "openai" and searches.before_it_grew(conn, v, "pets", False) is None


def test_transcribing_makes_room_for_the_local_ai(client, fake, ready, monkeypatch):
    """The two never use the graphics card at the same time, and transcribing continues afterwards."""
    fake.closed = False
    fake.go.clear()
    fake.started.clear()
    seen = []

    class Watching(FakeAI):
        def complete(self, *args):
            seen.append(fake.closed)
            return super().complete(*args)
    ready(Watching(), "local")
    client.post("/v1/videos", json={"site": "twitch", "id": "2"})
    assert fake.started.wait(5)
    search = client.post("/v1/ai/search", json=SEARCH).json()
    time.sleep(0.3)
    assert client.get(f"/v1/ai/search/{search['id']}").json()["step"] == "Pausing the transcription" and not seen
    real = fake.transcribe

    def transcribe(sound):
        fake.closed = False  # stands for a new process
        return real(sound)
    monkeypatch.setattr(fake, "transcribe", transcribe)
    fake.go.set()
    assert finish(client, search)["state"] == "done"
    assert seen and all(seen)
    wait_for(client, "ready", "/v1/videos/twitch/2")


def test_download_continues_and_is_checked(data):
    content = bytes(range(256)) * 5000
    ranges = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            start = int((self.headers["Range"] or "bytes=0-")[6:-1])
            ranges.append(start)
            self.send_response(206 if start else 200)
            self.end_headers()
            self.wfile.write(content[start:])

        def log_message(self, *args):
            pass
    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url, target = f"http://127.0.0.1:{server.server_port}/", data / "model"
    (data / "model.part").write_bytes(content[:1000])
    install.Installer()._download(url, target, hashlib.sha256(content).hexdigest())
    assert ranges == [1000] and target.read_bytes() == content
    with pytest.raises(AIError, match="damaged"):
        install.Installer()._download(url, data / "other", "0" * 64)
    assert not (data / "other").exists() and not (data / "other.part").exists()
    server.shutdown()
