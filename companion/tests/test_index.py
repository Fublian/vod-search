import sqlite3
import time

import httpx
import numpy as np
import pytest
from conftest import FakeEmbedder, spoken

from app import audio, config, db, pipeline
from app.search.chunk import make_chunks
from app.sites.base import Metadata, Site, SiteError, live_title
from app.sites.hls import playlist_parts
from app.sites.kick import Kick
from app.sites.twitch import Twitch, muted_ranges
from app.transcribe.faster_whisper import split_at_pauses


@pytest.mark.parametrize("url, expected", [
    ("https://www.twitch.tv/videos/123", "123"),
    ("https://www.twitch.tv/videos/123?t=1h2m3s", "123"),
    ("twitch.tv/some_channel/video/123", "123"),
    ("https://m.twitch.tv/some_channel/v/123/", "123"),
    ("https://www.twitch.tv/some_channel", None),
    ("https://evil.example/videos/123", None),
    ("https://evil.example/?u=https://www.twitch.tv/videos/123", None),
    ("https://www.twitch.tv/videos/12a", None),
])
def test_twitch_links(url, expected):
    assert Twitch().parse_url(url) == expected


def test_twitch_link_with_time():
    assert Twitch().link("123", 5120.4) == "https://www.twitch.tv/videos/123?t=1h25m20s"


def test_muted_ranges():
    playlist = ("#EXTM3U\n#EXTINF:10.000,\n0.ts\n#EXTINF:10.000,\n1-muted.ts\n#EXT-X-PROGRAM-DATE-TIME:x\n"
                "#EXTINF:10.000,\n#EXT-X-FOO\n2-muted.ts\n#EXTINF:10.000,\n3.ts\n#EXTINF:5.5,\n4-muted.ts\n")
    assert muted_ranges(playlist) == [(10, 30), (40, 45.5)]


def test_split_at_pauses():
    parts = split_at_pauses([(0, 1, " Hello"), (1, 2, " there."), (8, 9, " Next"), (9, 10, " one.")])
    assert [(s.start, s.end, s.text) for s in parts] == [(0, 2, "Hello there."), (8, 10, "Next one.")]
    assert all("".join(w[2] for w in s.words) == s.text for s in parts)


def test_chunks_cover_everything():
    segments = [spoken(t, "some words here") for t in range(0, 200, 4)]
    chunks = make_chunks(segments)
    assert chunks[0][0] == 0 and chunks[-1][1] == len(segments) - 1
    assert all(b[0] <= a[1] + 1 for a, b in zip(chunks, chunks[1:]))
    assert make_chunks([]) == []


def test_quiet_cut_lands_in_the_silence():
    sound = np.random.default_rng(1).normal(0, 0.1, 100 * audio.RATE).astype(np.float32)
    sound[70 * audio.RATE:72 * audio.RATE] = 0
    assert 70 <= audio.quiet_cut(sound) / audio.RATE <= 72


def test_deleting_a_video_cleans_the_search_tables(conn, video):
    v = video(spoken(10, "gpu prices"))
    db.remove_video(conn, v["id"])
    for table in ("segments", "windows", "segments_fts", "segments_tri"):
        assert conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM segments_fts WHERE segments_fts MATCH 'gpu'").fetchone()[0] == 0
    conn.execute("INSERT INTO segments_fts(segments_fts, rank) VALUES ('integrity-check', 1)")


def test_nothing_done_is_zero_percent(conn):
    db.add_video(conn, "twitch", "9")  # its length is not known yet
    assert db.coverage(conn, db.find_video(conn, "twitch", "9"))["percent"] == 0


def test_coverage_leaves_out_muted_parts(conn, video):
    v = video(spoken(10, "hello"))
    db.set_muted(conn, v["id"], [(100, 200)])
    assert db.coverage(conn, v) == {"transcribed_seconds": 900, "duration_seconds": 1000, "muted_seconds": 100,
                                     "percent": 100}


