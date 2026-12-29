"""Where data lives, and the settings a user may change. The defaults are the recommended values."""
import dataclasses
import json
import os
from dataclasses import dataclass, field
from pathlib import Path


os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")  # read when huggingface_hub is imported


def data_dir() -> Path:
    path = Path(os.environ.get("VOD_SEARCH_DATA") or Path(os.environ["LOCALAPPDATA"]) / "vod-search")
    path.mkdir(parents=True, exist_ok=True)
    return path


def setting(default, group, label, help, choices=None, low=None, high=None):
    return field(default=default, metadata={"group": group, "label": label, "help": help, "choices": choices, "low": low, "high": high})


TRANSCRIBING, RESULTS = "Transcribing", "Search results"


@dataclass(frozen=True)
class Settings:
    batch_size: int = setting(8, TRANSCRIBING, "Batch size", "Higher is a little faster but uses more graphics memory", choices=(4, 8, 16))
    word_timestamps: bool = setting(True, TRANSCRIBING, "Exact-word jumps", "Jump to the exact word instead of the start of the sentence")
    language: str = setting("en", TRANSCRIBING, "Language", "Language spoken in the videos, or auto", choices=("en", "auto"))
    youtube_captions: bool = setting(True, TRANSCRIBING, "Use YouTube captions", "Ready in seconds, without the graphics card. "
                                     "Whisper is used when a video has none")
    keep_audio: bool = setting(False, TRANSCRIBING, "Keep audio", "Keep the downloaded audio after transcribing")
    start_early_seconds: int = setting(10, RESULTS, "Start early (seconds)", "Start playback this long before a match", low=0, high=60)
    group_gap_seconds: int = setting(90, RESULTS, "Group matches (seconds)", "Matches closer together than this count as one discussion",
                                     low=10, high=600)
    chat_hints: bool = setting(True, RESULTS, "Use chat as a hint", "What viewers write helps to find moments, but never counts as proof. "
                               "The chat is downloaded from Twitch in the background")
    close_spelling: int = setting(80, RESULTS, "Spelling match (percent)", "How similar a misspelled word must be, in percent", low=70, high=100)


FIELDS = {f.name: f for f in dataclasses.fields(Settings)}


def check(name, value):
    """Returns value with the right type, or raises ValueError with a message for the user."""
    if name not in FIELDS:
        raise ValueError(f"Unknown setting '{name}'. Choose from: {', '.join(FIELDS)}")
    f, meta = FIELDS[name], FIELDS[name].metadata
    if f.type is bool or isinstance(f.default, bool):
        words = {"true": True, "on": True, "yes": True, "false": False, "off": False, "no": False}
        value = words.get(str(value).lower())
        if value is None:
            raise ValueError(f"{name} must be on or off")
        return value
    if isinstance(f.default, int):
        try:
            value = int(str(value))
        except ValueError:
            raise ValueError(f"{name} must be a whole number") from None
        if meta["low"] is not None and not meta["low"] <= value <= meta["high"]:
            raise ValueError(f"{name} must be between {meta['low']} and {meta['high']}")
    if meta["choices"] and value not in meta["choices"]:
        raise ValueError(f"{name} must be one of: {', '.join(map(str, meta['choices']))}")
    return value


def _saved() -> dict:
    try:
        saved = json.loads((data_dir() / "settings.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}
    good = {}
    for name, value in saved.items() if isinstance(saved, dict) else ():
        try:
            good[name] = check(name, value)
        except ValueError:
            pass  # a bad or outdated entry falls back to the default
    return good


def load() -> Settings:
    return Settings(**_saved())


def _write(saved):
    path = data_dir() / "settings.json"
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(saved, indent=2), encoding="utf-8")
    temporary.replace(path)


def save(name, value) -> Settings:
    _write({**_saved(), name: check(name, value)})
    return load()


def reset() -> Settings:
    _write({})
    return load()


def describe() -> list[dict]:
    """Everything the settings page needs to draw itself."""
    current = load()
    return [{"name": name, "value": getattr(current, name), "default": f.default, **f.metadata}
            for name, f in FIELDS.items()]
