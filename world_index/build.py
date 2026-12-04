"""
D2 — loader. Reads the five result/*.json files for each journal plus
their own already-baked-in aliases (see CAMPAIGN_INDEX_SPEC.md's Open
Questions: no separate aliases.yaml — combine_entities.py already
resolved characters/locations aliases) and writes world.db from
scratch.

Takes any number of result/ folders. Every fact carries the layer of the
note it came from — "canon" (what's true, e.g. GM notes) or "account"
(what someone recorded or believes, e.g. a player journal) — which
extraction records per note and combine_entities.py passes on in
note_layers.json. A folder without that map falls back to the layer the
caller declares for it.

Names are shared across folders: one index per kind, so a character
described in both canon and account notes is a single entity holding both
layers' facts, and `--layer canon` is what narrows an answer to the truth.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from extraction_pipeline.layers import EXTRACTABLE_LAYERS
from extraction_pipeline.cache import _replace_with_retry

from .db import create_schema

SCHEMAS = ["characters", "locations", "items", "factions", "events", "threads", "relationships"]

# A rebuild always replaces world.db wholesale, and it's easy to aim at
# the wrong path or run it against a half-populated result/ — so the
# previous database is kept. Bounded: the file runs to tens of MB, so
# unbounded history would cost real disk.
BACKUP_KEEP = 3

# Matches a leading dotted-number prefix before ". " in a path segment,
# e.g. "01. Совет Глубоководья" -> "01", "8.2. Людоящеры" -> "8.2".
# A segment without one (a nested note that isn't itself numbered)
# contributes nothing and the note inherits its parent folder's key.
_ORDER_PREFIX_RE = re.compile(r"^(\d+(?:\.\d+)*)\.\s")


def episode_order_for(note_path: str) -> str | None:
    """Sortable "NN.NN..." key derived from chapters/ numbering, or None
    for anything outside chapters/ (no defined position in the story)."""
    parts = Path(note_path).parts
    if not parts or parts[0] != "chapters":
        return None
    segments = list(parts[1:-1]) + [Path(parts[-1]).stem]
    numbers: list[str] = []
    for segment in segments:
        m = _ORDER_PREFIX_RE.match(segment)
        if m:
            numbers.extend(part.zfill(2) for part in m.group(1).split("."))
    return ".".join(numbers) if numbers else None


def story_arc_for(note_path: str) -> str | None:
    """The chapters/ subtree a note belongs to — the book or side arc, when
    that's a folder rather than a numbered chapter. Not stored; used only to
    tell whether an episode_order is ambiguous."""
    parts = Path(note_path).parts
    if len(parts) < 3 or parts[0] != "chapters":
        return None
    return parts[1] if not _ORDER_PREFIX_RE.match(parts[1]) else None


def ambiguous_episode_order(conn: sqlite3.Connection) -> dict[str, list[str]]:
    """Order keys that more than one arc claims.

    Two books that both number their chapters from 1 collide on every key,
    because an unnumbered book folder contributes nothing to
    episode_order_for — so "chapter 9" means two different chapters and
    `timeline` interleaves them. Numbering the book folders fixes it; this
    is here so the ambiguity is reported instead of silently reordering the
    story."""
    arcs: dict[str, set[str]] = {}
    for note_path, order in conn.execute(
        "SELECT note_path, episode_order FROM notes WHERE episode_order IS NOT NULL"
    ):
        arcs.setdefault(order, set()).add(story_arc_for(note_path) or "(no arc folder)")
    return {order: sorted(names) for order, names in sorted(arcs.items()) if len(names) > 1}


def normalize_name(name: str) -> str:
    return name.strip().lower()


@dataclass
class AliasIndex:
    """Per-journal: normalized character name -> entity_id. Resolving a
    name never seen before creates a new singleton entity on the spot
    (mirroring group_names.py's own "recovered as singleton" rule) rather
    than dropping the relation/participant/raised_by reference — every
    such creation is tracked for the build report (D2.3)."""
    conn: sqlite3.Connection
    kind: str = "character"
    by_normalized: dict[str, int] = field(default_factory=dict)
    created_singletons: list[str] = field(default_factory=list)

    def register(self, name: str, entity_id: int) -> None:
        self.by_normalized.setdefault(normalize_name(name), entity_id)

    def find(self, names: set[str]) -> int | None:
        """The entity any of these names already belongs to, without
        creating one. This is what folds the same name from two different
        result folders into a single entity instead of two."""
        for name in names:
            found = self.by_normalized.get(normalize_name(name))
            if found is not None:
                return found
        return None

    def resolve_or_create(self, name: str) -> int:
        key = normalize_name(name)
        if key in self.by_normalized:
            return self.by_normalized[key]
        cur = self.conn.execute(
            "INSERT INTO entities (canonical_name, kind, inferred) VALUES (?, ?, 1)", (name, self.kind)
        )
        entity_id = cur.lastrowid
        self.conn.execute(
            "INSERT INTO aliases (entity_id, alias, normalized) VALUES (?, ?, ?)", (entity_id, name, key)
        )
        self.by_normalized[key] = entity_id
        self.created_singletons.append(name)
        return entity_id


@dataclass
class Layers:
    """Which layer each note in one result folder belongs to.

    The map is written by combine_entities.py (note_layers.json) from the
    layer each note was extracted under, so one folder can hold both canon
    and account notes. A folder produced before that existed has no map,
    and its declared layer covers everything in it."""

    declared: str
    by_note: dict[str, str] = field(default_factory=dict)

    def of(self, note_path: str | None) -> str:
        return self.by_note.get(note_path or "", self.declared)


def load_layers(result_dir: Path, declared: str) -> Layers:
    path = result_dir / "note_layers.json"
    by_note = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    return Layers(declared, by_note)


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load_schema_file(result_dir: Path, schema: str) -> list[dict]:
    path = result_dir / f"{schema}.json"
    if not path.is_file():
        return []
    return json.loads(path.read_text(encoding="utf-8")).get("entities", [])


def _note(conn: sqlite3.Connection, notes_seen: set[str], note_path: str, layer: str) -> None:
    if note_path in notes_seen:
        return
    notes_seen.add(note_path)
    conn.execute(
        "INSERT OR IGNORE INTO notes (note_path, layer, episode_order, title) VALUES (?, ?, ?, ?)",
        (note_path, layer, episode_order_for(note_path), Path(note_path).stem),
    )


def _verified(quote_obj: dict) -> int:
    """0 only when verification explicitly failed. A result folder written
    before the flag existed says nothing either way, and its quotes were
    all verified to be stored at all — so absent means verified."""
    return 0 if quote_obj.get("verified") is False else 1


def _insert_fact(conn: sqlite3.Connection, notes_seen: set[str], entity_id: int, quote_obj: dict, layers: Layers) -> None:
    note_path = quote_obj["note_path"]
    layer = layers.of(note_path)
    _note(conn, notes_seen, note_path, layer)
    conn.execute(
        "INSERT INTO facts (entity_id, quote, note_path, chunk_index, position, verified, layer, episode_order) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (entity_id, quote_obj["quote"], note_path, quote_obj.get("chunk_index"),
         quote_obj.get("position"), _verified(quote_obj), layer, episode_order_for(note_path)),
    )


def _insert_observation(
    conn: sqlite3.Connection, notes_seen: set[str], entity_id: int, field_name: str, value: str,
    note_path: str | None, layers: Layers, entity_layer: str | None = None,
) -> None:
    """`entity_layer` covers the observations with no note of their own (a
    combined entity's role/type): they belong to whichever layer that
    entity's own facts came from, not to the folder's declared layer."""
    if value is None:
        return
    layer = layers.of(note_path) if note_path else (entity_layer or layers.declared)
    if note_path:
        _note(conn, notes_seen, note_path, layer)
    conn.execute(
        "INSERT INTO observations (entity_id, field, value, note_path, layer) VALUES (?, ?, ?, ?, ?)",
        (entity_id, field_name, str(value), note_path, layer),
    )


def _insert_relation(
    conn: sqlite3.Connection, notes_seen: set[str], from_id: int, to_id: int, nature: str,
    quote: str | None, note_path: str, layers: Layers, verified: int = 1,
) -> None:
    layer = layers.of(note_path)
    _note(conn, notes_seen, note_path, layer)
    conn.execute(
        "INSERT INTO relations (from_entity_id, to_entity_id, nature, quote, note_path, verified, layer, episode_order) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (from_id, to_id, nature, quote, note_path, verified, layer, episode_order_for(note_path)),
    )


def _load_named_entities(
    conn: sqlite3.Connection, notes_seen: set[str], result_dir: Path, schema: str, kind: str,
    layers: Layers, alias_index: AliasIndex,
) -> int:
    """characters/locations: each dict is already a cross-note-combined
    entity (see combine_entities.py) — one entities row per dict, aliases
    from its own `aliases` + `source_names`, conflicting scalars (role,
    type, parent_location) as observations with no single note of origin
    (see db.py's comment on observations.note_path).

    A name already known to this kind's index (from an earlier result
    folder) attaches to that same entity instead of creating a second one:
    canon and account describe one character, and each fact still carries
    the layer it came from. The index is per kind, so a character and a
    location that share a name stay apart."""
    count = 0
    for entity in _load_schema_file(result_dir, schema):
        all_names = {entity["name"], *entity.get("aliases", []), *entity.get("source_names", [])}
        entity_id = alias_index.find(all_names)
        if entity_id is not None:
            # Named entities load before anything that resolves references, so
            # this normally can't be an inferred row — except across result
            # folders, where an earlier folder's relationship may have named
            # someone this folder actually describes. Extraction outranks a
            # bare reference.
            conn.execute("UPDATE entities SET inferred = 0 WHERE id = ?", (entity_id,))
        if entity_id is None:
            cur = conn.execute(
                "INSERT INTO entities (canonical_name, kind) VALUES (?, ?)", (entity["name"], kind)
            )
            entity_id = cur.lastrowid
            count += 1

        known = {
            row[0] for row in conn.execute(
                "SELECT normalized FROM aliases WHERE entity_id = ?", (entity_id,)
            )
        }
        for name in all_names:
            if normalize_name(name) not in known:
                conn.execute(
                    "INSERT INTO aliases (entity_id, alias, normalized) VALUES (?, ?, ?)",
                    (entity_id, name, normalize_name(name)),
                )
            alias_index.register(name, entity_id)

        for quote_obj in entity.get("facts", []):
            _insert_fact(conn, notes_seen, entity_id, quote_obj, layers)

        facts = entity.get("facts") or []
        entity_layer = layers.of(facts[0].get("note_path")) if facts else layers.declared
        scalar_fields = {
            "character": ["role"],
            "item": ["kind", "held_by", "located_at"],
            "faction": ["kind", "leader", "based_at"],
        }.get(kind, ["type", "parent_location"])
        for field_name in scalar_fields:
            raw = entity.get(field_name)
            values = raw if isinstance(raw, list) else [raw]
            for value in values:
                _insert_observation(conn, notes_seen, entity_id, field_name, value, None, layers, entity_layer)
    return count


# Which fields of a named entity point at another entity, and what the
# resulting edge is called: (field, index to resolve against, nature).
# A field holding a list produces one edge per name.
ENTITY_EDGES: dict[str, tuple[tuple[str, tuple[str, ...], str], ...]] = {
    "items": (
        ("held_by", ("characters", "factions"), "held_by"),
        ("located_at", ("locations",), "located_at"),
    ),
    "factions": (
        ("leader", ("characters", "factions"), "led_by"),
        ("members", ("characters", "factions"), "member_of"),
        ("based_at", ("locations",), "based_at"),
    ),
}


def _resolve_edge_target(target: str, index_names: tuple[str, ...], indexes: dict[str, AliasIndex]) -> int:
    """An edge target is whichever entity already carries that name.

    Order matters only as a tiebreak — a name is looked up in every
    listed index before anything is created, because "held_by: Дозорный
    орден" names a faction that the factions pass has already extracted,
    and creating a *character* by that name instead invents an entity
    that no note ever described."""
    for index_name in index_names:
        found = indexes[index_name].find({target})
        if found is not None:
            return found
    return indexes[index_names[0]].resolve_or_create(target)


def _load_entity_edges(
    conn: sqlite3.Connection, notes_seen: set[str], result_dir: Path, layers: Layers,
    indexes: dict[str, AliasIndex],
) -> int:
    """The `held_by` / `leader` / `based_at` style fields as relation
    edges, once every named entity exists — an item's holder is a
    character or a faction and a faction's seat is a location, so this
    can only run after those indexes are filled.

    Each edge is attributed to the entity's own first quoted note:
    relations need a note to belong to, and an entity's provenance is
    wherever it was written about."""
    count = 0
    for schema, specs in ENTITY_EDGES.items():
        for entity in _load_schema_file(result_dir, schema):
            entity_id = indexes[schema].find({entity["name"], *entity.get("aliases", [])})
            facts = entity.get("facts") or []
            note_path = facts[0].get("note_path") if facts else None
            if entity_id is None or not note_path:
                continue
            for field_name, index_names, nature in specs:
                value = entity.get(field_name)
                targets = value if isinstance(value, list) else [value]
                for target in targets:
                    if not target:
                        continue
                    to_id = _resolve_edge_target(target, index_names, indexes)
                    _insert_relation(conn, notes_seen, entity_id, to_id, nature, None, note_path, layers)
                    count += 1
    return count


def _load_events(conn: sqlite3.Connection, notes_seen: set[str], result_dir: Path, layers: Layers, characters: AliasIndex) -> int:
    count = 0
    for event in _load_schema_file(result_dir, "events"):
        cur = conn.execute(
            "INSERT INTO entities (canonical_name, kind) VALUES (?, 'event')", (event["summary"],)
        )
        entity_id = cur.lastrowid
        count += 1
        # Unlike characters/locations (_load_named_entities), an event has no
        # separate aliases/source_names — but it still needs its own name in
        # `aliases`, or resolve_name (who/facts/related/where/timeline's
        # entity= filter) can never find it by the exact name search itself
        # prints, even though it's a perfectly real entity `search` finds.
        conn.execute(
            "INSERT INTO aliases (entity_id, alias, normalized) VALUES (?, ?, ?)",
            (entity_id, event["summary"], normalize_name(event["summary"])),
        )

        quotes = list(event.get("facts", []))
        if event.get("quote"):
            quotes.append(event["quote"])
        for quote_obj in quotes:
            _insert_fact(conn, notes_seen, entity_id, quote_obj, layers)

        # provenance for this event instance's own scalars: its own quote's
        # note, falling back to its first fact's if it has no top-level quote
        origin_note = (event.get("quote") or (quotes[0] if quotes else {})).get("note_path")
        for field_name in ["time_marker", "anchor", "absolute_date", "location"]:
            _insert_observation(conn, notes_seen, entity_id, field_name, event.get(field_name), origin_note, layers)

        if origin_note:
            for name in event.get("participants") or []:
                to_id = characters.resolve_or_create(name)
                _insert_relation(conn, notes_seen, entity_id, to_id, "participant", None, origin_note, layers)
    return count


def _load_threads(conn: sqlite3.Connection, notes_seen: set[str], result_dir: Path, layers: Layers, characters: AliasIndex) -> int:
    count = 0
    for thread in _load_schema_file(result_dir, "threads"):
        cur = conn.execute(
            "INSERT INTO entities (canonical_name, kind) VALUES (?, 'thread')", (thread["description"],)
        )
        entity_id = cur.lastrowid
        count += 1
        # See _load_events' comment: without this, threads() (the list-all
        # command) still finds it, but who/facts/related/where by name never can.
        conn.execute(
            "INSERT INTO aliases (entity_id, alias, normalized) VALUES (?, ?, ?)",
            (entity_id, thread["description"], normalize_name(thread["description"])),
        )

        quote_obj = thread.get("quote")
        if quote_obj:
            _insert_fact(conn, notes_seen, entity_id, quote_obj, layers)
        origin_note = quote_obj.get("note_path") if quote_obj else None

        for field_name in ["status", "kind"]:
            _insert_observation(conn, notes_seen, entity_id, field_name, thread.get(field_name), origin_note, layers)

        if origin_note:
            raised_by = thread.get("raised_by")
            if raised_by:
                to_id = characters.resolve_or_create(raised_by)
                _insert_relation(conn, notes_seen, entity_id, to_id, "raised_by", None, origin_note, layers)
            for name in thread.get("involves") or []:
                to_id = characters.resolve_or_create(name)
                _insert_relation(conn, notes_seen, entity_id, to_id, "involves", None, origin_note, layers)
    return count


def _load_relationships(conn: sqlite3.Connection, notes_seen: set[str], result_dir: Path, layers: Layers, characters: AliasIndex) -> int:
    count = 0
    for rel in _load_schema_file(result_dir, "relationships"):
        quote_obj = rel.get("quote") or {}
        note_path = quote_obj.get("note_path")
        if not note_path:
            continue  # nothing to attribute this relation to — skip rather than guess
        from_id = characters.resolve_or_create(rel["from"])
        to_id = characters.resolve_or_create(rel["to"])
        _insert_relation(conn, notes_seen, from_id, to_id, rel["nature"], quote_obj.get("quote"), note_path,
                         layers, _verified(quote_obj))
        count += 1
    return count


def build(conn: sqlite3.Connection, sources: list[tuple[Path, str]]) -> dict:
    """Builds the whole database from any number of result/ folders, each
    declaring the layer its notes belong to (a folder whose own
    note_layers.json says otherwise wins, per note).

    Named entities from every folder go into ONE shared index per kind, so
    a character described in both a canon folder and an account folder is
    one entity carrying both layers' facts. That's also why this runs in
    two passes: every folder's characters/locations must exist before any
    folder's events/threads/relationships resolve names against them."""
    create_schema(conn)
    notes_seen: set[str] = set()
    report: dict = {"sources": []}
    source_files: dict[str, str] = {}
    indexes = {
        "characters": AliasIndex(conn),
        "locations": AliasIndex(conn, kind="location"),
        "items": AliasIndex(conn, kind="item"),
        "factions": AliasIndex(conn, kind="faction"),
    }

    loaded = [(result_dir, load_layers(result_dir, layer)) for result_dir, layer in sources]

    for result_dir, layers in loaded:
        counts = {
            "characters": _load_named_entities(
                conn, notes_seen, result_dir, "characters", "character", layers, indexes["characters"]),
            "locations": _load_named_entities(
                conn, notes_seen, result_dir, "locations", "location", layers, indexes["locations"]),
            "items": _load_named_entities(
                conn, notes_seen, result_dir, "items", "item", layers, indexes["items"]),
            "factions": _load_named_entities(
                conn, notes_seen, result_dir, "factions", "faction", layers, indexes["factions"]),
        }
        report["sources"].append({"path": str(result_dir), "layer": layers.declared, "counts": counts})
        for schema in SCHEMAS:
            path = result_dir / f"{schema}.json"
            if path.is_file():
                source_files[str(path)] = _sha256_file(path)

    characters = indexes["characters"]
    for entry, (result_dir, layers) in zip(report["sources"], loaded):
        _load_entity_edges(conn, notes_seen, result_dir, layers, indexes)
        entry["counts"]["events"] = _load_events(conn, notes_seen, result_dir, layers, characters)
        entry["counts"]["threads"] = _load_threads(conn, notes_seen, result_dir, layers, characters)
        entry["counts"]["relationships"] = _load_relationships(conn, notes_seen, result_dir, layers, characters)
    report["created_singletons"] = characters.created_singletons
    report["ambiguous_order"] = ambiguous_episode_order(conn)

    conn.execute(
        "INSERT INTO facts_fts (rowid, quote) SELECT id, quote FROM facts"
    )

    row_counts = {
        table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        for table in ["notes", "entities", "aliases", "facts", "relations", "observations"]
    }
    conn.execute(
        "INSERT INTO build_meta (built_at, source_files, row_counts) VALUES (?, ?, ?)",
        (datetime.now(timezone.utc).isoformat(), json.dumps(source_files), json.dumps(row_counts)),
    )
    conn.commit()
    report["row_counts"] = row_counts
    return report


def backup_existing(out_path: Path) -> Path | None:
    """Copies the database about to be replaced into a sibling `backup/`
    folder, timestamped, keeping the newest BACKUP_KEEP copies. Returns
    the backup's path, or None if there was nothing to back up (first
    build). Deliberately keeps several: a bad rebuild is usually noticed
    only after another rebuild has already run."""
    if not out_path.is_file():
        return None
    backup_dir = out_path.parent / "backup"
    backup_dir.mkdir(parents=True, exist_ok=True)
    dest = backup_dir / f"{out_path.name}.{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    shutil.copy2(out_path, dest)
    # timestamp format sorts chronologically as text
    for old in sorted(backup_dir.glob(f"{out_path.name}.*"))[:-BACKUP_KEEP]:
        old.unlink(missing_ok=True)
    return dest


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # names are often non-ASCII; Windows consoles default to a codepage that can't print them
    parser = argparse.ArgumentParser(description="Build world.db from one or more result/ folders.")
    parser.add_argument(
        "--result", action="append", default=[], metavar="DIR[=LAYER]",
        help="a result/ directory to load; repeat for several. LAYER is canon (default) or "
             "account, and covers the notes the folder doesn't name a layer for itself "
             r'(e.g. --result "D:\...\Player_Journal\result=account")',
    )
    parser.add_argument("--out", type=Path, required=True, help="path to write world.db to")
    args = parser.parse_args()

    if not args.result:
        parser.error("at least one --result DIR is required")
    sources = []
    for raw in args.result:
        path, _, layer = raw.rpartition("=")
        if not path:  # no "=" in the argument: the whole thing is a path
            path, layer = raw, "canon"
        if layer not in EXTRACTABLE_LAYERS:
            parser.error(f"unknown layer {layer!r} in --result {raw!r}; "
                         f"use one of {', '.join(EXTRACTABLE_LAYERS)}")
        sources.append((Path(path), layer))
    if args.out.is_dir():
        parser.error(
            f"--out {args.out} is a directory — pass a file path to write "
            f"world.db to, e.g. {args.out / 'world.db'}"
        )

    # Write to a temp file and rename on success (D2.2) — an interrupted
    # build must never leave a half-populated database at --out.
    fd, tmp_name = tempfile.mkstemp(dir=args.out.parent, prefix=".tmp-", suffix=".db")
    os.close(fd)
    try:
        conn = sqlite3.connect(tmp_name)
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            report = build(conn, sources)
        finally:
            conn.close()
        # only once the new database is known-good, so a failed build never
        # costs you the working one
        backup = backup_existing(args.out)
        _replace_with_retry(tmp_name, args.out)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise

    print(f"built {args.out}")
    if backup:
        print(f"previous database backed up to {backup}")
    print(f"row counts: {report['row_counts']}")
    for entry in report["sources"]:
        print(f"{entry['path']} [{entry['layer']}]: {entry['counts']}")
    singletons = report["created_singletons"]
    if singletons:
        print(f"{len(singletons)} name(s) referenced but never extracted as their own character "
              f"(auto-created as singleton entities): {singletons}")
    ambiguous = report["ambiguous_order"]
    if ambiguous:
        print(f"warning: {len(ambiguous)} chapter position(s) claimed by more than one arc — "
              f"timeline order across them is not meaningful. Number the arc folders "
              f"(e.g. '1. Сокровище королевы драконов') to separate them.", file=sys.stderr)
        for order, arcs in list(ambiguous.items())[:10]:
            print(f"  {order}: {', '.join(arcs)}", file=sys.stderr)
        if len(ambiguous) > 10:
            print(f"  ... and {len(ambiguous) - 10} more", file=sys.stderr)


if __name__ == "__main__":
    main()
