"""Channels whose new videos are transcribed automatically, and when that may use the graphics card."""
import time

import pytest

from app import auto, config, db, presence
from app.jobs import Jobs
from app.sites import SITES
from app.sites.base import Recent, SiteError
from test_jobs import FakeTranscriber, jobs, wait, work  # noqa: F401


@pytest.fixture
def away(monkeypatch):
    """Call with False when the user comes back."""
    now = {"away": True}
    monkeypatch.setattr(presence, "may_use_card", lambda settings, sync=False: sync or now["away"])
    return lambda value: now.update(away=value)


@pytest.fixture
def channel(monkeypatch, conn):
    """A selected Twitch channel. Change .videos to what the site should answer."""
    class Channel:
        videos = [Recent("1", "New", time.time() - 3600, 5000), Recent("2", "Older", time.time() - 3 * 86400, 5000),
                  Recent("3", "Too old", time.time() - 20 * 86400, 5000), Recent("4", "A clip", time.time(), 30)]
        asked = 0

    def recent(login):
        Channel.asked += 1
        if isinstance(Channel.videos, Exception):
            raise Channel.videos
        return "Name", Channel.videos
    Channel.asked = 0
    monkeypatch.setattr(SITES["twitch"], "recent", recent)
    with conn:
        conn.execute("INSERT INTO channels(site, login, name) VALUES ('twitch', 'name', 'name')")
    return Channel


@pytest.fixture
def idle(work):  # noqa: F811
    """Jobs that never start anything."""
    return Jobs()


def look(conn, jobs):  # noqa: F811
    with conn:
        conn.execute("UPDATE channels SET checked_at=0")
    auto.Auto(jobs).check()


def test_nothing_is_selected_at_first(channel, idle, conn):
    look(conn, idle)
    assert channel.asked == 0 and not idle.later


def test_new_videos_of_a_selected_channel(channel, idle, conn):
    auto.select(conn, idle, "twitch", "name", True)
    look(conn, idle)
    assert idle.later == [("twitch", "1"), ("twitch", "2")]  # the newest first; not the old one, not the clip
    auto.Auto(idle).check()
    assert channel.asked == 1  # not again so soon
    [shown] = auto.describe(conn, idle)["channels"]
    assert shown["waiting"] == 2 and shown["name"] == "Name" and shown["auto"]


def test_a_deleted_video_does_not_come_back(channel, idle, conn):
    auto.select(conn, idle, "twitch", "name", True)
    look(conn, idle)
    idle.cancel(conn, "twitch", "1")
    db.remove_video(conn, db.find_video(conn, "twitch", "1")["id"])
    db.never_again(conn, "twitch", "1")
    look(conn, idle)
    assert idle.later == [("twitch", "2")]


def test_the_rest_of_a_live_stream_is_done_when_it_is_over(channel, idle, conn):
    """The user had transcribed a part of it while it was live."""
    video_id = db.add_video(conn, "twitch", "1")
    db.save_window(conn, video_id, 0, 100, [], [], "fake")
    db.update_video(conn, video_id, state="live", live=1)
    stopped = db.add_video(conn, "twitch", "2")
    db.update_video(conn, stopped, state="cancelled")
    auto.select(conn, idle, "twitch", "name", True)
    idle.following[("twitch", "1")] = object()
    look(conn, idle)
    assert not idle.later  # Automatic transcription finishes it itself, and what the user stopped stays stopped
    idle.following.clear()
    look(conn, idle)
    look(conn, idle)
    assert idle.later == [("twitch", "1")]
    video = db.find_video(conn, "twitch", "1")
    assert video["state"] == "queued" and video["auto"] and db.transcribed_until(conn, video_id) == 100


def test_switching_off_drops_what_waits_but_not_what_is_done(channel, idle, conn):
    auto.select(conn, idle, "twitch", "name", True)
    look(conn, idle)
    db.save_window(conn, db.find_video(conn, "twitch", "2")["id"], 0, 100, [], [], "fake")
    auto.select(conn, idle, "twitch", "name", False)
    assert idle.later == [("twitch", "2")] and not db.find_video(conn, "twitch", "1")
    auto.select(conn, idle, "twitch", "name", True)
    look(conn, idle)
    assert ("twitch", "1") in idle.later  # found again


def test_a_problem_is_shown_and_tried_again(channel, idle, conn):
    auto.select(conn, idle, "twitch", "name", True)
    good, channel.videos = channel.videos, SiteError("No answer")
    look(conn, idle)
    assert auto.describe(conn, idle)["channels"][0]["error"] == "No answer"
    channel.videos = good
    look(conn, idle)
    assert auto.describe(conn, idle)["channels"][0]["error"] is None and len(idle.later) == 2


def later(jobs, conn, *ids):  # noqa: F811
    for i in ids:
        jobs.add_later(conn, "twitch", Recent(i, f"Title {i}", 1000 - int(i), 5000), "Name")


def test_waits_until_the_user_is_away(jobs, work, conn, away):  # noqa: F811
    away(False)
    later(jobs, conn, "1")
    time.sleep(0.2)
    assert not work.started and not jobs.transcribers
    away(True)
    with jobs.changed:
        jobs.changed.notify_all()
    wait(lambda: work.started == ["1"])


def test_stops_when_the_user_is_back_and_goes_on_later(jobs, work, conn, away):  # noqa: F811
    later(jobs, conn, "1")
    wait(lambda: work.started and jobs.transcribers)
    away(False)
    wait(lambda: not jobs.active)  # looks every second
    assert jobs.later == [("twitch", "1")] and not jobs.transcribers and all(t.closed for t in FakeTranscriber.made)
    assert db.find_video(conn, "twitch", "1")["state"] == "queued"
    away(True)
    work.go.set()
    with jobs.changed:
        jobs.changed.notify_all()
    wait(lambda: db.find_video(conn, "twitch", "1")["state"] == "ready")


