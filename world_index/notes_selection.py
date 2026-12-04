"""
Which notes a world reads, and what each folder's notes are.

The choice is remembered with the world, in notes_selection.json next to its
data, so `world update` with no flags and the dashboard's tree both follow
it. The file holds two sets of rules, keyed by a folder or note path relative
to the notes folder ("" is the notes folder itself):

    {"include": {"": true, "Context": true, "drafts/old.md": false},
     "layers": {"journal": "account"}}

The rule nearest a note decides. With no rule, a note is included unless it
sits in a folder named in the settings' exclude_dirs (Templates, Attachments
and the like), and its layer is canon. Rules are stored minimal: a folder
whose notes all agree gets one rule, so a new note in it follows the folder.

A world extracted before this file existed starts from what it already has:
the notes in its extraction plan, each with the layer it was extracted as.
"""
from __future__ import annotations

import json
from pathlib import Path, PurePosixPath

from extraction_pipeline.cache import atomic_write_json
from extraction_pipeline.layers import CANON, EXTRACTABLE_LAYERS
from extraction_pipeline.manifest import load_manifest

from . import worlds

FILE_NAME = "notes_selection.json"


def path_for(paths: worlds.WorldPaths) -> Path:
    return paths.out / FILE_NAME


def load(paths: worlds.WorldPaths) -> dict:
    path = path_for(paths)
    data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    return {"include": dict(data.get("include") or {}), "layers": dict(data.get("layers") or {})}


def current(paths: worlds.WorldPaths, exclude_dirs) -> tuple[dict, list[str]]:
    """The world's selection and its notes. With no saved selection, a world
    that was already extracted keeps exactly its notes and their layers."""
    notes = list_notes(paths)
    manifest = None if path_for(paths).is_file() else load_manifest(paths.process)
    if not manifest:
        return load(paths), notes
    layers: dict[str, str] = {}
    for entries in manifest["schemas"].values():
        for note, entry in entries.items():
            for key in entry["chunks"].values():
                tail = key.rsplit(":", 1)[-1]
                layers.setdefault(note, tail if tail in EXTRACTABLE_LAYERS else CANON)
            layers.setdefault(note, CANON)
    selected = {n for n in notes if n in layers}
    seeded = set_selected({"include": {}, "layers": {}}, notes, selected, exclude_dirs)
    seeded["layers"] = _compress({n: layers.get(n, CANON) for n in notes}, CANON, None)
    return seeded, notes


def save(paths: worlds.WorldPaths, data: dict) -> None:
    atomic_write_json(path_for(paths), {"include": data["include"], "layers": data["layers"]})


def list_notes(paths: worlds.WorldPaths) -> list[str]:
    """Every .md file in the notes folder, as relative POSIX paths. Hidden
    folders (.git, .obsidian) and the world's own output folder are left out."""
    vault = paths.vault.resolve()
    out = paths.out.resolve()
    notes = []
    for path in vault.rglob("*.md"):
        relative = path.relative_to(vault)
        if any(part.startswith(".") for part in relative.parts[:-1]) or path.resolve().is_relative_to(out):
            continue
        notes.append(relative.as_posix())
    return sorted(notes)


def _parents(note: str) -> list[str]:
    """Folders holding a note, nearest first, ending with "" (the notes folder)."""
    return [p.as_posix() for p in PurePosixPath(note).parents if p.as_posix() != "."] + [""]


def _value(rules: dict, note: str, default, excluded: set[str] | None):
    if note in rules:
        return rules[note]
    for folder in _parents(note):
        if folder in rules:
            return rules[folder]
        if excluded and folder and PurePosixPath(folder).name.lower() in excluded:
            return False
    return default


def _excluded(exclude_dirs) -> set[str]:
    return {d.lower() for d in exclude_dirs}


def resolve(data: dict, notes: list[str], exclude_dirs) -> dict[str, dict]:
    """{note: {"selected": bool, "layer": str}} for every note."""
    excluded = _excluded(exclude_dirs)
    return {note: {"selected": bool(_value(data["include"], note, True, excluded)),
                   "layer": _value(data["layers"], note, CANON, None)} for note in notes}


def by_layer(data: dict, notes: list[str], exclude_dirs) -> dict[str, list[str]]:
    """The selected notes, grouped by layer: one extraction run per group."""
    groups: dict[str, list[str]] = {}
    for note, state in resolve(data, notes, exclude_dirs).items():
        if state["selected"]:
            groups.setdefault(state["layer"], []).append(note)
    return groups


