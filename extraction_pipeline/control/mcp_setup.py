"""
MCP Setup — merges the world_index MCP server into the Claude desktop
app's config (claude_desktop_config.json), so world questions can be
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
from pathlib import Path

from ..cache import atomic_write_json

REPO_ROOT = Path(__file__).resolve().parents[2]


def default_config_path() -> Path:
    """The Claude desktop app's config file. Windows and macOS only — the
    desktop app doesn't ship for Linux."""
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


def read_config(config_path: Path) -> dict:
    """The existing config, or an empty dict if the file doesn't exist yet
    (a fresh desktop app install with no MCP servers configured)."""
    if not config_path.is_file():
        return {}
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


def describe_status(config_path: Path, entry: dict) -> dict:
    """Read-only check: does the config file exist, what other MCP
    servers are already registered, is "world" present, and if so does
    it already match `entry` — without writing anything."""
    config = read_config(config_path)
    servers = config.get("mcpServers", {})
    current = servers.get("world")
    return {
        "config_exists": config_path.is_file(),
        "other_servers": sorted(k for k in servers if k != "world"),
        "world_present": current is not None,
        "up_to_date": current == entry,
    }


def install(config_path: Path, entry: dict) -> dict:
    """Merges `entry` into the config at config_path and writes it back
    atomically. If the file already existed, a `.bak` copy is kept
    alongside it first — this edits a file outside the repo/git's safety
    net, so an accidental bad merge should be trivially recoverable."""
    config = read_config(config_path)
    if config_path.is_file():
        shutil.copy2(config_path, config_path.with_name(config_path.name + ".bak"))
    merged = merge_world_server(config, entry)
    atomic_write_json(config_path, merged)
    return merged
