"""Download, transcribe and store one video. Can be stopped at any time and picks up where it was."""
import msvcrt
import threading
import time
from contextlib import contextmanager

from . import audio, db
from .config import data_dir
from .search.chunk import make_chunks
from .sites.base import SiteError
from .transcribe.base import Cancelled

WINDOW = 600
LIVE_LEAST = 20  # seconds of new speech worth transcribing


class Busy(RuntimeError):
    pass


_lock, _users, _file = threading.Lock(), 0, None


@contextmanager
def only_one():
    """Only one program at a time: the companion or the command line. The companion itself decides how many videos it does at once."""
    global _users, _file
    with _lock:
        if not _users:
            _file = _take()
        _users += 1
    try:
        yield
    finally:
        with _lock:
            _users -= 1
            if not _users:
                _file.close()


def _take():
    f = open(data_dir() / "index.lock", "w")
    try:
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        f.close()
        raise Busy("Another video is being transcribed. Wait until it is done.") from None
    return f


def remove(conn, video):
    db.remove_video(conn, video["id"])
    for path in (data_dir() / "audio").glob(f"{video['site']}-{video['site_id']}.*"):
        path.unlink()


def index_video(conn, site, site_id, settings, make_transcriber, make_embedder, progress=lambda *a: None):
    """progress(state, fraction) may raise Cancelled to stop. The two make_ functions load the models only when they are needed."""
    with only_one():
        video_id = db.add_video(conn, site.name, site_id)
        if db.find_video(conn, site.name, site_id)["state"] == "ready":
            return video_id
        try:
            _index(conn, site, site_id, video_id, settings, make_transcriber, make_embedder, progress)
        except (KeyboardInterrupt, Cancelled):
            db.update_video(conn, video_id, state="cancelled")
            raise
        except Exception as e:
            db.update_video(conn, video_id, state="failed", error=str(e))
            raise
        return video_id


def _index(conn, site, site_id, video_id, settings, make_transcriber, make_embedder, progress):
    db.update_video(conn, video_id, state="downloading", error=None)
    progress("downloading", 0)
    was_live = db.find_video(conn, site.name, site_id)["began_at"]
    meta = site.get_metadata(site_id)
    db.update_video(conn, video_id, title=meta.title, channel=meta.channel, duration_s=meta.duration,
                    published_at=meta.published_at, language=settings.language, live=int(meta.live and not meta.over))
    db.set_muted(conn, video_id, db.stream_ended(conn, video_id, meta.muted) if was_live and not meta.live else meta.muted)
    if meta.live:  # its newest moment is now. Asked again at every update, because streams can pause
        db.update_video(conn, video_id, began_at=time.time() - meta.duration)
    at = db.transcribed_until(conn, video_id)
    if not at and meta.begins:
        at = meta.begins
        db.update_video(conn, video_id, starts_s=at)
    source = db.find_video(conn, site.name, site_id)["transcript_source"] or ""
    if settings.youtube_captions and not meta.live and not source.startswith("whisper"):
        captions = site.get_transcript(meta, settings.language)
        if captions:
            _save_captions(conn, video_id, at, meta.duration, *captions, make_embedder(), progress)
            return
    folder, path = data_dir() / "audio", None
    in_parts = meta.live or bool(meta.parts)
    if in_parts:
        total = meta.duration
    else:
        path = site.get_audio(site_id, folder, lambda f: progress("downloading", f))
        total = audio.seconds(path)
    if abs(total - meta.duration) > 10:
        path.unlink()  # so the next try downloads it again
        raise SiteError(f"The audio is {total:.0f} s long but the video is {meta.duration:.0f} s. "
                        "Timestamps would be wrong, so it was not transcribed. Try again.")

    db.update_video(conn, video_id, state="transcribing", duration_s=round(total, 1))
    progress("transcribing", at / total)
    enough = LIVE_LEAST if meta.live else 1
    if at < total - enough:
        transcriber, embedder = make_transcriber(), make_embedder()
        db.update_video(conn, video_id, transcript_source=transcriber.name)
    while at < total - enough:
        if in_parts:
            at, sound = _live_sound(site, meta, at, folder)
        else:
            sound = audio.decode(path, at, WINDOW)
        if len(sound) == 0:
            raise RuntimeError(f"The audio could not be read from {at:.0f} s")
        end = total
        reaches = at + len(sound) / audio.RATE
        if at + WINDOW < total or meta.live or reaches < total - 15:  # there is more to come
            if not in_parts or len(sound) > 120 * audio.RATE:  # never in the middle of a sentence
                sound = sound[:audio.quiet_cut(sound)]
            end = at + len(sound) / audio.RATE
        segments = transcriber.transcribe(sound)
        progress("transcribing", at / total)  # a chance to stop before saving more
        for s in segments:
            s.start, s.end = round(s.start + at, 2), round(s.end + at, 2)
            s.words = [(round(a + at, 2), round(b + at, 2), w) for a, b, w in s.words]
        _save(conn, video_id, at, end, segments, embedder)
        at = end
        progress("transcribing", at / total)

    if meta.live:
        db.update_video(conn, video_id, state="live")
        progress("live", 1)
        return
    db.update_video(conn, video_id, state="ready")
    if path and not settings.keep_audio:
        path.unlink()
    progress("ready", 1)


def _live_sound(site, meta, at, folder):
    """The sound from this moment, or from the first moment after it that has any."""
    path, begins = site.get_part(meta, at, WINDOW, folder)
    at = max(at, begins)
    try:
        return at, audio.decode(path, at - begins, WINDOW)
    finally:
        path.unlink()


def _save(conn, video_id, start, end, segments, embedder):
    spans = make_chunks(segments)
    vectors = embedder.passages([" ".join(s.text for s in segments[a:b + 1]) for a, b in spans]) if spans else []
    db.save_window(conn, video_id, start, end, segments,
                   [(a, b, v) for (a, b), v in zip(spans, vectors)], embedder.name)


def _save_captions(conn, video_id, at, total, source, segments, embedder, progress):
    """In windows too, so the first part can be searched right away and work can resume."""
    db.update_video(conn, video_id, state="transcribing", transcript_source=source)
    while at < total:
        progress("transcribing", at / total)
        end = min(total, at + WINDOW)
        last = end >= total  # captions may run a little past the end
        _save(conn, video_id, at, end, [s for s in segments if at <= s.start and (last or s.start < end)], embedder)
        at = end
    db.update_video(conn, video_id, state="ready")
    progress("ready", 1)
