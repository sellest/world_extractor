"""
Step 5 — produces result/: the final, flat, human-facing output. For
named entity types (characters, locations, ... — see entity_types.yaml), folds
every entity whose name is in the same name_groups.json group (see
group_names.py) into ONE combined entity, spanning notes if the group
does. This is the explicit, human-reviewable cross-note/cross-name-spelling
step that merge.py deliberately does NOT do on its own (merge.py only
combines exact-match names within a single note).

Occurrence types and relationships (events, threads, relationships) have no
cross-note identity to resolve, so they're just flattened: every note's
merged entities concatenated into one list, no grouping or deduplication
needed since each entity's own facts already carry the note/chunk they
came from.

Either way, output is one file per schema, not per note — plus the entity
types used, so the database build reads the same ones.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Callable

from .cache import atomic_write_json
from .merge import _dedupe_preserve_order, _merge_facts, _merge_scalar_or_list
from . import entity_types


def _load_groups(name_groups_path: Path) -> tuple[list[dict], dict[str, int]]:
    data = json.loads(name_groups_path.read_text(encoding="utf-8"))
    groups = data["groups"]
    name_to_group: dict[str, int] = {}
    for i, group in enumerate(groups):
        for name in group["names"]:
            name_to_group[name] = i  # a well-formed name_groups.json has each name in exactly one group
    return groups, name_to_group


def _collect_entities(schema_dir: Path, require_name: bool) -> list[dict]:
    entities = []
    for path in sorted(schema_dir.rglob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        for entity in data.get("entities", []):
            if not isinstance(entity, dict):
                continue
            if require_name and not isinstance(entity.get("name"), str):
                continue
            entities.append(entity)
    return entities


def combine_entities(entities: list[dict], groups: list[dict], name_to_group: dict[str, int]) -> list[dict]:
    buckets: dict[int, list[dict]] = {}
    next_singleton_id = len(groups)
    for entity in entities:
        group_id = name_to_group.get(entity["name"])
        if group_id is None:  # a name name_groups.json never saw — never drop it, just don't group it
            group_id = next_singleton_id
            next_singleton_id += 1
        buckets.setdefault(group_id, []).append(entity)

    combined = []
    for group_id, members in buckets.items():
        names = _dedupe_preserve_order([e["name"] for e in members])
        canonical = max(names, key=len)  # the fullest name variant becomes the record's name
        other_names = [n for n in names if n != canonical]

        keys = []
        for entity in members:
            for key in entity:
                if key not in ("name", "facts", "aliases") and key not in keys:
                    keys.append(key)

        result = {"name": canonical}
        for key in keys:
            result[key] = _merge_scalar_or_list([e.get(key) for e in members])

        # Other name variants become aliases too, alongside each entity's own —
        # and so does every name the GROUP claims, even one that never had an
        # entity of its own. Those are the names that only ever appeared as a
        # relationship's `from`/`to`; without them here, build.py can't resolve
        # such a reference and invents a duplicate entity for it.
        claimed = groups[group_id]["names"] if group_id < len(groups) else []
        result["aliases"] = _dedupe_preserve_order(
            other_names + [a for e in members for a in e.get("aliases", [])]
            + [n for n in claimed if n != canonical]
        )

        if any("facts" in e for e in members):
            fact_occurrences = [
                (fact, fact.get("note_path"), fact.get("chunk_index"))
                for e in members for fact in e.get("facts", [])
            ]
            result["facts"] = _merge_facts(fact_occurrences)

        result["source_names"] = names
        result["grouping_confidence"] = groups[group_id]["confidence"] if group_id < len(groups) else "single"
        combined.append(result)

    return combined


# Extraction files written before the layer was named per run say
# "master"/"player" — the same two things under their old names.
_LEGACY_LAYERS = {"master": "canon", "player": "account"}


def note_layers(merged_root: Path) -> dict[str, str]:
    """note_path -> layer, read back off the merged envelopes.

    Extraction stamps each note with the layer it was run as, and this is
    how that survives into result/: world_index.build reads the map so one
    result/ folder can hold both canon and account notes."""
    layers: dict[str, str] = {}
    for path in sorted(merged_root.rglob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        note_path, layer = data.get("note_path"), data.get("layer")
        if note_path and layer:
            layers[note_path] = _LEGACY_LAYERS.get(layer, layer)
    return layers


def combine_all(
    merged_root: Path, groups_path: Path, out_root: Path,
    on_progress: Callable[[int, int, str], None] | None = None,
    registry: entity_types.Registry | None = None,
) -> list[Path]:
    groups, name_to_group = _load_groups(groups_path)
    # out_root is the world's result/ folder; its entity types live one
    # level up, in the output folder.
    registry = registry or entity_types.for_output(out_root.parent)
    schemas = registry.schemas
    # Only named types have a cross-note identity for name_groups.json to
    # resolve; the rest are just flattened.
    named = {t.name for t in registry.named}

    written = []
    for index, schema_name in enumerate(schemas):
        if on_progress:
            on_progress(index, len(schemas) + 1, schema_name)
        schema_dir = merged_root / schema_name
        if schema_name in named:
            entities = _collect_entities(schema_dir, require_name=True)
            combined = combine_entities(entities, groups, name_to_group)
        else:
            combined = _collect_entities(schema_dir, require_name=False)

        out_path = out_root / f"{schema_name}.json"
        atomic_write_json(out_path, {"schema": schema_name, "entity_count": len(combined), "entities": combined})
        written.append(out_path)

    if on_progress:
        on_progress(len(schemas), len(schemas) + 1, "note layers")
    layers = note_layers(merged_root)
    layers_path = out_root / "note_layers.json"
    atomic_write_json(layers_path, layers)
    written.append(layers_path)

    types_path = out_root / entity_types.SNAPSHOT_NAME
    atomic_write_json(types_path, registry.snapshot())
    written.append(types_path)

    if on_progress:
        on_progress(len(schemas) + 1, len(schemas) + 1, "complete")
    return written


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # names are often non-ASCII; Windows consoles default to a codepage that can't print them
    parser = argparse.ArgumentParser(description="Produce result/: one flat, final file per schema.")
    parser.add_argument("--merged", type=Path, required=True, help="merge.py's output directory (contains <schema>/ subfolders)")
    parser.add_argument("--groups", type=Path, required=True, help="name_groups.json, from group_names.py")
    parser.add_argument("--out", type=Path, required=True, help="directory to write one file per schema into")
    args = parser.parse_args()

    written = combine_all(args.merged, args.groups, args.out)
    print(f"wrote {len(written)} file(s) under {args.out}")


if __name__ == "__main__":
    main()
