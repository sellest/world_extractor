"""
Chunk merge — combines the per-chunk output files for a note+schema into
one file. Pure post-processing: no model calls, no fuzzy matching, no
merging across different notes. Same chunk files in, same merged file out,
every time.

Merge rules:
- Entities are combined by EXACT `name` match, for schemas whose entities
  carry a `name` field (characters, locations). Schemas without one
  (events, threads, relationships) have no merge key, so their entities
  are just concatenated across chunks in chunk order.
- Within a merged entity, `facts` from every contributing chunk are
  concatenated and then deduplicated on an EXACT quote-string match (the
  first occurrence, in chunk order, wins); every surviving fact is tagged
  with the note and chunk it came from. The top-level `quote` field
  (events/threads/relationships) is tagged the same way.
- Every other field is combined the same way wherever it appears (entity
  level or envelope level): a list is unioned (deduplicated, order
  preserved); a scalar is kept as-is when every chunk agrees, or turned
  into a list of the distinct values seen when they don't — never guessed
  at, never silently picked.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Callable

from .cache import atomic_write_json, existing_cache_key
from .manifest import current_chunk_paths, load_manifest
from . import entity_types

CHUNK_FILE_RE = re.compile(r"^(?P<stem>.+)\.chunk-(?P<index>\d+)\.json$")

# Envelope fields handled separately (not by the generic scalar/list merge).
_ENVELOPE_SPECIAL_KEYS = ("entities", "rejected", "flags", "chunk_index", "chunk_total", "stats")


def _tag(item: dict, note_path: str, chunk_index: int) -> dict:
    return {**item, "note_path": note_path, "chunk_index": chunk_index}


def _dedupe_preserve_order(values: list) -> list:
    seen = []
    for v in values:
        if v not in seen:
            seen.append(v)
    return seen


def _merge_scalar_or_list(values: list):
    """Combine one field's value across chunks. A list occurrence
    contributes its items, not itself — this matters when a value that was
    already list-shaped from an earlier merge pass (e.g. combine_entities.py
    merging merge.py's own output) meets a plain scalar from elsewhere; the
    two would otherwise fail to compare equal and produce a nested
    [scalar, [list]] instead of a flat union.

    A field that is list-typed in EVERY occurrence (aliases, flags, ...)
    stays a list no matter how many distinct items survive — even one or
    zero — since collapsing it to a bare scalar would change its shape.
    A field that is a plain scalar in at least one occurrence (role, ...)
    collapses to that scalar when every occurrence agrees, or becomes a
    list of the distinct values when they don't — conflict made visible,
    never silently resolved."""
    all_lists = all(isinstance(v, list) for v in values)
    flattened = []
    for v in values:
        if isinstance(v, list):
            flattened.extend(v)
        else:
            flattened.append(v)
    distinct = _dedupe_preserve_order(flattened)
    if all_lists:
        return distinct
    return distinct[0] if len(distinct) == 1 else distinct


def _merge_facts(occurrences: list[tuple[dict, str, int]]) -> list[dict]:
    """occurrences: (fact_dict, note_path, chunk_index) in chunk order.
    Drops a fact whose `quote` exactly matches one already kept."""
    seen_quotes: set[str] = set()
    merged = []
    for fact, note_path, chunk_index in occurrences:
        if fact["quote"] in seen_quotes:
            continue
        seen_quotes.add(fact["quote"])
        merged.append(_tag(fact, note_path, chunk_index))
    return merged


def _merge_entities(entities_by_chunk: list[tuple[list[dict], str, int]]) -> list[dict]:
    """entities_by_chunk: (entities, note_path, chunk_index) per chunk, in
    chunk order."""
    has_name = any("name" in e for entities, _, _ in entities_by_chunk for e in entities)

    if not has_name:
        # No merge key on this schema's entities: concatenate as-is, just
        # tagging their quote-bearing fields with provenance.
        result = []
        for entities, note_path, chunk_index in entities_by_chunk:
            for entity in entities:
                entity = dict(entity)
                if isinstance(entity.get("quote"), dict):
                    entity["quote"] = _tag(entity["quote"], note_path, chunk_index)
                if isinstance(entity.get("facts"), list):
                    entity["facts"] = [_tag(f, note_path, chunk_index) for f in entity["facts"]]
                result.append(entity)
        return result

    groups: dict[str, list[tuple[dict, str, int]]] = {}
    order: list[str] = []
    for entities, note_path, chunk_index in entities_by_chunk:
        for entity in entities:
            name = entity["name"]
            if name not in groups:
                groups[name] = []
                order.append(name)
            groups[name].append((entity, note_path, chunk_index))

    merged = []
    for name in order:
        occurrences = groups[name]
        keys = []
        for entity, _, _ in occurrences:
            for key in entity:
                if key not in ("name", "facts") and key not in keys:
                    keys.append(key)

        result_entity = {"name": name}
        for key in keys:
            result_entity[key] = _merge_scalar_or_list([e.get(key) for e, _, _ in occurrences])

        if any("facts" in e for e, _, _ in occurrences):
            fact_occurrences = [
                (fact, note_path, chunk_index)
                for entity, note_path, chunk_index in occurrences
                for fact in entity.get("facts", [])
            ]
            result_entity["facts"] = _merge_facts(fact_occurrences)

        merged.append(result_entity)
    return merged


def merge_group(chunk_envelopes: list[dict]) -> dict:
    """Combine every chunk envelope for one (note, schema) into one dict."""
    chunk_envelopes = sorted(chunk_envelopes, key=lambda e: e["chunk_index"])

    entities_by_chunk = [(e["entities"], e["note_path"], e["chunk_index"]) for e in chunk_envelopes]
    merged_entities = _merge_entities(entities_by_chunk)

    rejected = _dedupe_preserve_order([r for e in chunk_envelopes for r in e.get("rejected", [])])
    flags = _merge_scalar_or_list([e.get("flags", []) for e in chunk_envelopes])

    envelope_keys = []
    for e in chunk_envelopes:
        for key in e:
            if key not in _ENVELOPE_SPECIAL_KEYS and key not in envelope_keys:
                envelope_keys.append(key)

    merged = {key: _merge_scalar_or_list([e.get(key) for e in chunk_envelopes]) for key in envelope_keys}

    checks = sum(e["stats"]["quote_checks"] for e in chunk_envelopes)
    matches = sum(e["stats"]["quote_matches"] for e in chunk_envelopes)
    merged["source_chunks"] = [e["chunk_index"] for e in chunk_envelopes]
    merged["entities"] = merged_entities
    merged["rejected"] = rejected
    merged["flags"] = flags
    merged["stats"] = {
        "entity_count": len(merged_entities),
        "quote_checks": checks,
        "quote_matches": matches,
        "quote_match_rate": (matches / checks) if checks else 1.0,
        "retries": sum(e["stats"]["retries"] for e in chunk_envelopes),
        "duration_ms": sum(e["stats"]["duration_ms"] for e in chunk_envelopes),
    }
    return merged


def _discover_chunk_groups(schema_dir: Path) -> dict[str, list[Path]]:
    groups: dict[str, list[Path]] = {}
    for path in sorted(schema_dir.rglob("*.json")):
        rel = path.relative_to(schema_dir).as_posix()
        m = CHUNK_FILE_RE.match(rel)
        if not m:
            continue
        groups.setdefault(m.group("stem"), []).append(path)
    return groups


def merge_all(
    output_root: Path, schemas: list[str] | None = None,
    on_progress: Callable[[int, int, str], None] | None = None,
) -> list[Path]:
    # output_root is the world's process/ folder; its entity types live
    # one level up, in the output folder.
    schemas = schemas or entity_types.for_output(output_root.parent).schemas
    written = []
    groups = []
    manifest = load_manifest(output_root)
    for schema_name in schemas:
        schema_dir = output_root / schema_name
        if not schema_dir.is_dir():
            continue
        current = (current_chunk_paths(output_root, schema_name, manifest) if manifest is not None
                   else _discover_chunk_groups(schema_dir))
        for stem, paths in sorted(current.items()):
            groups.append((schema_name, stem, paths))
    for index, (schema_name, stem, paths) in enumerate(groups):
        if on_progress:
            on_progress(index, len(groups), f"{schema_name}/{stem}")
        envelopes = [json.loads(p.read_text(encoding="utf-8")) for p in paths]
        merged = merge_group(envelopes)
        if manifest is not None:
            merged["source_cache_keys"] = {str(e["chunk_index"]): existing_cache_key(path)
                                           for e, path in zip(envelopes, paths)}
        out_path = output_root / "merged" / schema_name / f"{stem}.json"
        atomic_write_json(out_path, merged)
        written.append(out_path)
    # These are generated merge files, not source notes or reusable raw cache.
    # Retiring them prevents downstream name grouping and combining from seeing
    # notes that disappeared, moved, or no longer have valid extraction units.
    if manifest is not None:
        keep = set(written)
        merged_root = output_root / "merged"
        merged_dirs = sorted(p.name for p in merged_root.iterdir() if p.is_dir()) if merged_root.is_dir() else []
        for schema_name in merged_dirs:
            for path in (merged_root / schema_name).rglob("*.json"):
                if schema_name in schemas:
                    stale = path not in keep
                else:
                    data = json.loads(path.read_text(encoding="utf-8"))
                    entry = manifest["schemas"].get(schema_name, {}).get(data.get("note_path"))
                    stale = (entry is None or data.get("note_sha256") != entry["sha256"]
                             or any(entry["chunks"].get(index) != key
                                    for index, key in data.get("source_cache_keys", {}).items()))
                if stale:
                    path.unlink()
    if on_progress:
        on_progress(len(groups), len(groups), "complete")
    return written


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # note paths are often non-ASCII; Windows consoles default to a codepage that can't print them
    parser = argparse.ArgumentParser(description="Merge per-chunk extraction output into one file per note+schema.")
    parser.add_argument("--out", type=Path, required=True, help="same --out given to the extraction run (contains process/<schema>/ subfolders)")
    parser.add_argument("--schema", action="append",
                        help="repeatable; default: every type in the world's entity_types.yaml")
    args = parser.parse_args()

    written = merge_all(args.out / "process", args.schema)
    print(f"merged {len(written)} note/schema group(s) into {args.out / 'process' / 'merged'}")


if __name__ == "__main__":
    main()
