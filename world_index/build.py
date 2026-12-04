"""
D2 — loader. Reads the result/*.json files of each folder — one per entity
type in the folder's entity_types.json (see extraction_pipeline/
entity_types.py), plus relationships — with their already-baked-in aliases
(combine_entities.py already resolved the named types' aliases) and writes
world.db from scratch.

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

from extraction_pipeline import entity_types
from extraction_pipeline.entity_types import EntityType
from extraction_pipeline.layers import EXTRACTABLE_LAYERS
from extraction_pipeline.cache import _replace_with_retry

from . import corrections as corrections_file
from .db import create_schema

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

    def find(self, names: list[str]) -> int | None:
        """The entity any of these names already belongs to, without
        creating one. This is what folds the same name from two different
        result folders into a single entity instead of two.

        The first name that is known wins, so callers list the entity's own
        name first: when its names point at two different entities, it
        joins the one it is called by, the same one on every build."""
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


def _names(*names: str) -> list[str]:
    """Names in the order given, without repeats. Not a set: a set's order
    changes from run to run (string hashing is randomised per process), and
    the order decides which entity a name joins and which spelling of a
    repeated name is stored as its alias."""
    return list(dict.fromkeys(names))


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
    conn: sqlite3.Connection, notes_seen: set[str], result_dir: Path, entity_type: EntityType,
    layers: Layers, alias_index: AliasIndex,
) -> int:
    """Named types (characters, locations, ...): each dict is already a
    cross-note-combined entity (see combine_entities.py) — one entities row
    per dict, aliases from its own `aliases` + `source_names`, its
    single-valued fields (role, type, parent_location, ...) as observations
    with no single note of origin (see db.py's comment on
    observations.note_path).

    A name already known to this kind's index (from an earlier result
    folder) attaches to that same entity instead of creating a second one:
    canon and account describe one character, and each fact still carries
    the layer it came from. The index is per kind, so a character and a
    location that share a name stay apart."""
    count = 0
    for entity in _load_schema_file(result_dir, entity_type.name):
        all_names = _names(entity["name"], *entity.get("aliases", []), *entity.get("source_names", []))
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
                "INSERT INTO entities (canonical_name, kind) VALUES (?, ?)", (entity["name"], entity_type.kind)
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
        for spec in entity_type.fields:
            if not spec.stored_as_observation:
                continue
            raw = entity.get(spec.name)
            values = raw if isinstance(raw, list) else [raw]
            for value in values:
                _insert_observation(conn, notes_seen, entity_id, spec.name, value, None, layers, entity_layer)
    return count


def _resolve_edge_target(target: str, index_names: tuple[str, ...], indexes: dict[str, AliasIndex]) -> int:
    """An edge target is whichever entity already carries that name.

    Order matters only as a tiebreak — a name is looked up in every
    listed index before anything is created, because "held_by: Дозорный
    орден" names a faction that the factions pass has already extracted,
    and creating a *character* by that name instead invents an entity
    that no note ever described."""
    for index_name in index_names:
        found = indexes[index_name].find([target])
        if found is not None:
            return found
    return indexes[index_names[0]].resolve_or_create(target)


def _insert_links(
    conn: sqlite3.Connection, notes_seen: set[str], from_id: int, record: dict, entity_type: EntityType,
    note_path: str, layers: Layers, indexes: dict[str, AliasIndex],
) -> int:
    """One relation per name in each of the type's `link` fields (a list
    field holds several), called by the field's `edge`."""
    count = 0
    for spec in entity_type.links:
        value = record.get(spec.name)
        for target in value if isinstance(value, list) else [value]:
            if not target:
                continue
            to_id = _resolve_edge_target(target, spec.link, indexes)
            _insert_relation(conn, notes_seen, from_id, to_id, spec.edge, None, note_path, layers)
            count += 1
    return count


def _load_entity_edges(
    conn: sqlite3.Connection, notes_seen: set[str], result_dir: Path, layers: Layers,
    indexes: dict[str, AliasIndex], registry: entity_types.Registry,
) -> int:
    """A named entity's link fields (`held_by`, `leader`, `based_at`, ...)
    as relation edges, once every named entity exists — an item's holder is
    a character or a faction and a faction's seat is a location, so this
    can only run after those indexes are filled.

    Each edge is attributed to the entity's own first quoted note:
    relations need a note to belong to, and an entity's provenance is
    wherever it was written about."""
    count = 0
    for entity_type in registry.named:
        if not entity_type.links:
            continue
        for entity in _load_schema_file(result_dir, entity_type.name):
            entity_id = indexes[entity_type.name].find(_names(entity["name"], *entity.get("aliases", [])))
            facts = entity.get("facts") or []
            note_path = facts[0].get("note_path") if facts else None
            if entity_id is None or not note_path:
                continue
            count += _insert_links(conn, notes_seen, entity_id, entity, entity_type, note_path, layers, indexes)
    return count


