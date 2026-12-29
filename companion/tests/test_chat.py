import time

import pytest
from conftest import spoken
from test_api import URL, client, fake, wait_for  # noqa: F401 (fixtures)

from app import chat, config, db
from app.ai.find import all_lines, collect
from conftest import FakeEmbedder


def viewers(at, count, text):
    return [(text, at + i, i) for i in range(count)]


def test_chat_never_counts_as_spoken(conn, video, find):
    v = video(spoken(10, "something else"))
    assert find(v, "malenia")["outcome"] == "not_found"
    db.save_chat(conn, v["id"], viewers(300, 4, "Malenia is hard"))
    r = find(v, "malenia")
    assert r["outcome"] == "chat_only" and r["results"] == []
    assert [(c["start"], c["seek_to"], c["viewers"], len(c["quotes"])) for c in r["chat_only"]] == [(300, 270, 4, 2)]


@pytest.mark.parametrize("messages", [
    viewers(300, 2, "malenia"),                                   # too few people
    [("malenia", 300 + i, 1) for i in range(9)],                  # one person, many times
    viewers(300, 5, "melee"),
    [("malenia", 300 + 200 * i, i) for i in range(5)]])           # spread out
def test_a_few_messages_are_not_a_moment(conn, video, find, messages):
    v = video(spoken(10, "something else"))
    db.save_chat(conn, v["id"], messages)
    assert find(v, "malenia")["chat_only"] == []


def test_chat_about_something_spoken_is_not_repeated(conn, video, find):
    v = video(spoken(290, "here is malenia"))
    db.save_chat(conn, v["id"], viewers(300, 4, "malenia"))
    r = find(v, "malenia")
    assert r["outcome"] == "found" and r["chat_only"] == []


def test_setting_turns_it_off(conn, video, find):
    v = video(spoken(10, "something else"))
    db.save_chat(conn, v["id"], viewers(300, 4, "malenia"))
    config.save("chat_hints", False)
    assert find(v, "malenia")["outcome"] == "not_found"


def test_chat_points_the_ai_to_a_misheard_name(conn, video):
    v = video(spoken(280, "I hate this my laneya fight"), *[spoken(t, "nothing here") for t in range(400, 900, 20)])
    lines = all_lines(conn, v["id"])
    ask = lambda: [lines[i]["text"] for i in collect(conn, v["id"], "malenia", [], lines, config.load(), FakeEmbedder())]
    assert ask() == []
    db.save_chat(conn, v["id"], viewers(300, 4, "malenia"))
    assert ask() == ["I hate this my laneya fight"]


def test_deleting_a_video_deletes_its_chat(conn, video):
    v = video(spoken(10, "x"))
    db.save_chat(conn, v["id"], viewers(1, 3, "hello"))
    db.remove_video(conn, v["id"])
    assert conn.execute("SELECT count(*) FROM chat").fetchone()[0] == 0


def wait_for_chat(client, state):
    for _ in range(200):
        now = client.get(URL).json()["chat"]
        if now["state"] == state:
            return now
        time.sleep(0.02)
    raise AssertionError(now)


def test_chat_comes_along_with_a_video(client, fake):
    fake.go.set()
    client.post("/v1/videos", json={"site": "twitch", "id": "1"})
    wait_for(client, "ready")
    wait_for_chat(client, "ready")
    r = client.post("/v1/search", json={"site": "twitch", "id": "1", "query": "malenia"}).json()
    assert r["outcome"] == "chat_only" and r["chat_only"][0]["viewers"] == 4
    r = client.post("/v1/search", json={"site": "twitch", "id": "1", "query": "elden_fan"}).json()
    assert r["outcome"] == "not_found"  # somebody's name, not a subject
    assert not list((config.data_dir() / "chat").glob("*.txt"))


def test_chat_problem_does_not_matter(client, fake, monkeypatch):
    def broken(self, command):
        raise RuntimeError("Twitch changed something")
    monkeypatch.setattr(chat.ChatDownloads, "_download", broken)
    fake.go.set()
    client.post("/v1/videos", json={"site": "twitch", "id": "1"})
    wait_for(client, "ready")
    wait_for_chat(client, "failed")
    assert client.post("/v1/search", json={"site": "twitch", "id": "1", "query": "gpu"}).json()["outcome"] == "found"
