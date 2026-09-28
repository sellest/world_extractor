"""
Multi-world registry: which named world lives where. A small JSON
file outside any single world's own folder, since it has to be
readable no matter which world ends up selected. Managed from the
dashboard; read by world_index.mcp_server.

A world is two paths: the vault its notes come from, and one output
root everything generated goes into. Every other path the pipeline
touches is derived from the output root (see WorldPaths) rather than
configured, so there is nothing else to pick, type or keep in sync.

A world may also list extra result/ folders (`sources`) that the database
is built from alongside its own — a second body of notes extracted
elsewhere, or an older pass kept where it is. Each carries the layer its
notes default to, so a rebuild never has to be told about them again.
"""
from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

# Re-exported so a caller holding a registry entry needn't know where layers
# are defined; the definitions themselves live in one place.
from extraction_pipeline.layers import ACCOUNT, ALL_LAYERS, CANON, REFERENCE  # noqa: F401

DEFAULT_REGISTRY_PATH = Path.home() / ".world_index" / "worlds.json"


@dataclass(frozen=True)
class WorldPaths:
    """The two paths a world is defined by, and every path the pipeline
    derives from them. The layout mirrors what the CLI stages already
    write by hand: extraction fills process/, merge writes process/merged/,
    alias review writes process/name_groups.json, combine writes result/,
    and world_index.build writes world.db (keeping older copies in
    backup/, which it creates as a sibling of the database).

    Canon and account notes are not separate layouts: which of the two a
    run extracts is chosen at extraction time and recorded per note, so
    everything lands in this one process/ and result/.
    """

    vault: Path
    out: Path

    @property
    def root(self) -> Path:
        return self.out

    @property
    def process(self) -> Path:
        return self.root / "process"

    @property
    def merged(self) -> Path:
        return self.process / "merged"

    @property
    def name_groups(self) -> Path:
        return self.process / "name_groups.json"

    @property
    def result(self) -> Path:
        return self.root / "result"

    @property
    def db(self) -> Path:
        return self.out / "world.db"

    @property
    def backup(self) -> Path:
        return self.out / "backup"


def registry_path() -> Path:
    override = os.environ.get("WORLD_REGISTRY")
    return Path(override) if override else DEFAULT_REGISTRY_PATH


def load_registry(path: Path | None = None) -> dict[str, dict | str]:
    """The raw registry, or {} if no file exists yet. Values are either a
    {"vault", "out"} entry or — written before the registry knew about
    anything but the database — a bare world.db path string."""
    path = path or registry_path()
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def save_registry(worlds: dict[str, dict | str], path: Path | None = None) -> None:
    path = path or registry_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(worlds, f, indent=2, ensure_ascii=False)
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.remove(tmp_name)
        raise


def entry_paths(entry: dict | str) -> WorldPaths | None:
    """A registry entry as WorldPaths, or None for a legacy entry — a bare
    database path has no vault or output root to derive from."""
    if not (isinstance(entry, dict) and entry.get("vault") and entry.get("out")):
        return None
    return WorldPaths(Path(entry["vault"]), Path(entry["out"]))


def entry_sources(entry: dict | str) -> list[tuple[Path, str]]:
    """(result/ folder, layer) pairs the database is built from: the
    world's own result/ first, then any extra folders it remembers."""
    paths = entry_paths(entry)
    if paths is None:
        return []
    sources = [(paths.result, CANON)]
    for source in (entry.get("sources") or []) if isinstance(entry, dict) else []:
        sources.append((Path(source["path"]), source.get("layer") or CANON))
    return sources


def entry_db(entry: dict | str) -> Path:
    """Where a registered world's database is, in either entry form."""
    paths = entry_paths(entry)
    return paths.db if paths else Path(entry)


def db_paths(path: Path | None = None) -> dict[str, Path]:
    """{world name: world.db} for everything actually registered."""
    return {name: entry_db(entry) for name, entry in load_registry(path).items()}


def available_dbs(path: Path | None = None) -> dict[str, Path]:
    """What a query can be pointed at: the registry, or — when it's empty —
    a single implicit "default" from $WORLD_DB, which is how a
    single-world setup worked before the registry existed. Empty when
    neither is present: there is deliberately no built-in path to fall
    back on, since one machine's world location is meaningless on
    another's."""
    worlds = db_paths(path)
    if not worlds:
        env = os.environ.get("WORLD_DB")
        if env:
            worlds["default"] = Path(env)
    return worlds


class WorldLookupError(Exception):
    """No world could be resolved, with a message saying what to do."""


NOTHING_REGISTERED = (
    "no worlds registered — save one in the dashboard's World card "
    "(or pass an explicit database path)"
)


def resolve_db(name: str | None = None, path: Path | None = None) -> Path:
    """The database to query: the named world, or the only one there
    is. Raises WorldLookupError — carrying the registered names — when
    the choice is ambiguous, unrecognized, or there's nothing to choose
    from."""
    worlds = available_dbs(path)
    if not worlds:
        raise WorldLookupError(NOTHING_REGISTERED)
    if name is not None:
        if name not in worlds:
            raise WorldLookupError(
                f"unknown world {name!r}; registered: {', '.join(sorted(worlds))}"
            )
        return worlds[name]
    if len(worlds) > 1:
        raise WorldLookupError(
            f"more than one world registered — name one of: {', '.join(sorted(worlds))}"
        )
    return next(iter(worlds.values()))


def resolve_vault(name: str | None = None, path: Path | None = None) -> Path:
    """The vault a world's notes come from — the same root the indexer read.

    Anything that reads a note behind a fact needs this, and it is not in the
    database: the build records which result/ folders it read, not the vault
    those notes were extracted from. So it comes from the registry, which is
    also what keeps the two in step when a vault moves.

    Raises WorldLookupError for a legacy entry (a bare database path), which
    records no vault at all. That has to be said rather than guessed — a
    wrong root would report every note as missing.
    """
    entries = load_registry(path)
    if not entries:
        if os.environ.get("WORLD_DB"):
            raise WorldLookupError(
                "$WORLD_DB names a database but no vault — register the world in the "
                "dashboard's World card so the notes behind its facts can be read"
            )
        raise WorldLookupError(NOTHING_REGISTERED)
    if name is None:
        if len(entries) > 1:
            raise WorldLookupError(
                f"more than one world registered — name one of: {', '.join(sorted(entries))}"
            )
        name = next(iter(entries))
    elif name not in entries:
        raise WorldLookupError(f"unknown world {name!r}; registered: {', '.join(sorted(entries))}")
    paths = entry_paths(entries[name])
    if paths is None:
        raise WorldLookupError(
            f"world {name!r} is registered as a bare database path with no vault — "
            "re-save it in the dashboard's World card so its notes can be read"
        )
    return paths.vault


def add_world(
    name: str, vault: Path, out: Path, sources: list[dict] | None = None, path: Path | None = None,
) -> dict[str, dict | str]:
    """`sources` are extra result/ folders to build from besides the
    world's own, each {"path": ..., "layer": "canon"|"account"}."""
    worlds = load_registry(path)
    entry: dict = {"vault": str(vault), "out": str(out)}
    if sources:
        entry["sources"] = [{"path": str(s["path"]), "layer": s.get("layer") or CANON} for s in sources]
    worlds[name] = entry
    save_registry(worlds, path)
    return worlds


def remove_world(name: str, path: Path | None = None) -> dict[str, dict | str]:
    worlds = load_registry(path)
    worlds.pop(name, None)
    save_registry(worlds, path)
    return worlds
