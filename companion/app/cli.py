"""Command line version: vod index <link>, vod search <link> "<subject>"."""
import argparse
import sys
import time

from . import config, db
from .pipeline import index_video
from .search.text import search
from .sites.base import SiteError
from .sites.twitch import Twitch

SITES = [Twitch()]


def clock(seconds):
    s = int(seconds)
    return f"{s // 3600}:{s // 60 % 60:02}:{s % 60:02}"


def find_site(link):
    for site in SITES:
        site_id = site.parse_url(link)
        if site_id:
            return site, site_id
    raise SiteError("That is not a Twitch VOD link. It should look like https://www.twitch.tv/videos/1234567890")


def show_coverage(video, c):
    playable = max(1, c["duration_seconds"] - c["muted_seconds"])
    percent = min(100, int(100 * (c["transcribed_seconds"] + 1) / playable))
    muted = f" {round(c['muted_seconds'] / 60)} min was muted by Twitch." if c["muted_seconds"] else ""
    return percent, f"Searched {percent}% of the audio.{muted}"


def do_index(conn, args):
    site, site_id = find_site(args.link)
    settings = config.load()
    video = db.find_video(conn, site.name, site_id)
    if args.again and video:
        db.remove_video(conn, video["id"])
    elif video and video["state"] == "ready":
        print("Already transcribed. Use --again to redo it.")
        return 0

    from .search.embed import Embedder
    from .transcribe.faster_whisper import FasterWhisper
    started, first, shown = time.time(), None, None

    def progress(state, fraction):
        nonlocal first, shown
        if state == "transcribing" and fraction > 0 and first is None:
            first = time.time() - started
        line = f"{state} {int(fraction * 100)}%"
        if line != shown and sys.stdout.isatty() or state != (shown or "").split(" ")[0]:
            print(f"\r{line:<30}", end="" if sys.stdout.isatty() else "\n", flush=True)
            shown = line

    index_video(conn, site, site_id, settings, lambda: FasterWhisper(settings), Embedder, progress)
    video = db.find_video(conn, site.name, site_id)
    count = conn.execute("SELECT count(*) FROM segments WHERE video_id=?", (video["id"],)).fetchone()[0]
    print(f"\r{video['title']}\n{video['channel']}, {clock(video['duration_s'])}, {count} sentences")
    print(f"First part searchable after {first:.0f} s, everything after {time.time() - started:.0f} s")
    return 0


def do_search(conn, args):
    site, site_id = find_site(args.link)
    video = db.find_video(conn, site.name, site_id)
    if not video or not db.transcribed_until(conn, video["id"]):
        print(f"This video has not been transcribed yet. Run: vod index {args.link}")
        return 1
    from .search.embed import Embedder
    embedder = Embedder()
    started = time.time()
    found = search(conn, video, args.subject, config.load(), embedder)
    took = time.time() - started
    percent, coverage = show_coverage(video, found["coverage"])
    results = found["results"]
    count = f"{len(results)} place{'s' if len(results) != 1 else ''}"
    print({"found": f"Yes: {count}", "possible": f"Possibly: {count}, weak matches only",
           "not_found": f"No match in the {percent}% that has been transcribed"}[found["outcome"]])

    def show(r):
        note = {"word": "", "close_spelling": "  (close spelling)", "related": ""}[r["match"]]
        print(f"\n> {clock(r['start'])} - {clock(r['end'])}  {'' if r['match'] == 'related' else r['confidence']}{note}")
        for q in r["quotes"]:
            text = q["text"] if len(q["text"]) < 260 else q["text"][:257] + "..."
            print(f"  \"{text}\"")
        print(f"  {site.link(site_id, r['seek_to'])}")

    for r in results:
        show(r)
    if found["related"]:
        print("\n--- Related moments (similar meaning, may not be about this) ---")
        for r in found["related"]:
            show(r)
    print(f"\n{coverage} ({took * 1000:.0f} ms)")
    return 0


def do_list(conn, args):
    rows = conn.execute("SELECT * FROM videos ORDER BY id DESC").fetchall()
    for v in rows:
        print(f"{v['site_id']:<12} {v['state']:<13} {clock(v['duration_s'] or 0):>8}  "
              f"{v['channel'] or '-'}: {v['title'] or '-'}" + (f"\n    {v['error']}" if v["error"] else ""))
    if not rows:
        print("Nothing here yet")
    return 0


def do_remove(conn, args):
    site, site_id = find_site(args.link)
    video = db.find_video(conn, site.name, site_id)
    if not video:
        print("That video is not in the library")
        return 1
    db.remove_video(conn, video["id"])
    print("Removed")
    return 0


def do_settings(conn, args):
    if args.name == "reset":
        config.reset()
    elif args.name and args.value is None:
        config.check(args.name, "")
    elif args.name:
        config.save(args.name, args.value)
    current = config.load()
    for name, f in config.FIELDS.items():
        value = getattr(current, name)
        shown = {True: "on", False: "off"}[value] if isinstance(value, bool) else value
        changed = "" if value == f.default else "  (changed)"
        print(f"{name:<20} {shown!s:<5} {f.metadata['help']}{changed}")
    return 0


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(prog="vod", description="Find where a subject is talked about in a Twitch VOD")
    commands = parser.add_subparsers(required=True, metavar="command")
    p = commands.add_parser("index", help="download and transcribe a VOD")
    p.add_argument("link")
    p.add_argument("--again", action="store_true", help="throw the old transcript away and start over")
    p.set_defaults(run=do_index)
    p = commands.add_parser("search", help="search a transcribed VOD")
    p.add_argument("link")
    p.add_argument("subject")
    p.set_defaults(run=do_search)
    commands.add_parser("list", help="show all VODs").set_defaults(run=do_list)
    p = commands.add_parser("remove", help="delete a VOD's transcript")
    p.add_argument("link")
    p.set_defaults(run=do_remove)
    p = commands.add_parser("settings", help="show or change settings")
    p.add_argument("name", nargs="?", help="a setting, or reset")
    p.add_argument("value", nargs="?")
    p.set_defaults(run=do_settings)
    args = parser.parse_args(argv)

    conn = db.connect(config.data_dir() / "library.db")
    try:
        return args.run(conn, args)
    except KeyboardInterrupt:
        print("\nStopped. Run the same command again to continue where it was.")
        return 1
    except (SiteError, ValueError, RuntimeError) as e:
        print(f"\n{e}", file=sys.stderr)
        return 1
    finally:
        conn.close()
