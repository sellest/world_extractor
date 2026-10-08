"""
MCP Setup — registers the world_index server in Claude Desktop's JSON
config or ChatGPT desktop / Codex's shared TOML config, so questions can be
answered in the desktop app's plain chat, no terminal. Mirrors the manual
steps in world_index/MCP_README.md exactly; this just computes the
entry from the running interpreter/repo instead of hand-typing it, and
merges it in without disturbing any other servers already configured.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

from ..cache import atomic_write_json

REPO_ROOT = Path(__file__).resolve().parents[2]
CLIENTS = {"claude": "Claude Desktop", "chatgpt": "ChatGPT desktop / Codex"}


def _server_key(client: str) -> str:
    if client not in CLIENTS:
        raise ValueError(f"Unknown MCP client: {client}")
    return "mcp_servers" if client == "chatgpt" else "mcpServers"


def default_config_path(client: str = "claude") -> Path:
    """The Claude desktop app's config file. Windows and macOS only — the
    desktop app doesn't ship for Linux."""
    _server_key(client)
    if client == "chatgpt":
        root = Path(os.environ["CODEX_HOME"]) if os.environ.get("CODEX_HOME") else Path.home() / ".codex"
        return root / "config.toml"
    if sys.platform == "win32":
        return Path(os.environ["APPDATA"]) / "Claude" / "claude_desktop_config.json"
    return Path.home() / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"


def build_world_server_entry(
    db_path: Path | None, python_exe: Path | None = None, repo_root: Path | None = None,
) -> dict:
    """The exact server entry from MCP_README.md. `command` must be the
    venv's own python (it has `mcp` and the project deps) — python_exe
    defaults to the interpreter currently running this, which for the GUI
    is always the venv's, matching that requirement without asking the
    user to locate it by hand.

    `env` always carries PYTHONPATH (never just `cwd` alone, and never
    omitted): observed in practice that some MCP clients don't reliably
    honor `cwd` for `-m` module resolution when a server config has no
    `env` key at all, which surfaces as `ModuleNotFoundError:
    No module named 'world_index'` despite `cwd` being correct."""
    root = str(repo_root or REPO_ROOT)
    entry = {
        "command": str(python_exe or Path(sys.executable)),
        "args": ["-m", "world_index.mcp_server"],
        "cwd": root,
        "env": {"PYTHONPATH": root},
    }
    if db_path is not None:
        entry["env"]["WORLD_DB"] = str(db_path)
    return entry


def read_config(config_path: Path, client: str = "claude") -> dict:
    """The existing config, or an empty dict if the file doesn't exist yet
    (a fresh desktop app install with no MCP servers configured)."""
    _server_key(client)
    if not config_path.is_file():
        if client == "chatgpt":
            import tomlkit
            return tomlkit.document()
        return {}
    if client == "chatgpt":
        import tomlkit
        return tomlkit.parse(config_path.read_text(encoding="utf-8"))
    return json.loads(config_path.read_text(encoding="utf-8"))


def merge_world_server(config: dict, entry: dict) -> dict:
    """A NEW config dict with mcpServers.world set to `entry` — every
    other key (other servers, other top-level settings) preserved
    untouched, since a real desktop config commonly already has unrelated
    content that has to survive this."""
    merged = dict(config)
    servers = dict(merged.get("mcpServers", {}))
    servers["world"] = entry
    merged["mcpServers"] = servers
    return merged


def describe_status(config_path: Path, entry: dict, client: str = "claude") -> dict:
    """Read-only check: does the config file exist, what other MCP
    servers are already registered, is "world" present, and if so does
    it already match `entry` — without writing anything."""
    config = read_config(config_path, client)
    servers = config.get(_server_key(client), {})
    current = servers.get("world")
    return {
        "config_exists": config_path.is_file(),
        "other_servers": sorted(k for k in servers if k != "world"),
        "world_present": current is not None,
        "up_to_date": current == entry,
    }


def preview(entry: dict, client: str = "claude") -> tuple[str, str]:
    key = _server_key(client)
    if client == "chatgpt":
        import tomlkit
        return "toml", tomlkit.dumps({key: {"world": entry}})
    return "json", json.dumps({key: {"world": entry}}, indent=2)


def install(config_path: Path, entry: dict, client: str = "claude") -> dict:
    """Merges `entry` into the config at config_path and writes it back
    atomically. If the file already existed, a `.bak` copy is kept
    alongside it first — this edits a file outside the repo/git's safety
    net, so an accidental bad merge should be trivially recoverable."""
    config = read_config(config_path, client)
    if client == "chatgpt":
        import tomlkit
        key = _server_key(client)
        if key not in config:
            config[key] = tomlkit.table()
        config[key]["world"] = entry
        text = tomlkit.dumps(config)
        tomlkit.parse(text)  # validate before touching the existing file
        config_path.parent.mkdir(parents=True, exist_ok=True)
        if config_path.is_file():
            shutil.copy2(config_path, config_path.with_name(config_path.name + ".bak"))
        fd, tmp_name = tempfile.mkstemp(dir=config_path.parent, prefix=".tmp-", suffix=".toml")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
            os.replace(tmp_name, config_path)
        finally:
            if os.path.exists(tmp_name):
                os.remove(tmp_name)
        return config
    if config_path.is_file():
        shutil.copy2(config_path, config_path.with_name(config_path.name + ".bak"))
    merged = merge_world_server(config, entry)
    atomic_write_json(config_path, merged)
    return merged
