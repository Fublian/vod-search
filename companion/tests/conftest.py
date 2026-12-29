import numpy as np
import pytest

from app import config, db


class FakeEmbedder:
    name = "fake"
    common = {"better", "letter", "horse", "house", "the"}

    def passages(self, texts):
        return np.ones((len(texts), 4), np.float32) / 2

    def question(self, text):
        return np.ones(4, np.float32) / 2

    def is_common(self, word):
        return word in self.common


def spoken(start, text, seconds_per_word=0.5):
    """A segment with word times, one word every half second."""
    words, at = [], start
    for i, word in enumerate(text.split()):
        words.append((at, at + seconds_per_word, word if i == 0 else " " + word))
        at += seconds_per_word
    return db.Segment(start, at, text, words)


@pytest.fixture(autouse=True)
def data(tmp_path, monkeypatch):
    monkeypatch.setenv("VOD_SEARCH_DATA", str(tmp_path))
    return tmp_path


@pytest.fixture(autouse=True)
def keys(monkeypatch):
    """Stands in for Windows Credential Manager."""
    import keyring
    saved = {}

    def delete(service, name):
        if saved.pop((service, name), None) is None:
            raise keyring.errors.PasswordDeleteError

    monkeypatch.setattr(keyring, "get_password", lambda service, name: saved.get((service, name)))
    monkeypatch.setattr(keyring, "set_password", lambda service, name, key: saved.update({(service, name): key}))
    monkeypatch.setattr(keyring, "delete_password", delete)
    return saved


@pytest.fixture
def conn(data):
    conn = db.connect(data / "library.db")
    yield conn
    conn.close()


@pytest.fixture
def video(conn):
    """Call with segments; returns a finished 1000 s video holding them."""
    def make(*segments, site_id="1"):
        video_id = db.add_video(conn, "twitch", site_id)
        db.update_video(conn, video_id, state="ready", duration_s=1000)
        db.save_window(conn, video_id, 0, 1000, list(segments), [], "fake")
        return db.find_video(conn, "twitch", site_id)
    return make


@pytest.fixture
def find(conn):
    from app.search.text import search

    def run(video, query):
        return search(conn, video, query, config.load(), FakeEmbedder())
    return run
