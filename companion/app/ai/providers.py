"""Which AI to use. Keys are in Windows Credential Manager and never leave this program except to their own provider."""
import json
import os
from dataclasses import dataclass
from urllib.parse import urlsplit

import keyring

from ..config import data_dir
from . import install
from .base import AIError, Provider


@dataclass(frozen=True)
class Info:
    label: str
    url: str = ""
    key_page: str = ""


LOCAL, CUSTOM = "local", "custom"
PROVIDERS = {
    LOCAL: Info("On this PC"),
    "openai": Info("OpenAI (GPT)", "https://api.openai.com/v1", "https://platform.openai.com/api-keys"),
    "gemini": Info("Google Gemini", "https://generativelanguage.googleapis.com/v1beta/openai", "https://aistudio.google.com/apikey"),
    "claude": Info("Anthropic Claude", "https://api.anthropic.com", "https://platform.claude.com/settings/keys"),
    "openrouter": Info("OpenRouter (many models)", "https://openrouter.ai/api/v1", "https://openrouter.ai/settings/keys"),
    "mistral": Info("Mistral", "https://api.mistral.ai/v1", "https://console.mistral.ai/api-keys"),
    "deepseek": Info("DeepSeek", "https://api.deepseek.com/v1", "https://platform.deepseek.com/api_keys"),
    "xai": Info("xAI (Grok)", "https://api.x.ai/v1", "https://console.x.ai"),
    "groq": Info("Groq", "https://api.groq.com/openai/v1", "https://console.groq.com/keys"),
    CUSTOM: Info("Other (Ollama, LM Studio...)"),
}


def _service():
    # A test copy with its own data folder must not touch the real keys.
    return "vod-search" + (f" {data_dir()}" if os.environ.get("VOD_SEARCH_DATA") else "")


def _key(name) -> str:
    return keyring.get_password(_service(), name) or ""


def _forget_key(name):
    try:
        keyring.delete_password(_service(), name)
    except keyring.errors.PasswordDeleteError:
        pass


def _path():
    return data_dir() / "ai.json"


def _load() -> dict:
    try:
        saved = json.loads(_path().read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        saved = {}
    saved = saved if isinstance(saved, dict) else {}
    models = saved.get("models")
    return {"active": saved.get("active") if saved.get("active") in PROVIDERS else LOCAL,
            "models": models if isinstance(models, dict) else {}, "url": str(saved.get("url") or "")}


def _save(saved):
    temporary = _path().with_suffix(".tmp")
    temporary.write_text(json.dumps(saved, indent=2), encoding="utf-8")
    temporary.replace(_path())


def check_url(url: str) -> str:
    parts = urlsplit(url.strip())
    on_this_pc = parts.hostname in ("localhost", "127.0.0.1", "::1")
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.query:
        raise AIError("The address should look like http://localhost:11434/v1")
    if parts.scheme == "http" and not on_this_pc:
        raise AIError("An address outside this PC must start with https, or others could read your key and transcripts")
    return url.strip().rstrip("/")


def is_ready(name, saved=None) -> bool:
    saved = saved or _load()
    if name == LOCAL:
        return install.installed()
    if not saved["models"].get(name):
        return False
    return bool(saved["url"]) if name == CUSTOM else bool(_key(name))


def is_private(name, saved=None) -> bool:
    """True if the transcript stays on this PC."""
    url = (saved or _load())["url"]
    return name == LOCAL or name == CUSTOM and urlsplit(url).hostname in ("localhost", "127.0.0.1", "::1")


def describe() -> dict:
    saved = _load()
    return {"active": saved["active"], "providers": [
        {"id": name, "label": info.label, "key_page": info.key_page, "has_key": name != LOCAL and bool(_key(name)),
         "model": saved["models"].get(name, ""), "url": saved["url"] if name == CUSTOM else "",
         "ready": is_ready(name, saved), "private": is_private(name, saved)} for name, info in PROVIDERS.items()]}


def describe_active() -> dict:
    current = describe()
    return next({k: p[k] for k in ("label", "ready", "private")} for p in current["providers"] if p["id"] == current["active"])


def configure(name, key=None, model=None, url=None, activate=False):
    """Only what is given changes. The first time a provider is complete, it becomes the one in use."""
    if name not in PROVIDERS:
        raise AIError("That AI is not supported")
    saved = _load()
    was_ready = is_ready(name, saved)
    if url is not None and name == CUSTOM:
        url = check_url(url)
        if url != saved["url"]:
            _forget_key(name)  # a key is only ever sent to the address it was entered for
            saved["models"].pop(name, None)
        saved["url"] = url
    if key is not None and name != LOCAL:
        key = key.strip()
        if not key.isascii() or not key.isprintable() or " " in key:
            raise AIError("That does not look like a key")
        if key:
            keyring.set_password(_service(), name, key)
    if model is not None and name != LOCAL:
        saved["models"][name] = model.strip()
    if activate and not is_ready(name, saved):
        raise AIError("Finish setting up this AI first")
    if activate or (name != LOCAL and not was_ready and is_ready(name, saved)):
        saved["active"] = name
    _save(saved)


def forget(name):
    if name not in PROVIDERS or name == LOCAL:
        raise AIError("There is no key to remove")
    _forget_key(name)
    saved = _load()
    saved["models"].pop(name, None)
    if name == CUSTOM:
        saved["url"] = ""
    if saved["active"] == name:
        saved["active"] = LOCAL
    _save(saved)


def in_use() -> tuple[str, str]:
    """(provider, model), also to recognise an earlier answer."""
    saved = _load()
    name = saved["active"]
    return name, install.MODEL[0] if name == LOCAL else saved["models"].get(name, "")


def make(name=None) -> Provider:
    """The local one starts right away and takes graphics memory until it is closed."""
    saved = _load()
    name = name or saved["active"]
    if name not in PROVIDERS:
        raise AIError("That AI is not supported")
    info, model = PROVIDERS[name], saved["models"].get(name, "")
    if name == LOCAL:
        if not install.installed():
            raise AIError("The AI on this PC is not installed yet. See Settings.")
        from .local import Local
        return Local(install.engine_path(), install.model_path())
    key = _key(name)
    if name == CUSTOM:
        if not saved["url"]:
            raise AIError("Fill in the address first")
    elif not key:
        raise AIError(f"Fill in a key for {info.label} first")
    if name == "claude":
        from .claude import Claude
        return Claude(key, model)
    from .openai_compatible import OpenAICompatible
    return OpenAICompatible("The other AI" if name == CUSTOM else info.label,
                            saved["url"] if name == CUSTOM else info.url, key, model)
