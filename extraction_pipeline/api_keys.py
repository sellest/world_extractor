"""
API keys for the frontier-model providers.

Never stored in the repo or in config.yaml — both get shared. Keys live in
a small file under the user's home directory, next to the world registry,
which is what the dashboard writes when someone pastes one in.

Each provider can hold several keys under names the user picks (a personal
key and a work one, say); one of them is active, and only the names are
ever shown. The provider's usual environment variable still wins over all
of them when it is set, so an existing shell setup keeps working.

On disk::

    {"anthropic": {"keys": {"personal": "sk-..."}, "active": "personal"}}

A file written before keys had names holds a bare string per provider;
it's read as a single key named "saved" and rewritten on the next save.
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

ENV_VARS = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY", "gigachat": "GIGACHAT_CREDENTIALS"}
DEFAULT_KEYS_PATH = Path.home() / ".world_index" / "api_keys.json"

# What a key saved before names existed is called.
LEGACY_NAME = "saved"


def keys_path() -> Path:
    override = os.environ.get("WORLD_API_KEYS")
    return Path(override) if override else DEFAULT_KEYS_PATH


def _load(path: Path) -> dict[str, dict]:
    if not path.is_file():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    store: dict[str, dict] = {}
    for provider, value in raw.items():
        if isinstance(value, str):  # pre-names file
            store[provider] = {"keys": {LEGACY_NAME: value}, "active": LEGACY_NAME}
        else:
            store[provider] = {"keys": value.get("keys") or {}, "active": value.get("active")}
    return store


def _entry(provider: str) -> dict:
    return _load(keys_path()).get(provider) or {"keys": {}, "active": None}


def key_names(provider: str) -> list[str]:
    """The names this provider's keys are saved under, for the picker."""
    return sorted(_entry(provider)["keys"])


def active_name(provider: str) -> str | None:
    """Which saved key is in use, or None if none is saved. Falls back to
    the only key there is, so a store that somehow lost its `active` still
    works."""
    entry = _entry(provider)
    if entry["active"] in entry["keys"]:
        return entry["active"]
    return next(iter(sorted(entry["keys"])), None)


def key_for(provider: str) -> str | None:
    """The key to use, or None if there isn't one."""
    env = ENV_VARS.get(provider)
    if env and os.environ.get(env):
        return os.environ[env]
    entry = _entry(provider)
    name = active_name(provider)
    return entry["keys"].get(name) if name else None


def key_source(provider: str) -> str | None:
    """Where the key in use comes from: "environment", or the name it was
    saved under, or None. The dashboard says this out loud, since an
    environment variable silently outranks every saved key."""
    env = ENV_VARS.get(provider)
    if env and os.environ.get(env):
        return "environment"
    return active_name(provider)


def save_key(provider: str, name: str, key: str) -> None:
    """Saves (or replaces) the key under `name` and makes it the active
    one — pasting a key means wanting to use it."""
    name = name.strip()
    if not name:
        raise ValueError("a key needs a name")
    path = keys_path()
    store = _load(path)
    entry = store.setdefault(provider, {"keys": {}, "active": None})
    entry["keys"][name] = key.strip()
    entry["active"] = name
    _write(path, store)


def select_key(provider: str, name: str) -> None:
    path = keys_path()
    store = _load(path)
    entry = store.get(provider)
    if not entry or name not in entry["keys"]:
        raise KeyError(f"no key named {name!r} for {provider}")
    entry["active"] = name
    _write(path, store)


def forget_key(provider: str, name: str | None = None) -> None:
    """Removes one key (the active one by default). Another key, if there
    is one, becomes active so the provider doesn't end up with none."""
    path = keys_path()
    store = _load(path)
    entry = store.get(provider)
    if not entry:
        return
    name = name or active_name(provider)
    if entry["keys"].pop(name, None) is None:
        return
    if not entry["keys"]:
        store.pop(provider)
    elif entry["active"] == name:
        entry["active"] = sorted(entry["keys"])[0]
    _write(path, store)


def _write(path: Path, store: dict[str, dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(store, f, indent=2)
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.remove(tmp_name)
        raise
