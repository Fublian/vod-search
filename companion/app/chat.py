"""Downloads what viewers wrote. Only a hint: a problem here never stops a transcription or a search."""
import json
import logging
import re
import shutil
import subprocess
import sys
import threading
import zipfile

from . import config, db
from .ai.install import Installer
from .process import end_with_us
from .sites import SITES

log = logging.getLogger(__name__)

TOOL = ("TwitchDownloaderCLI-1.56.7-Windows-x64.zip",
        "https://github.com/lay295/TwitchDownloader/releases/download/1.56.7/TwitchDownloaderCLI-1.56.7-Windows-x64.zip",
        "8d726dd16899c58cee30964fd6c0619740fc7b88999829bb5d2be2873d938793")
LINE = re.compile(r"\[(\d+):(\d\d):(\d\d)\] (.+?): (.*)")
BOTS = {"nightbot", "streamelements", "streamlabs", "moobot", "fossabot", "wizebot", "botrixoficial", "botrix", "sery_bot"}


def tool_path():
    return config.data_dir() / "chat" / "tool-1.56.7" / "TwitchDownloaderCLI.exe"


def read_messages(path) -> list[tuple[str, float, int]]:
    """(message, seconds, number of the user), without bots and commands. Names are not kept."""
    users, messages = {}, []
    with open(path, encoding="utf-8-sig") as f:
        for line in f:
            match = LINE.match(line)
            if not match:
                continue
            hours, minutes, seconds, name, text = match.groups()
            if text := useful(name, text):
                at = int(hours) * 3600 + int(minutes) * 60 + int(seconds)
                messages.append((text, at, users.setdefault(name, len(users))))
    return messages


def useful(name, text) -> str:
    """What is left of a message without names, or nothing if it is a command or from a bot."""
    text = " ".join(re.sub(r"@[\w.-]+", " ", text).split())[:500]  # @names are viewers, not subjects
    return "" if text.startswith("!") or name.lower().lstrip("@") in BOTS else text


def read_own(found) -> list[tuple[str, float, int]]:
    """The same from (name, text, seconds, user)."""
    users, messages = {}, []
    for name, text, at, user in found:
        if text := useful(name, text):
            messages.append((text, at, users.setdefault(user, len(users))))
    return messages


def read_youtube(path) -> list[tuple[str, float, int]]:
    """The same from the chat that yt-dlp saves: one JSON object for each line."""
    users, messages = {}, []
    with open(path, encoding="utf-8") as f:
        for line in f:
            try:
                replay = json.loads(line)["replayChatItemAction"]
                at = int(replay["videoOffsetTimeMsec"]) / 1000
                items = [a["addChatItemAction"]["item"] for a in replay["actions"] if "addChatItemAction" in a]
                for item in items:
                    m = item.get("liveChatTextMessageRenderer") or item.get("liveChatPaidMessageRenderer")
                    if not m or at <= 0:  # memberships and such; 0 is the waiting room, from before the start
                        continue
                    text = "".join(r.get("text", " ") for r in (m.get("message") or {}).get("runs", []))  # no emoji
                    if text := useful((m.get("authorName") or {}).get("simpleText", ""), text):
                        messages.append((text, at, users.setdefault(m["authorExternalChannelId"], len(users))))
            except (ValueError, LookupError, TypeError, AttributeError):
                continue  # another kind of line
    return messages