def test_settings():
    assert config.load() == config.Settings()
    assert config.save("batch_size", "16").batch_size == 16
    assert config.save("keep_audio", "on").keep_audio is True
    assert config.load().batch_size == 16
    for name, value in (("batch_size", 5), ("batch_size", "x"), ("keep_audio", "maybe"), ("nope", 1),
                        ("start_early_seconds", -1)):
        with pytest.raises(ValueError):
            config.save(name, value)
    (config.data_dir() / "settings.json").write_text('{"batch_size": 999, "group_gap_seconds": 60}')
    assert (config.load().batch_size, config.load().group_gap_seconds) == (8, 60)
    assert config.reset() == config.Settings()


class FakeSite(Site):
    name = "twitch"
    downloads = 0

    def get_metadata(self, video_id):
        return Metadata("Title", "Channel", 1500, muted=[(0, 10)])

    def get_audio(self, video_id, folder, progress):
        folder.mkdir(exist_ok=True)
        path = folder / f"twitch-{video_id}.mp4"
        if not path.exists():
            self.downloads += 1
            path.write_bytes(b"x")
        return path


class FakeTranscriber:
    name = "fake"

    def __init__(self, fail_at=None):
        self.calls, self.fail_at = 0, fail_at

    def transcribe(self, sound):
        self.calls += 1
        if self.calls == self.fail_at:
            raise KeyboardInterrupt
        return [spoken(1, "hello gpu")]


@pytest.fixture
def fake_audio(monkeypatch):
    length = {"seconds": 1500.0}
    monkeypatch.setattr(audio, "seconds", lambda path: length["seconds"])
    monkeypatch.setattr(audio, "decode", lambda path, start, n:
                        np.zeros(int(min(n, length["seconds"] - start) * audio.RATE), np.float32))
    return length


def test_stop_and_continue(conn, fake_audio, data):
    site, first, second = FakeSite(), FakeTranscriber(fail_at=2), FakeTranscriber()
    settings = config.load()
    with pytest.raises(KeyboardInterrupt):
        pipeline.index_video(conn, site, "1", settings, lambda: first, FakeEmbedder)
    video = db.find_video(conn, "twitch", "1")
    assert video["state"] == "cancelled"
    done = db.transcribed_until(conn, video["id"])
    assert 0 < done < 1500

    pipeline.index_video(conn, site, "1", settings, lambda: second, FakeEmbedder)
    assert db.find_video(conn, "twitch", "1")["state"] == "ready"
    assert db.transcribed_until(conn, video["id"]) == 1500
    windows = conn.execute("SELECT start_s, end_s FROM windows ORDER BY start_s").fetchall()
    assert all(a["end_s"] == b["start_s"] for a, b in zip(windows, windows[1:]))
    starts = [r[0] for r in conn.execute("SELECT start_s FROM segments ORDER BY id")]
    assert starts == [round(w["start_s"] + 1, 2) for w in windows]
    assert site.downloads == 1
    assert not list((data / "audio").iterdir())


def test_wrong_length_is_refused(conn, fake_audio):
    fake_audio["seconds"] = 1400.0
    with pytest.raises(SiteError, match="Timestamps would be wrong"):
        pipeline.index_video(conn, FakeSite(), "1", config.load(), FakeTranscriber, FakeEmbedder)
    video = db.find_video(conn, "twitch", "1")
    assert video["state"] == "failed" and "Timestamps" in video["error"]


class LiveSite(FakeSite):
    """A stream that is still going on."""
    live, length = True, 700

    def get_metadata(self, video_id):
        return Metadata("Title", "Channel", self.length, muted=[] if self.live else [(0, 50), (900, 950)], live=self.live)

    def get_part(self, meta, start, length, folder):
        folder.mkdir(exist_ok=True)
        (folder / "part").write_bytes(b"x")
        return folder / "part", start - start % 10


