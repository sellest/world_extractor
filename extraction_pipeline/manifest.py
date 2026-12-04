"""Current extraction units, independent of the reusable on-disk cache."""
from __future__ import annotations

import json
from pathlib import Path

from .cache import atomic_write_json, compute_cache_key, existing_cache_key
from .config import Settings
from .discovery import NoteFile
from . import entity_types

MANIFEST_NAME = "extraction_manifest.json"


def load_manifest(process_root: Path) -> dict | None:
    path = process_root / MANIFEST_NAME
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def update_manifest(settings: Settings, discovered: list[NoteFile], jobs: list[tuple],
                    schemas: list[str]) -> None:
    """Publish expected units before extraction, retaining valid unselected notes.

    Old chunks stay available for cache relocation, but do not enter builds.
    A legacy output directory is adopted only where its content hash matches a
    currently eligible note. Changed or deleted notes outside a scoped run are
    omitted until they are extracted again.
    """
    root = settings.output_path / "process"
    vault = str(settings.vault_path.resolve())
    notes = {note.note_path: note for note in discovered}
    manifest = load_manifest(root)
    if manifest is None:
        manifest = {"version": 1, "vault": vault, "schemas": {}}
        for schema in entity_types.for_output(settings.output_path).schemas:
            entries = manifest["schemas"].setdefault(schema, {})
            for path in (root / schema).rglob("*.chunk-*.json"):
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                if not isinstance(data, dict):
                    continue
                note = notes.get(data.get("note_path"))
                if note is None or data.get("note_sha256") != note.sha256:
                    continue
                index = data.get("chunk_index")
                total = data.get("chunk_total")
                if not isinstance(index, int) or not isinstance(total, int) or not 0 <= index < total:
                    continue
                key = existing_cache_key(path)
                if key is not None:
                    entry = entries.setdefault(note.note_path, {"sha256": note.sha256, "chunks": {}})
                    entry["chunks"][str(index)] = key
    elif Path(manifest["vault"]) != settings.vault_path.resolve():
        raise ValueError("This output folder belongs to another notes folder. Choose a new output folder.")

    for entries in manifest["schemas"].values():
        for name in list(entries):
            if name not in notes or entries[name]["sha256"] != notes[name].sha256:
                del entries[name]

    # Replace the selected notes' plans; other scopes and schemas are retained.
    selected = {note.note_path for note, *_ in jobs}
    for schema in schemas:
        entries = manifest["schemas"].setdefault(schema, {})
        for name in selected:
            entries[name] = {"sha256": notes[name].sha256, "chunks": {}}
    for note, schema, chunk, prompt_version, _ in jobs:
        manifest["schemas"][schema][note.note_path]["chunks"][str(chunk.chunk_index)] = compute_cache_key(
            note.sha256, schema, prompt_version, settings.model, chunk.chunk_index, settings.chunk_budget_chars,
            settings.layer,
        )
    atomic_write_json(root / MANIFEST_NAME, manifest)


def current_chunk_paths(process_root: Path, schema: str, manifest: dict) -> dict[str, list[Path]]:
    """Only files matching the current plan may contribute facts."""
    groups = {}
    for note, entry in manifest["schemas"].get(schema, {}).items():
        stem = note[:-3] if note.endswith(".md") else note
        paths = []
        for index, key in entry["chunks"].items():
            path = process_root / schema / f"{stem}.chunk-{index}.json"
            if existing_cache_key(path) == key:
                paths.append(path)
        if paths:
            groups[stem] = paths
    return groups


def retain_notes(process_root: Path, notes: set[str]) -> int:
    """Drop every other note from the plan, so it leaves the next build. Its
    cache files stay, so choosing it again costs nothing. Returns how many
    were dropped."""
    manifest = load_manifest(process_root)
    if manifest is None:
        return 0
    dropped = set()
    for entries in manifest["schemas"].values():
        for name in list(entries):
            if name not in notes:
                del entries[name]
                dropped.add(name)
    atomic_write_json(process_root / MANIFEST_NAME, manifest)
    return len(dropped)
