"""Test 5: speed and VRAM at batch size 4, 8 and 16.   bench.py [audio file]"""
import json
import subprocess
import sys
import threading
import time

from common import AUDIO_TYPES, DATA, decode, load_pipeline, media_seconds, transcribe

CLIP_SECONDS = 600
VOD_SECONDS = 18834  # the 5h 13m stream from the design


def child(path, start, batch):
    try:
        t = time.time()
        pipe = load_pipeline()
        load = time.time() - t
        audio = decode(path, start, CLIP_SECONDS)
        transcribe(pipe, audio[:16000 * 30], batch)  # warm up, not measured
        t = time.time()
        segments = transcribe(pipe, audio, batch)
        took = time.time() - t
        result = {"load": load, "took": took, "seconds": len(audio) / 16000,
                  "words": sum(len(s.text.split()) for s in segments),
                  "longest": max((s.end - s.start for s in segments), default=0)}
    except RuntimeError as e:
        result = {"error": str(e)}
    print(json.dumps(result))


def vram():
    return int(subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                              check=True, capture_output=True, text=True).stdout.split()[0])


def main():
    if len(sys.argv) > 1:
        path = sys.argv[1]
    else:
        files = [p for p in DATA.iterdir() if p.suffix in AUDIO_TYPES]
        if not files:
            sys.exit("No audio in phase0\\data yet. Run timing.py first.")
        path = str(max(files, key=lambda p: p.stat().st_mtime))
    start = max(0, media_seconds(path) / 2 - CLIP_SECONDS / 2)
    print(f"File: {path}\n")
    print("batch | speed   | 5h13m would take | VRAM peak (all / ours) | words | longest segment")
    for batch in (4, 8, 16):
        before = peak = vram()
        done = threading.Event()

        def watch():
            nonlocal peak
            while not done.is_set():
                peak = max(peak, vram())
                done.wait(0.1)

        watcher = threading.Thread(target=watch)
        watcher.start()
        try:
            run = subprocess.run([sys.executable, __file__, "--child", path, str(start), str(batch)],
                                 stdout=subprocess.PIPE, text=True)
        finally:
            done.set()
            watcher.join()
        if run.returncode:
            print(f"{batch:5} | FAILED, exit code {run.returncode} (peak {peak} MB)")
            continue
        r = json.loads(run.stdout.splitlines()[-1])
        if "error" in r:
            print(f"{batch:5} | FAILED: {r['error']} (peak {peak} MB)")
            continue
        speed = r["seconds"] / r["took"]
        print(f"{batch:5} | {speed:5.1f}x  | {VOD_SECONDS / speed / 60:9.1f} min    | "
              f"{peak:5} / {peak - before:5} MB       | {r['words']:5} | {r['longest']:.1f} s", flush=True)


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == "--child":
        child(sys.argv[2], float(sys.argv[3]), int(sys.argv[4]))
    else:
        main()
