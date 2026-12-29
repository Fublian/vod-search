"""The queue: how many at once, and keeping up with live streams."""
import threading
import time

import pytest

from app import config, db, jobs as jobs_module
from app.jobs import Jobs


class FakeTranscriber:
    name, pid, made = "fake", None, []

    def __init__(self, settings):
        self.closed = False
        self.made.append(self)

    def close(self):
        self.closed = True


def wait(check):
    for _ in range(300):
        if check():
            return
        time.sleep(0.01)
    raise AssertionError("It did not happen")


@pytest.fixture
def work(monkeypatch, data):
    """Videos take until they are let go. Their state then becomes what states says, or ready."""
    class Work:
        started, states, live, problem = [], {}, {}, None
        go = threading.Event()

    def index_video(conn, site, site_id, settings, make_transcriber, make_embedder, progress):
        Work.started.append(site_id)
        make_transcriber()
        while not Work.go.wait(0.01):
            progress("transcribing", 0.5)
        if Work.problem:
            raise Work.problem
        db.update_video(conn, db.find_video(conn, site.name, site_id)["id"], state=Work.states.get(site_id, "ready"),
                        live=Work.live.get(site_id, 0))
    Work.started, Work.states, Work.live, Work.go = [], {}, {}, threading.Event()
    FakeTranscriber.made = []
    monkeypatch.setattr(jobs_module, "index_video", index_video)
    monkeypatch.setattr(jobs_module, "make_transcriber", FakeTranscriber)
    return Work


@pytest.fixture
def jobs(work):
    jobs = Jobs()
    jobs.start()
    yield jobs
    jobs.close()
    work.go.set()
    for thread in jobs.threads:
        thread.join(5)


def test_one_at_a_time_by_default(jobs, work, conn):
    for i in "123":
        jobs.add(conn, "twitch", i)
    wait(lambda: work.started)
    time.sleep(0.1)
    assert work.started == ["1"] and jobs.ahead(("twitch", "3")) == 2 and jobs.ahead(("twitch", "1")) == 0
    work.go.set()
    wait(lambda: not jobs.busy)
    assert work.started == ["1", "2", "3"]
    assert len(FakeTranscriber.made) == 1 and FakeTranscriber.made[0].closed  # loaded once, and freed


def test_two_at_once(jobs, work, conn):
    config.save("at_once", 2)
    for i in "123":
        jobs.add(conn, "twitch", i)
    wait(lambda: len(work.started) == 2)
    assert len(jobs.transcribers) == 2 and len(jobs.queue) == 1
    jobs.cancel(conn, "twitch", "1")
    wait(lambda: len(work.started) == 3)
    work.go.set()
    wait(lambda: not jobs.busy)
    assert all(t.closed for t in FakeTranscriber.made) and not jobs.idle


def test_ai_search_frees_every_transcriber(jobs, work, conn):
    config.save("at_once", 2)
    for i in "12":
        jobs.add(conn, "twitch", i)
    wait(lambda: len(jobs.transcribers) == 2)
    with jobs.graphics_card_for_ai(lambda step: None):
        assert not jobs.transcribers and all(t.closed for t in FakeTranscriber.made)


KEY = ("twitch", "1")


def followed(jobs, work, conn):
    work.go.set()
    work.states["1"], work.live["1"] = "live", 1
    jobs.add(conn, *KEY)
    wait(lambda: not jobs.busy)
    jobs.follow(KEY, True)
    with jobs.changed:
        jobs.changed.notify_all()
    wait(lambda: len(work.started) == 2 and not jobs.active)


def soon(jobs):
    with jobs.changed:
        jobs.following[KEY].due = 0
        jobs.changed.notify_all()


def test_keeps_up_until_the_stream_ends(jobs, work, conn):
    followed(jobs, work, conn)
    assert jobs.busy and 290 <= jobs.next_update(KEY) <= 300 and not jobs.transcribers
    soon(jobs)
    wait(lambda: len(work.started) == 3 and not jobs.active)
    assert jobs.seen(KEY)
    work.states["1"], work.live["1"] = "ready", 0
    soon(jobs)
    wait(lambda: not jobs.busy)
    assert not jobs.seen(KEY) and len(work.started) == 4


def test_stops_keeping_up_when_the_tab_is_gone(jobs, work, conn):
    followed(jobs, work, conn)
    with jobs.changed:
        jobs.following[KEY].seen -= jobs_module.SIGN_OF_LIFE + 1
    soon(jobs)
    wait(lambda: not jobs.busy)
    assert len(work.started) == 2


def test_stops_keeping_up_after_some_hours(jobs, work, conn):
    followed(jobs, work, conn)
    assert 5.9 * 3600 < jobs.following[KEY].ends - time.monotonic() <= 6 * 3600
    jobs.following[KEY].ends = 0
    soon(jobs)
    wait(lambda: not jobs.busy)
    assert len(work.started) == 2


def test_one_failure_does_not_stop_it_but_three_do(jobs, work, conn):
    followed(jobs, work, conn)
    work.problem = RuntimeError("no internet")
    for count in (3, 4):
        soon(jobs)
        wait(lambda: len(work.started) == count and not jobs.active)
        assert jobs.seen(KEY)
    soon(jobs)
    wait(lambda: not jobs.busy)


def test_stop_button_also_stops_keeping_up(jobs, work, conn):
    followed(jobs, work, conn)
    work.go.clear()
    soon(jobs)
    wait(lambda: jobs.active)
    jobs.cancel(conn, *KEY)
    wait(lambda: not jobs.busy)


def test_time_left(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(jobs_module.time, "monotonic", lambda: clock[0])
    run = jobs_module.Run(KEY)

    def at(seconds, state, fraction):
        clock[0] = seconds
        run.note(state, fraction)
        return run.seconds_left()
    assert at(0, "downloading", 0) is None
    assert at(5, "downloading", 0.5) == 5
    assert at(10, "transcribing", 0.2) is None  # another state, another speed
    assert at(30, "transcribing", 0.3) == 140   # with loading the model
    assert at(30, "transcribing", 0.3) == 140
    assert at(35, "transcribing", 0.4) == 30    # without
    clock[0] = 45
    assert run.seconds_left() == 20             # it counts down between two parts
    assert at(45, "transcribing", 0.6) == 20
    clock[0] = 99
    assert run.seconds_left() == 0
