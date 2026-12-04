"""
One-off migration: reorganizes an existing pipeline output folder (built
before the process/result split existed) into the current layout —
system/intermediate files under process/, final flat files under result/.

Purely a filesystem move plus a re-run of combine_entities.combine_all()
against the moved files (so result/ picks up the flattened
events/threads/relationships files that didn't exist under the old
layout). No extraction, no model calls.

Safe to run twice: anything already in place (or missing) is skipped.
"""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

from . import entity_types
from .combine_entities import combine_all


def _merge_move_dir(src: Path, dst: Path, collisions: list[str]) -> None:
    """Moves every file under src into the matching path under dst,
    merging into dst if it already exists (e.g. a newer run already wrote
    there under the current layout) rather than nesting src inside it —
    shutil.move(src, dst) would do the latter when dst is an existing
    directory. A file that already exists at the destination is left in
    place on both sides and reported, never silently overwritten."""
    for path in src.rglob("*"):
        if path.is_dir():
            continue
        rel = path.relative_to(src)
        target = dst / rel
        if target.exists():
            collisions.append(str(target))
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(path), str(target))
    # remove whatever's left of src — collisions (if any) were skipped above
    # and are still sitting in their original spot under src, untouched
    for path in sorted(src.rglob("*"), key=lambda p: len(p.parts), reverse=True):
        if path.is_dir() and not any(path.iterdir()):
            path.rmdir()
    if src.is_dir() and not any(src.iterdir()):
        src.rmdir()


def reorganize(out_dir: Path) -> None:
    process_dir = out_dir / "process"
    result_dir = out_dir / "result"
    process_dir.mkdir(parents=True, exist_ok=True)
    result_dir.mkdir(parents=True, exist_ok=True)

    moved = []
    collisions: list[str] = []

    for schema_name in entity_types.for_output(out_dir).schemas:
        src = out_dir / schema_name
        if src.is_dir():
            dst = process_dir / schema_name
            if dst.exists():
                _merge_move_dir(src, dst, collisions)
                moved.append(f"{schema_name}/ -> merged into existing process/{schema_name}/")
            else:
                shutil.move(str(src), str(dst))
                moved.append(f"{schema_name}/ -> process/{schema_name}/")

    for name in ("merged", "_quarantine"):
        src = out_dir / name
        if src.is_dir():
            dst = process_dir / name
            if dst.exists():
                _merge_move_dir(src, dst, collisions)
                moved.append(f"{name}/ -> merged into existing process/{name}/")
            else:
                shutil.move(str(src), str(dst))
                moved.append(f"{name}/ -> process/{name}/")

    for name in ("entity_names.txt", "name_groups.json"):
        src = out_dir / name
        dst = process_dir / name
        if src.is_file():
            if dst.exists():
                collisions.append(str(dst))
                continue
            shutil.move(str(src), str(dst))
            moved.append(f"{name} -> process/{name}")

    summary_src = out_dir / "RUN_SUMMARY.md"
    summary_dst = result_dir / "RUN_SUMMARY.md"
    if summary_src.is_file():
        if summary_dst.exists():
            # never let an older run's leftover summary clobber a newer
            # one that's already in result/ — RUN_SUMMARY.md only ever
            # reflects its own run's stats, so the newer file wins and the
            # older one is left where it was rather than guessed at.
            print(f"skipped: {summary_src} left in place — result/RUN_SUMMARY.md already exists "
                  "(from a more recent run into this same output folder)")
        else:
            shutil.move(str(summary_src), str(summary_dst))
            moved.append("RUN_SUMMARY.md -> result/RUN_SUMMARY.md")

    for line in moved:
        print(f"moved: {line}")
    if not moved:
        print("nothing to move — already in the current layout")
    for collision in collisions:
        print(f"collision, left both sides in place: {collision}")

    # Regenerate result/*.json from the now-relocated merged/ + name_groups.json
    # (the old layout's combined/, if any, only ever had characters/locations —
    # superseded by this, since combine_all now also flattens the other schemas)
    merged_dir = process_dir / "merged"
    groups_path = process_dir / "name_groups.json"
    if merged_dir.is_dir() and groups_path.is_file():
        written = combine_all(merged_dir, groups_path, result_dir)
        print(f"regenerated {len(written)} result file(s): {[p.name for p in written]}")
    else:
        print("skipped regenerating result/*.json — process/merged/ and/or process/name_groups.json not found "
              "(run merge.py and group_names.py first, then re-run this script)")

    old_combined = out_dir / "combined"
    if old_combined.is_dir():
        shutil.rmtree(old_combined)
        print("removed old combined/ (superseded by result/)")


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # paths are often non-ASCII; Windows consoles default to a codepage that can't print them
    parser = argparse.ArgumentParser(description="Reorganize an old-layout pipeline output folder into process/ + result/.")
    parser.add_argument("--out", type=Path, required=True, help="pipeline output directory to reorganize in place")
    args = parser.parse_args()

    reorganize(args.out)


if __name__ == "__main__":
    main()
