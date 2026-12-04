"""
Simple audit script: walks every JSON output file under a directory and
pulls out every entity `name` it finds (characters, locations — whichever
schemas happen to carry a `name` field; nothing schema-specific is
hardcoded). No model, no matching logic — just a flat report of every
name string actually in the data, with where it came from, so naming
inconsistencies (e.g. "Каладвен" vs "Каладвен д'Аранетт") are visible to
a human at a glance instead of hiding across dozens of files.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

from . import entity_types


def collect_names(root: Path, reference_fields: tuple[str, ...] | None = None) -> dict[str, list[str]]:
    """Returns {name: [relative file paths where it appears]}.

    `reference_fields` are the fields that name another entity rather than
    describing this one (the entity types' links, see
    Registry.reference_fields; default: those of the default types). They
    matter here because world_index.build resolves them against the alias
    index and INVENTS an entity for anything it can't match — so a name that
    only ever appears in one of these still needs grouping, or "Неронвейном"
    becomes a second Неронвейн. Not schema-specific: any of these keys on any
    entity is treated as a name."""
    reference_fields = reference_fields or entity_types.defaults().reference_fields()
    names: dict[str, list[str]] = defaultdict(list)
    for path in sorted(root.rglob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        entities = data.get("entities")
        if not isinstance(entities, list):
            continue
        rel = path.relative_to(root).as_posix()
        for entity in entities:
            if not isinstance(entity, dict):
                continue
            if isinstance(entity.get("name"), str):
                names[entity["name"]].append(rel)
            for field in reference_fields:
                value = entity.get(field)
                for name in (value if isinstance(value, list) else [value]):
                    if isinstance(name, str) and name.strip():
                        names[name].append(rel)
    return dict(names)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # names are often non-ASCII; Windows consoles default to a codepage that can't print them
    parser = argparse.ArgumentParser(description="List every entity name found in a directory of extraction output.")
    parser.add_argument("--root", type=Path, required=True, help="directory to scan recursively for *.json output files")
    parser.add_argument("--out", type=Path, help="optional path to write the report to (default: print to stdout)")
    args = parser.parse_args()

    names = collect_names(args.root)
    lines = [f"{name} ({len(files)})" for name, files in sorted(names.items())]
    report = "\n".join(lines)

    if args.out:
        args.out.write_text(report + "\n", encoding="utf-8")
        print(f"{len(names)} distinct names written to {args.out}")
    else:
        print(report)
        print(f"\n{len(names)} distinct names")


if __name__ == "__main__":
    main()