class ChatDownloads:
    """One at a time, next to a running transcription: it uses the network, not the graphics card."""

    def __init__(self):
        self.changed = threading.Condition()
        self.queue = []
        self.active = None
        self.fraction = 0.0
        self.failed = set()  # not tried again until the companion restarts
        self.process = None
        self.stopping = False
        self.closing = False
        self.installer = None
        self.thread = threading.Thread(target=self._run, daemon=True)

    @property
    def busy(self):
        return self.active is not None or bool(self.queue)

    def describe(self, conn, video) -> dict:
        key = (video["site"], video["site_id"])
        row = conn.execute("SELECT messages FROM chat_status WHERE video_id=?", (video["id"],)).fetchone()
        state = ("ready" if row else "downloading" if key == self.active else "waiting" if key in self.queue
                 else "failed" if key in self.failed else "none")
        return {"state": state, "progress": round(self.fraction, 2) if state == "downloading" else 0}

    def want(self, conn, video):
        """Gets the chat if we do not have it and the user wants it."""
        key = (video["site"], video["site_id"])
        if not config.load().chat_hints or self.describe(conn, video)["state"] != "none":
            return
        if not SITES[key[0]].own_chat and SITES[key[0]].chat_command(key[1], config.data_dir()) is None:
            return
        with self.changed:
            self.queue.append(key)
            if not self.thread.is_alive() and not self.closing:
                self.thread.start()
            self.changed.notify_all()

    def cancel(self, site, site_id):
        with self.changed:
            if (site, site_id) in self.queue:
                self.queue.remove((site, site_id))
            if (site, site_id) == self.active:
                self._stop()

    def close(self):
        with self.changed:
            self.closing = True
            self.queue.clear()
            self._stop()
            self.changed.notify_all()

    def _stop(self):
        self.stopping = True
        if self.installer:
            self.installer.stopping = True
        if self.process:
            self.process.kill()

    def _run(self):
        while not self.closing:
            with self.changed:
                if not self.queue:
                    self.changed.wait(timeout=5)
                if self.closing or not self.queue:
                    continue
                self.active, self.fraction, self.stopping = self.queue.pop(0), 0.0, False
            try:
                self._get(*self.active)
            except Exception as e:
                if not self.stopping:
                    log.warning("No chat for %s: %s: %s", self.active, type(e).__name__, e)
                    self.failed.add(self.active)
            self.active = None

    def _install(self):
        if tool_path().is_file():
            return
        folder = tool_path().parent
        folder.parent.mkdir(parents=True, exist_ok=True)
        archive = folder.parent / TOOL[0]
        self.installer = Installer()
        self.installer.stopping = self.stopping
        try:
            self.installer._download(TOOL[1], archive, TOOL[2])
        finally:
            self.installer = None
        unpacked = folder.with_name("unpacking")
        shutil.rmtree(unpacked, ignore_errors=True)
        with zipfile.ZipFile(archive) as z:
            z.extractall(unpacked)
        unpacked.rename(folder)
        archive.unlink()

    def _get(self, site, site_id):
        folder = config.data_dir() / "chat"
        folder.mkdir(exist_ok=True)
        target = folder / f"{site}-{site_id}.txt"
        command = SITES[site].chat_command(site_id, target)

        def progress(fraction):
            self.fraction = fraction

        try:
            if SITES[site].own_chat:
                messages = read_own(SITES[site].get_chat(site_id, progress, lambda: self.stopping))
            elif site == "youtube":
                self._download([sys.executable, "-m", "yt_dlp", *command])
                saved = target.with_name(target.name + ".live_chat.json")
                messages = read_youtube(saved) if saved.exists() else []  # most videos have no chat
            else:
                self._install()
                self._download([str(tool_path()), *command])
                messages = read_messages(target)
        finally:
            for left in folder.glob(target.name + "*"):
                left.unlink()
        conn = db.connect(config.data_dir() / "library.db")
        try:
            video = db.find_video(conn, site, site_id)
            if site == "youtube" and video and video["duration_s"] and messages and max(m[1] for m in messages) > video["duration_s"] + 600:
                raise RuntimeError("the chat is longer than the video, so its times cannot be trusted")
            if video:  # it may have been deleted meanwhile
                db.save_chat(conn, video["id"], messages)
                log.info("Chat of %s %s: %d messages", site, site_id, len(messages))
        finally:
            conn.close()

    def _download(self, command):
        with self.changed:
            if self.stopping:
                raise RuntimeError("Stopped")
            self.process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                            stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW)
        release = end_with_us(self.process)
        try:
            last = b""
            while block := self.process.stdout.read1(4096):
                last = (last + block)[-300:]
                if percent := re.findall(rb"(\d{1,3})%", last):
                    self.fraction = min(100, int(percent[-1])) / 100
            if self.process.wait() != 0:
                raise RuntimeError(last.decode(errors="replace").strip()[-200:])
        finally:
            self.process.kill()
            self.process.stdout.close()
            release()
            self.process = None
