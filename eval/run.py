"""Measures AI search on subjects whose answer we know.   run.py <engine.exe> <model.gguf> [--whole] [--pick=word,word] [--video=id] [--quotes]"""
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "companion"))
sys.stdout.reconfigure(errors="replace")
from app import config, db  # noqa: E402
from app.ai.find import find  # noqa: E402
from app.ai.local import Local  # noqa: E402
from app.search.embed import Embedder  # noqa: E402

whole = "--whole" in sys.argv
pick = next((a[7:].split(",") for a in sys.argv if a.startswith("--pick=")), [""])
conn, embedder, settings = db.connect(config.data_dir() / "library.db"), Embedder(), config.load()
started = time.time()
ai = Local(sys.argv[1], sys.argv[2])
try:
    ai.wait_until_ready()
    print(f"ready after {time.time() - started:.1f} s")
    for video_id, sets in json.loads((ROOT / "eval" / "queries.json").read_text()).items():
        if any(x.startswith("--video=") and x[8:] != video_id for x in sys.argv):
            continue
        video = db.find_video(conn, "twitch", video_id)
        hits = wanted = false = 0
        sets["absent"] = [q for q in sets["absent"] if any(p in q for p in pick)]
        for query, times in sets["present"].items():
            if not any(p in query for p in pick):
                continue
            t = time.time()
            found = find(conn, video, query, settings, embedder, ai, whole)
            ok = [any(r["start"] - 60 <= at <= r["end"] + 60 for r in found) for at in times]
            hits, wanted = hits + sum(ok), wanted + len(ok)
            print(f"{'ok  ' if all(ok) else 'MISS'} {time.time() - t:4.1f}s {query}: " + " | ".join(
                f"{int(r['start'])}{'' if r['confidence'] == 'strong' else '?'} {r['summary'][:70]}" for r in found[:5]), flush=True)
            if "--quotes" in sys.argv:
                for r in found[:3]:
                    print("        ", " / ".join(q["text"] for q in r["quotes"]))
        for query in sets["absent"]:
            t = time.time()
            found = find(conn, video, query, settings, embedder, ai, whole)
            sure = [r for r in found if r["confidence"] == "strong"]
            false += bool(sure)
            print(f"{'FALSE' if sure else 'ok  '} {time.time() - t:4.1f}s {query}: " + " | ".join(
                f"{int(r['start'])}{'' if r['confidence'] == 'strong' else '?'} {r['summary'][:70]}" for r in found[:4]), flush=True)
        print(f"\nfound {hits} of {wanted}; wrong 'yes' for {false} of {len(sets['absent'])} absent subjects")
finally:
    ai.close()