def test_what_the_user_asks_for_goes_first(jobs, work, conn, away):  # noqa: F811
    later(jobs, conn, "1", "2")
    wait(lambda: work.started == ["1"])
    jobs.add(conn, "twitch", "9")
    wait(lambda: work.started == ["1", "9"])
    assert set(jobs.later) == {("twitch", "1"), ("twitch", "2")}
    away(False)
    jobs.add(conn, "twitch", "2")  # asked for now, so it no longer waits until the user is away
    work.go.set()
    wait(lambda: not jobs.active and not jobs.queue)
    assert work.started == ["1", "9", "2"] and jobs.later == [("twitch", "1")]


def test_asking_for_the_one_that_is_running_keeps_it_running(jobs, work, conn, away):  # noqa: F811
    later(jobs, conn, "1")
    wait(lambda: work.started and jobs.transcribers)
    jobs.add(conn, "twitch", "1")
    away(False)
    time.sleep(0.1)
    assert list(jobs.active) == [("twitch", "1")] and work.started == ["1"]


def test_a_failure_leaves_no_trace_in_the_list(jobs, work, conn, away):  # noqa: F811
    work.problem = RuntimeError("offline")
    work.go.set()
    later(jobs, conn, "1")
    wait(lambda: work.started and not jobs.active)
    assert not db.find_video(conn, "twitch", "1") and not jobs.later


def test_still_automatic_after_a_restart(idle, conn, work):  # noqa: F811
    later(idle, conn, "1")
    db.add_video(conn, "twitch", "2")
    again = Jobs()
    again.threads = []
    again.start()
    assert again.later == [("twitch", "1")] and again.queue == [("twitch", "2")]


@pytest.mark.parametrize("idle_minutes, full_screen, when, expected", [
    (11, False, config.AWAY, True), (9, False, config.AWAY, False), (60, True, config.AWAY, False), (0, True, config.ANY_TIME, True)])
def test_away(monkeypatch, idle_minutes, full_screen, when, expected):
    monkeypatch.setattr(presence, "idle_seconds", lambda: idle_minutes * 60)
    monkeypatch.setattr(presence, "full_screen", lambda: full_screen)
    config.save("auto_when", when)
    assert presence.may_use_card(config.load()) is expected


def test_sync_now_pauses_for_a_game(monkeypatch):
    monkeypatch.setattr(presence, "idle_seconds", lambda: 0)
    for full_screen in (True, False):
        monkeypatch.setattr(presence, "full_screen", lambda: full_screen)
        assert presence.may_use_card(config.load(), True) is not full_screen


def test_sync_now_until_everything_is_done(jobs, work, conn, away):  # noqa: F811
    away(False)
    jobs.add_later(conn, "twitch", Recent("1", "Old", 100, 5000), "Name")
    jobs.add_later(conn, "twitch", Recent("2", "New", 200, 5000), "Name")
    jobs.sync_now(True)
    jobs.looking = False
    wait(lambda: work.started == ["2"])  # the newest first
    told = auto.describe(conn, jobs)
    assert told["syncing"] and told["current"]["id"] == "2" and [v["id"] for v in told["videos"]] == ["1"] and told["left"] == 10000
    work.go.set()
    wait(lambda: not jobs.active and not jobs.later)
    assert work.started == ["2", "1"] and not jobs.sync
    later(jobs, conn, "3")
    time.sleep(0.1)
    assert jobs.later == [("twitch", "3")]  # waits for the user to be away again


def test_stop_syncing(jobs, work, conn, away):  # noqa: F811
    away(False)
    later(jobs, conn, "1")
    jobs.sync_now(True)
    wait(lambda: work.started and jobs.transcribers)
    jobs.sync_now(False)
    wait(lambda: not jobs.active)
    assert jobs.later == [("twitch", "1")] and not jobs.transcribers


def test_windows_answers():
    assert presence.idle_seconds() >= 0 and presence.full_screen() in (True, False)


def test_a_sync_shows_what_the_user_asked_for_and_does_one_at_a_time(jobs, work, conn, away):  # noqa: F811
    later(jobs, conn, "1", "2")
    jobs.sync_now(True)
    wait(lambda: work.started == ["1"])
    assert not auto.describe(conn, jobs)["current"]["asked"]
    jobs.add(conn, "twitch", "9")
    wait(lambda: work.started == ["1", "9"])
    told = auto.describe(conn, jobs)
    assert told["current"]["id"] == "9" and told["current"]["asked"] and [v["id"] for v in told["videos"]] == ["1", "2"]
    assert list(jobs.active) == [("twitch", "9")] and len(FakeTranscriber.made) == 1  # the same model, never two
    work.go.set()
    wait(lambda: not jobs.active and not jobs.later)
    assert work.started == ["1", "9", "1", "2"] or work.started == ["1", "9", "2", "1"]
    assert auto.describe(conn, jobs)["current"] is None


def test_notices_that_chrome_was_closed_but_not_a_restart(monkeypatch):
    clock, is_open = {"now": 100.0}, {"chrome": False}
    monkeypatch.setattr(presence.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(presence, "chrome_open", lambda: is_open["chrome"])
    watch = presence.ChromeWatch()

    def after(seconds, chrome):
        clock["now"] += seconds
        is_open["chrome"] = chrome
        return watch.closed()

    assert not after(1000, False)  # never open: started without Chrome
    assert not after(5, True)
    assert not after(5, False)     # an update: gone for a moment
    assert not after(3, True)
    assert not after(5, False)
    assert after(6, False)
