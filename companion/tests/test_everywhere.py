"""Searching in all videos at once."""
from datetime import datetime, timezone

import pytest
from conftest import FakeEmbedder, spoken

from app import config, db
from app.search.everywhere import search_all


def day(n):
    return datetime(2026, 12, n, tzinfo=timezone.utc).timestamp()


@pytest.fixture
def library(conn):
    def add(site_id, channel, published, *segments, site="twitch"):
        video_id = db.add_video(conn, site, site_id)
        db.update_video(conn, video_id, state="ready", duration_s=1000, channel=channel, title=f"Title {site_id}",
                        published_at=published and datetime.fromtimestamp(day(published), timezone.utc).isoformat())
        db.save_window(conn, video_id, 0, 1000, list(segments), [], "fake")
    add("1", "Ann", 1, spoken(10, "the new patch is bad"))
    add("2", "Bob", 10, spoken(10, "this patch is great"), spoken(500, "I love the patch"))
    add("3", "Ann", 20, spoken(10, "today we play chess"), spoken(700, "nothing about it"))
    add("4", "Ann", 21, spoken(30, "that patch again"), site="kick")
    add("5", "Cat", None, spoken(30, "one more patch"))
    return conn


def find(conn, query="patch", chosen=(), since=None, until=None):
    return search_all(conn, query, chosen, since, until, config.load(), FakeEmbedder())


def ids(found):
    return [v["id"] for v in found["videos"]]


def test_all_videos_newest_first(library):
    found = find(library)
    assert ids(found) == ["4", "2", "1", "5"] and found["searched"] == 5 and found["undated"] == 0
    bob = found["videos"][1]
    assert bob["count"] == 2 and bob["channel"] == "Bob" and bob["published"] == day(10)
    assert [r["start"] for r in bob["results"]] == [10.5, 501.5]


def test_channels_and_dates(library):
    assert ids(find(library, chosen=[("twitch", "Ann")])) == ["1"]  # not the Ann on Kick
    assert ids(find(library, chosen=[("twitch", "Ann"), ("kick", "Ann")])) == ["4", "1"]
    found = find(library, since=day(5), until=day(20))
    assert ids(found) == ["2"] and found["searched"] == 1 and found["undated"] == 1  # the end is not included
    assert ids(find(library, since=day(10))) == ["4", "2"]


def test_a_stream_counts_until_its_end(library):
    db.update_video(library, db.find_video(library, "twitch", "2")["id"], duration_s=9 * 3600)
    assert "2" in ids(find(library, since=day(10) + 8 * 3600)) and "2" not in ids(find(library, since=day(10) + 10 * 3600))


def test_says_what_is_not_transcribed_yet(library):
    video_id = db.add_video(library, "twitch", "8")
    db.update_video(library, video_id, channel="Ann", published_at=datetime.fromtimestamp(day(20), timezone.utc).isoformat())
    assert find(library)["waiting"] == 1 and find(library, since=day(21))["waiting"] == 0
    assert find(library, chosen=[("twitch", "Bob")])["waiting"] == 0


def test_words_must_be_in_the_same_video(library):
    assert ids(find(library, "patch chess")) == []


def test_a_close_spelling_comes_after_the_word_itself(library):
    video_id = db.add_video(library, "twitch", "6")
    db.update_video(library, video_id, state="ready", duration_s=1000, channel="Dan", published_at=datetime.fromtimestamp(day(28), timezone.utc).isoformat())
    db.save_window(library, video_id, 0, 1000, [spoken(5, "we drove a toyotta")], [], "fake")
    video_id = db.add_video(library, "twitch", "7")
    db.update_video(library, video_id, state="cancelled", duration_s=1000, channel="Dan", published_at=datetime.fromtimestamp(day(2), timezone.utc).isoformat())
    db.save_window(library, video_id, 0, 500, [spoken(5, "we drove a toyota")], [], "fake")
    found = find(library, "toyota")
    assert ids(found) == ["7", "6"] and [v["exact"] for v in found["videos"]] == [True, False]
    assert found["unfinished"] == 1 and found["videos"][0]["percent"] == 50

