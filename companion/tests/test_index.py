import numpy as np
import pytest
from conftest import FakeEmbedder, spoken

from app import audio, config, db, pipeline
from app.search.chunk import make_chunks
from app.sites.base import Metadata, Site, SiteError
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
