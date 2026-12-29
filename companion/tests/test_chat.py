import json
import time
from pathlib import Path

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


def said(at, name, *runs, kind="liveChatTextMessageRenderer"):
    return json.dumps({"replayChatItemAction": {"videoOffsetTimeMsec": str(at * 1000), "actions": [{"addChatItemAction": {"item": {kind: {
        "message": {"runs": list(runs)}, "authorName": {"simpleText": name}, "authorExternalChannelId": "id-" + name}}}}]}})


def test_read_youtube_chat(tmp_path):
    path = tmp_path / "chat.json"
    path.write_text("\n".join([
        said(-5, "@a", {"text": "waiting"}), said(0, "@a", {"text": "still waiting"}), said(3, "@a", {"text": "hello "}, {"emoji": {"emojiId": "x"}}, {"text": "@some.body titanic"}),
        said(4, "@b", {"text": "!uptime"}), said(5, "@Nightbot", {"text": "follow us"}), said(6, "@b", {"text": "wow"}, kind="liveChatPaidMessageRenderer"),
        said(7, "@a", {"emoji": {"emojiId": "x"}}), '{"clickTrackingParams": 1}', "broken"]), encoding="utf-8")
    assert chat.read_youtube(path) == [("hello titanic", 3, 0), ("wow", 6, 1)]


@pytest.mark.parametrize("last, saved", [(1400, 1), (9000, None), (None, 0)])
def test_youtube_chat_must_fit_the_video(conn, monkeypatch, last, saved):
    key = ("youtube", "aircAruvnKk")
    db.update_video(conn, db.add_video(conn, *key), duration_s=1500)

    def download(self, command):
        assert "yt_dlp" in command and "live_status=was_live" in command
        if last:
            Path(command[command.index("--output") + 1] + ".live_chat.json").write_text(said(last, "@a", {"text": "hi"}), encoding="utf-8")
    monkeypatch.setattr(chat.ChatDownloads, "_download", download)
    downloads = chat.ChatDownloads()
    if saved is None:
        with pytest.raises(RuntimeError, match="longer"):
            downloads._get(*key)
    else:
        downloads._get(*key)
    row = conn.execute("SELECT messages FROM chat_status").fetchone()
    assert (row and row["messages"]) == saved
    assert not list((config.data_dir() / "chat").glob("*.json"))


def test_kick_chat(monkeypatch):
    """Blocks of five seconds, counted from the exact start of the recording."""
    from app.sites import kick
    playlist = "#EXTM3U\n#EXT-X-PROGRAM-DATE-TIME:2026-12-28T16:00:17.500Z\n#EXTINF:12.0,\n0.ts\n#EXTINF:12.0,\n1.ts\n#EXT-X-ENDLIST\n"
    asked = []

    def ask(ydl, address):
        start = address.partition("start_time=")[2]
        asked.append(start[14:19])
        message = {"id": start, "content": f"look [emote:12:LUL] at {start[17:19]}", "created_at": start.replace(".000Z", "Z"), "sender": {"id": 5, "username": "someone"}}
        if start[17:19] == "25":
            raise ValueError
        return {"data": {"messages": [message, {"id": "bot", "content": "hi", "created_at": message["created_at"], "sender": {"id": 6, "username": "BotRix"}}, {}]}}
    monkeypatch.setattr(kick, "ask", ask)
    monkeypatch.setattr(kick.time, "sleep", lambda s: None)
    site = kick.Kick()
    monkeypatch.setattr(site, "_open", lambda video_id: ({"url": "https://x/p.m3u8", "channel_id": "9", "timestamp": 0}, playlist))
    key = "name.01a2b92f-fe60-71f0-b530-fa732e241249"
    done = []
    found = chat.read_own(site.get_chat(key, done.append, lambda: False))
    assert [(text, at) for text, at, _ in found if text != "hi"] == [("look at 20", 2.5), ("look at 30", 12.5), ("look at 35", 17.5), ("look at 40", 22.5)]
    assert done[-1] == 1 and asked.count("00:25") == 3
    with pytest.raises(RuntimeError):
        site.get_chat(key, done.append, lambda: True)
