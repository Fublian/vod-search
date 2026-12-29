"""The question to Twitch: is this channel live, and does the stream have a VOD?"""
import httpx

from app.sites import SITES, twitch


def ask(monkeypatch, user):
    sent = {}

    def post(url, **options):
        sent.update(options)
        httpx.Headers(options["headers"])  # raises if a header is not text
        return httpx.Response(200, json={"data": {"user": user}}, request=httpx.Request("POST", url))
    monkeypatch.setattr(twitch.httpx, "post", post)
    return SITES["twitch"].live_vod("somebody"), sent


def test_client_id_is_text(monkeypatch):
    _, sent = ask(monkeypatch, None)
    assert isinstance(sent["headers"]["Client-ID"], str) and sent["headers"]["Client-ID"]


def test_unknown_channel_is_not_live(monkeypatch):
    assert ask(monkeypatch, None)[0] == (False, None)