def _compress(desired: dict[str, object], default, excluded: set[str] | None) -> dict:
    """The fewest rules that give every note its desired value. Each folder
    either keeps what it inherits or gets a rule of its own, whichever needs
    fewer rules in all; on a tie, rules on folders beat rules on single notes,
    so a note added later follows its folder."""
    children: dict[str, set[str]] = {}
    direct: dict[str, list[str]] = {}
    for note in desired:
        parts = note.split("/")
        direct.setdefault("/".join(parts[:-1]), []).append(note)
        for depth in range(len(parts) - 1):
            children.setdefault("/".join(parts[:depth]), set()).add("/".join(parts[:depth + 1]))
    memo: dict = {}

    def best(folder: str, inherited) -> dict:
        if excluded and folder and PurePosixPath(folder).name.lower() in excluded:
            inherited = False
        key = (folder, json.dumps(inherited))
        if key in memo:
            return memo[key]
        options = [inherited] + [v for v in {json.dumps(desired[n]): desired[n] for n in _inside(folder)}.values()
                                 if v != inherited]
        found = None
        for value in options:
            rules = {} if value == inherited else {folder: value}
            for child in sorted(children.get(folder, ())):
                rules.update(best(child, value))
            rules.update({n: desired[n] for n in direct.get(folder, []) if desired[n] != value})
            if found is None or _weight(rules) < _weight(found):
                found = rules
        memo[key] = found
        return found

    def _weight(rules: dict) -> tuple[int, int]:
        return len(rules), sum(1 for key in rules if key in desired)

    def _inside(folder: str) -> list[str]:
        prefix = folder + "/" if folder else ""
        return [n for n in desired if n.startswith(prefix)]

    return best("", default) if desired else {}


def set_selected(data: dict, notes: list[str], selected: set[str], exclude_dirs) -> dict:
    """Rules for exactly these notes selected; the layers are kept."""
    desired = {note: note in selected for note in notes}
    return {"include": _compress(desired, True, _excluded(exclude_dirs)), "layers": data["layers"]}


def _under(note: str, path: str) -> bool:
    path = path.strip("/")
    return not path or note == path or note.startswith(path + "/")


def include(data: dict, notes: list[str], path: str, value: bool, exclude_dirs) -> dict:
    """Tick or untick a folder or a note, with everything in it."""
    matched = [n for n in notes if _under(n, path)]
    if not matched:
        raise ValueError(f"no notes at {path!r}")
    current = resolve(data, notes, exclude_dirs)
    selected = {n for n in notes if (value if n in matched else current[n]["selected"])}
    return set_selected(data, notes, selected, exclude_dirs)


def set_layer(data: dict, notes: list[str], path: str, layer: str) -> dict:
    """Give a folder's notes (or one note) a layer."""
    if layer not in EXTRACTABLE_LAYERS:
        raise ValueError(f"unknown layer {layer!r}; choose from {', '.join(EXTRACTABLE_LAYERS)}")
    matched = {n for n in notes if _under(n, path)}
    if not matched:
        raise ValueError(f"no notes at {path!r}")
    current = resolve(data, notes, [])
    desired = {n: (layer if n in matched else current[n]["layer"]) for n in notes}
    return {"include": data["include"], "layers": _compress(desired, CANON, None)}


def tree(data: dict, notes: list[str], exclude_dirs) -> dict:
    """Nested folders for the dashboard: each {"path", "name", "folders",
    "notes": [{"path", "name", "selected", "layer"}], "total", "selected",
    "layer"} — a folder's layer is "mixed" when its notes differ."""
    states = resolve(data, notes, exclude_dirs)
    root = {"path": "", "name": "", "folders": {}, "notes": [], "total": 0, "selected": 0}
    for note in notes:
        node = root
        parts = note.split("/")
        for depth, part in enumerate(parts[:-1]):
            node = node["folders"].setdefault(part, {
                "path": "/".join(parts[:depth + 1]), "name": part, "folders": {}, "notes": [],
                "total": 0, "selected": 0})
        node["notes"].append({"path": note, "name": parts[-1], **states[note]})

    def count(node: dict) -> dict:
        node["folders"] = [count(child) for _, child in sorted(node["folders"].items(), key=lambda i: i[0].lower())]
        node["total"] = len(node["notes"]) + sum(f["total"] for f in node["folders"])
        node["selected"] = sum(n["selected"] for n in node["notes"]) + sum(f["selected"] for f in node["folders"])
        layers = {n["layer"] for n in node["notes"]} | {f["layer"] for f in node["folders"]}
        node["layer"] = layers.pop() if len(layers) == 1 else "mixed"
        return node

    return count(root)