def test_live_stream_grows_and_then_ends(conn, monkeypatch, data):
    site, transcriber = LiveSite(), FakeTranscriber()
    monkeypatch.setattr(audio, "seconds", lambda path: site.length)
    decoded = []

    def decode(path, start, n):
        decoded.append(start)
        return np.zeros(int(min(n, 600) * audio.RATE), np.float32)
    monkeypatch.setattr(audio, "decode", decode)
    run = lambda: pipeline.index_video(conn, site, "1", config.load(), lambda: transcriber, FakeEmbedder)
    video_id = run()
    video = lambda: db.find_video(conn, "twitch", "1")
    assert video()["state"] == "live" and video()["live"] == 1
    assert video()["began_at"] == pytest.approx(time.time() - 700, abs=5)
    first = db.transcribed_until(conn, video_id)
    assert all(0 <= start < 10 for start in decoded)  # inside the piece, not in the whole stream
    calls = transcriber.calls
    site.length = int(first) + 10
    run()
    assert transcriber.calls == calls  # nothing worth doing yet
    db.save_chat(conn, video_id, [("hi", 1, 1)])

    site.live, site.length = False, 1500
    run()
    assert video()["state"] == "ready" and video()["live"] == 0
    assert db.transcribed_until(conn, video_id) >= 1500
    # We heard the start before Twitch muted it, and the chat is no longer complete.
    assert [tuple(r) for r in conn.execute("SELECT start_s, end_s FROM muted")] == [(900, 950)]
    assert conn.execute("SELECT count(*) FROM chat_status").fetchone()[0] == 0
    assert not list((data / "audio").iterdir())


PLAYLIST = """#EXTM3U
#EXT-X-MAP:URI="init-0.mp4"
#EXTINF:10.000,
0.mp4
#EXTINF:9.500,
1.mp4
#EXT-X-MAP:URI="init-1.mp4"
#EXTINF:10.000,
2.mp4
"""


def test_live_title_without_the_time():
    assert live_title("Raid | !merch 2026-12-30 22:05") == "Raid | !merch"
    assert live_title("Recap of 2026-12-30") == "Recap of 2026-12-30"


def test_live_playlist():
    parts = playlist_parts(PLAYLIST, "https://cdn.example/a/index.m3u8")
    assert parts[1] == (10, 9.5, "https://cdn.example/a/1.mp4", "https://cdn.example/a/init-0.mp4", 1)
    assert parts[2][0] == 19.5 and parts[2][3].endswith("init-1.mp4")


def test_pieces_with_another_clock_are_another_group():
    parts = playlist_parts("#EXTINF:10,\n0.ts\n#EXT-X-DISCONTINUITY\n#EXTINF:10,\n1.ts\n#EXTINF:10,\n2.ts\n", "https://x.example/a.m3u8")
    assert [p[4] for p in parts] == [0, 1, 1] and [p[3] for p in parts] == [None] * 3


KICK = "xqc.01a2b92f-fe60-71f0-b530-fa732e241249"


@pytest.mark.parametrize("url, expected", [
    ("https://kick.com/xQc/videos/01a2b92f-fe60-71f0-b530-fa732e241249?t=60", KICK),
    ("kick.com/xqc/videos/01a2b92f-fe60-71f0-b530-fa732e241249", KICK),
    ("https://kick.com/xqc", None), ("https://kick.com/xqc/videos/123", None),
    ("https://evil.example/kick.com/xqc/videos/01a2b92f-fe60-71f0-b530-fa732e241249", None)])
def test_kick_links(url, expected):
    assert Kick().parse_url(url) == expected
    assert not expected or Kick().valid_id(expected) and expected in Kick().parse_url(Kick().link(expected, 5))
    assert not Kick().valid_id("../x.01a2b92f-fe60-71f0-b530-fa732e241249")


def test_kick_live(monkeypatch):
    uuid = KICK.partition(".")[2]
    answers = {"xqc/videos": [{"is_live": False, "video": {"uuid": "x"}}, {"is_live": True, "video": {"uuid": uuid}}],
               "novods/videos": [], "novods": {"livestream": {"id": 1}}, "off/videos": [], "off": {"livestream": None}}
    monkeypatch.setattr(Kick, "_ask", staticmethod(answers.get))
    assert Kick().live_vod("xqc") == (True, KICK)
    assert Kick().live_vod("novods") == (True, None)
    assert Kick().live_vod("off") == Kick().live_vod("nobody") == (False, None)


