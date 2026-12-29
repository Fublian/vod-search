import json

import pytest
import yt_dlp
from conftest import FakeEmbedder
from test_api import client, fake, wait_for  # noqa: F401 (fixtures)

from app import config, db, pipeline
from app.sites import SITES, youtube
from app.sites.base import Metadata, SiteError
from app.sites.youtube import YouTube, read_captions

ID = "aircAruvnKk"


@pytest.mark.parametrize("url, expected", [
    (f"https://www.youtube.com/watch?v={ID}", ID), (f"https://www.youtube.com/watch?list=x&v={ID}&t=5s", ID),
    (f"https://m.youtube.com/watch?v={ID}", ID), (f"youtu.be/{ID}?t=3", ID), (f"https://www.youtube.com/live/{ID}?x=1", ID),
    (f"https://www.youtube.com/shorts/{ID}", ID), ("https://www.youtube.com/watch?v=short", None),
    ("https://www.youtube.com/@channel", None), (f"https://evil.example/watch?v={ID}", None),
    (f"https://youtube.com.evil.example/watch?v={ID}", None), ("https://youtu.be", None)])
def test_links(url, expected):
    assert YouTube().parse_url(url) == expected


def auto(start, *words, length=3000):
    return {"tStartMs": start, "dDurationMs": length, "segs": [
        {"utf8": w if i == 0 else " " + w, **({"tOffsetMs": i * 300} if i else {})} for i, w in enumerate(words)]}


def test_automatic_captions_have_word_times():
    s = read_captions({"events": [{"tStartMs": 0}, auto(1000, "hello", "there", "my", "friends."),
                                  {"tStartMs": 1500, "aAppend": 1, "segs": [{"utf8": "\n"}]},
                                  auto(2000, "[Music]"), auto(2200, "next", "[", "__", "]", "one"), auto(9000, "later")]})
    assert [x.text for x in s] == ["hello there my friends.", "next one", "later"]
    assert s[0].words[1] == (1.3, 1.6, " there") and s[0].end <= 2.0
    assert all("".join(w[2] for w in x.words) == x.text for x in s)
    assert all(a.end <= b.start for a, b in zip(s, s[1:]))


def test_written_captions_get_times_too():
    s = read_captions({"events": [{"tStartMs": 1000, "dDurationMs": 2000, "segs": [{"utf8": "one two\nthree four"}]}]})
    assert s[0].text == "one two three four" and [w[0] for w in s[0].words] == [1, 1.5, 2, 2.5]


def info(subtitles=(), automatic=(), language="en"):
    track = lambda name: [{"ext": "vtt", "url": "no"}, {"ext": "json3", "url": f"https://x/{name}"}]
    return Metadata("T", "C", 100, captions={"language": language, "subtitles": {n: track(n) for n in subtitles},
                                             "automatic_captions": {n: track("auto-" + n) for n in automatic}})


@pytest.fixture
def web(monkeypatch):
    """The answers YouTube gives, by address; remembers what was asked."""
    answers, asked = {}, []

    class Reply:
        def __init__(self, data): self.data = data
        def read(self): return self.data

    def urlopen(self, url):
        asked.append(url.split("/")[-1])
        return Reply(answers.get(asked[-1], json.dumps({"events": [auto(t * 1000, "word", "number", str(t)) for t in range(0, 100, 5)]}).encode()))
    monkeypatch.setattr(yt_dlp.YoutubeDL, "urlopen", urlopen)
    return answers, asked


@pytest.mark.parametrize("meta, language, expected", [
    (info(["de", "en"], ["en", "en-orig"]), "en", ["en"]),
    (info(["de"], ["en", "en-orig"]), "en", ["auto-en-orig"]),
    (info([], ["en"], language="de"), "en", []),             # a translation
    (info([], ["en", "de-orig"], language="de"), "auto", ["auto-de-orig"]),
    (info(), "en", [])])
def test_which_captions(web, meta, language, expected):
    found = YouTube().get_transcript(meta, language)
    assert web[1] == expected and (found is not None) == bool(expected)


def test_empty_answer_is_a_failure(web):
    web[0].update({"en": b"", "auto-en-orig": b'{"events": []}'})
    assert YouTube().get_transcript(info(["en"], ["en-orig"]), "en") is None
    assert web[1] == ["en", "auto-en-orig"]


def test_live_streams_are_refused(monkeypatch):
    monkeypatch.setattr(YouTube, "_extract", lambda self, video_id: {"live_status": "is_live"})
    with pytest.raises(SiteError, match="live"):
        YouTube().get_metadata(ID)


@pytest.fixture
def site(monkeypatch):
    segments = read_captions({"events": [auto(t * 1000, "word", "number", str(t)) for t in range(0, 1500, 5)]})
    yt = SITES["youtube"]
    monkeypatch.setattr(yt, "get_metadata", lambda video_id: Metadata("Title", "Channel", 1500))
    monkeypatch.setattr(yt, "get_transcript", lambda meta, language: ("youtube:auto", segments))
    monkeypatch.setattr(yt, "get_audio", SITES["twitch"].get_audio)
    return yt


def test_captions_need_no_transcriber(conn, site):
    def never():
        raise AssertionError("not needed")
    video_id = pipeline.index_video(conn, site, ID, config.load(), never, FakeEmbedder)
    v = db.find_video(conn, "youtube", ID)
    assert v["state"] == "ready" and v["transcript_source"] == "youtube:auto"
    assert conn.execute("SELECT count(*) FROM segments WHERE video_id=?", (video_id,)).fetchone()[0] == 300
    assert db.coverage(conn, v)["percent"] == 100


def test_do_it_again_with_whisper(client, fake, site, monkeypatch):
    monkeypatch.setattr(site, "get_audio", SITES["twitch"].get_audio)
    fake.go.set()
    key, url = {"site": "youtube", "id": ID}, f"/v1/videos/youtube/{ID}"
    client.post("/v1/videos", json=key)
    assert wait_for(client, "ready", url)["source"] == "youtube:auto"
    client.post("/v1/videos", json={**key, "again": True})
    for _ in range(100):
        v = wait_for(client, "ready", url)
        if v["source"] == "fake":
            break
    assert v["source"] == "fake"
    r = client.post("/v1/search", json={**key, "query": "number"}).json()
    assert r["outcome"] == "not_found"  # nothing left of the captions