def _load_occurrences(
    conn: sqlite3.Connection, notes_seen: set[str], result_dir: Path, layers: Layers,
    entity_type: EntityType, indexes: dict[str, AliasIndex],
) -> int:
    """events/threads and any other `named: false` type: every record is its
    own entity, never merged across notes, called by its one-line title."""
    count = 0
    for record in _load_schema_file(result_dir, entity_type.name):
        title = record[entity_type.title]
        cur = conn.execute(
            "INSERT INTO entities (canonical_name, kind) VALUES (?, ?)", (title, entity_type.kind)
        )
        entity_id = cur.lastrowid
        count += 1
        # Unlike a named entity, an occurrence has no separate aliases — but it
        # still needs its own title in `aliases`, or resolve_name
        # (who/facts/related/where/timeline's entity= filter) can never find
        # it by the exact name search itself prints, even though it's a
        # perfectly real entity `search` finds.
        conn.execute(
            "INSERT INTO aliases (entity_id, alias, normalized) VALUES (?, ?, ?)",
            (entity_id, title, normalize_name(title)),
        )

        quotes = list(record.get("facts", []))
        if record.get("quote"):
            quotes.append(record["quote"])
        for quote_obj in quotes:
            _insert_fact(conn, notes_seen, entity_id, quote_obj, layers)

        # provenance for this instance's own scalars: its own quote's note,
        # falling back to its first fact's if it has no top-level quote
        origin_note = (record.get("quote") or (quotes[0] if quotes else {})).get("note_path")
        for spec in entity_type.fields:
            if spec.stored_as_observation:
                _insert_observation(conn, notes_seen, entity_id, spec.name, record.get(spec.name),
                                    origin_note, layers)

        if origin_note:
            _insert_links(conn, notes_seen, entity_id, record, entity_type, origin_note, layers, indexes)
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


def build(conn: sqlite3.Connection, sources: list[tuple[Path, str]], corrections: list[dict] | None = None) -> dict:
    """Builds the whole database from any number of result/ folders, each
    declaring the layer its notes belong to (a folder whose own
    note_layers.json says otherwise wins, per note).

    Named entities from every folder go into ONE shared index per type, so
    a character described in both a canon folder and an account folder is
    one entity carrying both layers' facts. That's also why this runs in
    two passes: every folder's named entities must exist before any
    folder's links, occurrences and relationships resolve names against
    them.

    Each folder brings the entity types it was combined with
    (entity_types.json); a folder from before those existed used the
    defaults."""
    create_schema(conn)
    notes_seen: set[str] = set()
    report: dict = {"sources": []}
    source_files: dict[str, str] = {}

    loaded = [(result_dir, load_layers(result_dir, layer), entity_types.for_result(result_dir))
              for result_dir, layer in sources]
    indexes: dict[str, AliasIndex] = {}
    for _, _, registry in loaded:
        for entity_type in registry.named:
            indexes.setdefault(entity_type.name, AliasIndex(conn, kind=entity_type.kind))

    for result_dir, layers, registry in loaded:
        counts = {
            entity_type.name: _load_named_entities(
                conn, notes_seen, result_dir, entity_type, layers, indexes[entity_type.name])
            for entity_type in registry.named
        }
        report["sources"].append({"path": str(result_dir), "layer": layers.declared, "counts": counts})
        for schema in registry.schemas:
            path = result_dir / f"{schema}.json"
            if path.is_file():
                source_files[str(path)] = _sha256_file(path)

    for entry, (result_dir, layers, registry) in zip(report["sources"], loaded):
        _load_entity_edges(conn, notes_seen, result_dir, layers, indexes, registry)
        for entity_type in registry.occurrences:
            entry["counts"][entity_type.name] = _load_occurrences(
                conn, notes_seen, result_dir, layers, entity_type, indexes)
        if "characters" in indexes:
            entry["counts"]["relationships"] = _load_relationships(
                conn, notes_seen, result_dir, layers, indexes["characters"])
    report["created_singletons"] = indexes["characters"].created_singletons if "characters" in indexes else []
    report["ambiguous_order"] = ambiguous_episode_order(conn)

    conn.execute(
        "INSERT INTO facts_fts (rowid, quote) SELECT id, quote FROM facts"
    )
    # Last, so a correction sees every source folder's entities and facts.
    report["corrections"] = corrections_file.apply_all(conn, corrections or [])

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


def build_to(sources: list[tuple[Path, str]], out: Path) -> dict:
    """Builds the database at `out` from these result/ folders and the
    world's corrections.json, keeping the database it replaces in backup/.
    The report's "backup" is that copy's path, or None on a first build."""
    out.parent.mkdir(parents=True, exist_ok=True)
    # Write to a temp file and rename on success (D2.2) — an interrupted
    # build must never leave a half-populated database at `out`.
    fd, tmp_name = tempfile.mkstemp(dir=out.parent, prefix=".tmp-", suffix=".db")
    os.close(fd)
    try:
        conn = sqlite3.connect(tmp_name)
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            report = build(conn, sources, corrections_file.load(corrections_file.path_for(out)))
        finally:
            conn.close()
        # only once the new database is known-good, so a failed build never
        # costs you the working one
        report["backup"] = backup_existing(out)
        _replace_with_retry(tmp_name, out)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise
    return report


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

    report = build_to(sources, args.out)
    backup = report["backup"]
    print(f"built {args.out}")
    if backup:
        print(f"previous database backed up to {backup}")
    print(f"row counts: {report['row_counts']}")
    for entry in report["sources"]:
        print(f"{entry['path']} [{entry['layer']}]: {entry['counts']}")
    applied = [c for c in report["corrections"] if c["status"] == "applied"]
    orphaned = [c for c in report["corrections"] if c["status"] == "orphaned"]
    if report["corrections"]:
        print(f"corrections: {len(applied)} applied, {len(orphaned)} no longer match anything")
    for c in orphaned:
        print(f"  #{c['id']} {c['summary']} — {c['problem']}")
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