def test_finished_video_in_parts(conn, monkeypatch, data):
    """Kick: no download of the whole video. The sound may end a little before the picture."""
    class Site(LiveSite):
        def get_metadata(self, video_id):
            return Metadata("Title", "Channel", 1500, parts=[1])
    monkeypatch.setattr(audio, "decode", lambda path, skip, n: np.zeros(int(min(n, 1492 - at[-1]) * audio.RATE), np.float32))
    at, get_part = [], Site.get_part
    monkeypatch.setattr(Site, "get_part", lambda self, meta, start, *a: at.append(start) or get_part(self, meta, start, *a))
    video_id = pipeline.index_video(conn, Site(), "1", config.load(), FakeTranscriber, FakeEmbedder)
    assert db.find_video(conn, "twitch", "1")["state"] == "ready" and db.transcribed_until(conn, video_id) == 1500
    assert len(at) == 3 and not list((data / "audio").iterdir())


def test_live_part_never_mixes_two_headers(data, monkeypatch):
    asked = []

    def answer(request):
        asked.append(request.url.path)
        return httpx.Response(200, content=request.url.path.encode())
    real = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **k: real(transport=httpx.MockTransport(answer)))
    meta = Metadata("T", "C", 29.5, live=True, parts=playlist_parts(PLAYLIST, "https://cdn.example/a/index.m3u8"))
    path, begins = Twitch().get_part(meta, 12, 600, data)
    assert begins == 10 and path.read_bytes() == b"/a/init-0.mp4/a/1.mp4"
    assert Twitch().get_part(meta, 19.5, 600, data)[1] == 19.5


def test_live_stream_with_a_late_start_and_a_gap(conn, monkeypatch, data):
    """Nothing can be fetched before 1000 s, there is no sound from 1050 to 1100 s, and parts are short."""
    class Site(LiveSite):
        def get_metadata(self, video_id):
            return Metadata("Title", "Channel", 1300, live=True, over=True, begins=1000)

        def get_part(self, meta, start, length, folder):
            path, _ = super().get_part(meta, start, length, folder)
            return path, max(start, 1100) if start >= 1050 else start
    ends = lambda start: 1050 if start < 1050 else 1300
    asked = []
    get_part = Site.get_part
    monkeypatch.setattr(Site, "get_part", lambda self, meta, start, *a: asked.append(start) or get_part(self, meta, start, *a))
    monkeypatch.setattr(audio, "decode", lambda path, skip, n: np.zeros(int(min(
        n, ends(asked[-1]) - max(asked[-1], 1100 if asked[-1] >= 1050 else 0), 100) * audio.RATE), np.float32))
    video_id = pipeline.index_video(conn, Site(), "1", config.load(), FakeTranscriber, FakeEmbedder)
    video = db.find_video(conn, "twitch", "1")
    windows = [tuple(r) for r in conn.execute("SELECT start_s, end_s FROM windows ORDER BY start_s")]
    assert windows == [(1000, 1050), (1100, 1200), (1200, 1300)]
    assert video["state"] == "live" and not video["live"]  # it has ended
    assert db.coverage(conn, video)["percent"] == 83  # 250 of the 300 s that can be fetched


def test_older_library_gets_the_new_column(data):
    old = sqlite3.connect(data / "old.db")
    old.execute("CREATE TABLE videos (id INTEGER PRIMARY KEY, site TEXT NOT NULL, site_id TEXT NOT NULL, channel TEXT, title TEXT, "
                "published_at TEXT, duration_s REAL, language TEXT, transcript_source TEXT, state TEXT NOT NULL, error TEXT, UNIQUE (site, site_id))")
    old.execute("INSERT INTO videos(site, site_id, state) VALUES ('twitch', '1', 'ready')")
    old.commit()
    old.close()
    for _ in range(2):
        conn = db.connect(data / "old.db")
        assert db.find_video(conn, "twitch", "1")["live"] == 0
        conn.close()


def test_a_pc_without_nvidia_card_gets_a_clear_message(monkeypatch):
    import ctranslate2
    from app.transcribe.base import NoGraphicsCard
    from app.transcribe.faster_whisper import FasterWhisper
    monkeypatch.setattr(ctranslate2, "get_cuda_device_count", lambda: 0)
    with pytest.raises(NoGraphicsCard, match="NVIDIA"):
        FasterWhisper(config.load())
