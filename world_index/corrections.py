"""
Manual corrections that survive a rebuild.

world.db is rebuilt from scratch, so an edit made to it directly would be
gone after the next extraction. Edits live instead in `corrections.json`
next to world.db, and every build applies them, in order, after loading all
sources (whatever their layer).

A correction never stores a database id — ids change on every build. It
names its target the way the next build can find it again: an entity by kind
and name (any of its aliases), a fact by its note and quote. A correction
whose target is gone after re-extraction is not dropped: the build records
it as orphaned in the `corrections` table, where list_corrections shows it.
"""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from extraction_pipeline.cache import atomic_write_json
from extraction_pipeline.layers import EXTRACTABLE_LAYERS

FILE_NAME = "corrections.json"
# Facts added by hand belong to no note; they hang off this pseudo-note.
MANUAL_NOTE = FILE_NAME
OPS = ("delete_fact", "add_fact", "set_field", "rename", "set_kind", "delete_entity")

TABLE_SQL = """
CREATE TABLE IF NOT EXISTS corrections (
    id INTEGER NOT NULL,
    op TEXT NOT NULL,
    summary TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('applied', 'orphaned')),
    problem TEXT
);
"""


def path_for(db_path: Path) -> Path:
    return Path(db_path).parent / FILE_NAME


def load(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    return json.loads(path.read_text(encoding="utf-8")).get("corrections", [])


def _save(path: Path, entries: list[dict]) -> None:
    atomic_write_json(path, {"corrections": entries})


def _normalize_name(name: str) -> str:
    # The same rule as build.normalize_name, which fills aliases.normalized.
    # Not imported: build imports this module.
    return name.strip().lower()


def _normalize_quote(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


# ---------------- targets ----------------

def entity_target(conn: sqlite3.Connection, entity_id: int) -> dict:
    row = conn.execute("SELECT canonical_name, kind FROM entities WHERE id = ?", (entity_id,)).fetchone()
    if row is None:
        raise ValueError(f"no entity with id {entity_id}")
    return {"kind": row[1], "name": row[0]}


class AmbiguousEntity(ValueError):
    """More than one entity answers to the name; `candidates` are their rows."""

    def __init__(self, name: str, candidates: list):
        super().__init__(f"{name!r} names {len(candidates)} entities; pass an id or a kind")
        self.candidates = candidates


def resolve_entity(conn: sqlite3.Connection, name: str | None, id: int | None, kind: str | None) -> dict:
    """The target for an entity given as a user names it — by name (any
    alias) or by id, optionally narrowed by kind."""
    from . import query  # query imports build, which imports this module

    candidates = query._resolve(conn, name, id, kind, None)
    if not candidates:
        raise ValueError(f"no entity {name if id is None else id!r}" + (f" of kind {kind!r}" if kind else ""))
    if len(candidates) > 1:
        raise AmbiguousEntity(name or "", candidates)
    return entity_target(conn, candidates[0]["id"])


def fact_target(conn: sqlite3.Connection, fact_id: int) -> dict:
    row = conn.execute(
        "SELECT e.canonical_name, e.kind, f.note_path, f.quote FROM facts f "
        "JOIN entities e ON e.id = f.entity_id WHERE f.id = ?", (fact_id,)).fetchone()
    if row is None:
        raise ValueError(f"no fact with id {fact_id}")
    return {"entity": {"kind": row[1], "name": row[0]}, "note_path": row[2], "quote": row[3]}


def _find_entity(conn: sqlite3.Connection, target: dict) -> int | None:
    """The entity of this kind carrying this name: its canonical name first,
    then any alias; the lowest id breaks a tie, so it is the same one every
    build."""
    key = _normalize_name(target["name"])
    rows = conn.execute(
        "SELECT DISTINCT e.id, e.canonical_name FROM entities e JOIN aliases a ON a.entity_id = e.id "
        "WHERE e.kind = ? AND a.normalized = ?", (target["kind"], key),
    ).fetchall()
    # sorted here, not in SQL: SQLite's lower() only folds ASCII
    rows.sort(key=lambda r: (_normalize_name(r[1]) != key, r[0]))
    return rows[0][0] if rows else None


def _find_facts(conn: sqlite3.Connection, target: dict) -> list[int]:
    """Facts with this note and quote on an entity of this kind. If one of
    them sits on the named entity, only those: the same quote is often a
    fact about two characters, and the correction was about one."""
    rows = conn.execute(
        "SELECT f.id, f.quote, e.id FROM facts f JOIN entities e ON e.id = f.entity_id "
        "WHERE f.note_path = ? AND e.kind = ?", (target["note_path"], target["entity"]["kind"]),
    ).fetchall()
    quote = _normalize_quote(target["quote"])
    matches = [(fact_id, entity_id) for fact_id, text, entity_id in rows if _normalize_quote(text) == quote]
    owner = _find_entity(conn, target["entity"])
    own = [fact_id for fact_id, entity_id in matches if entity_id == owner]
    return own or [fact_id for fact_id, _ in matches]


# ---------------- applying ----------------

def _delete_facts(conn: sqlite3.Connection, fact_ids: list[int]) -> None:
    for fact_id in fact_ids:
        conn.execute("DELETE FROM facts_fts WHERE rowid = ?", (fact_id,))
        conn.execute("DELETE FROM facts WHERE id = ?", (fact_id,))


def _add_alias(conn: sqlite3.Connection, entity_id: int, name: str) -> None:
    key = _normalize_name(name)
    if not conn.execute("SELECT 1 FROM aliases WHERE entity_id = ? AND normalized = ?",
                        (entity_id, key)).fetchone():
        conn.execute("INSERT INTO aliases (entity_id, alias, normalized) VALUES (?, ?, ?)", (entity_id, name, key))


def _merge_into_namesake(conn: sqlite3.Connection, entity_id: int) -> None:
    """After a rename or a change of kind, an entity may now share its kind
    and name with another one — "Дозорные" made a faction when the faction
    "Дозорные" already exists. Two entities called the same would split the
    facts between them, so this one folds into the other."""
    name, kind = conn.execute("SELECT canonical_name, kind FROM entities WHERE id = ?", (entity_id,)).fetchone()
    other = conn.execute(
        "SELECT DISTINCT e.id FROM entities e JOIN aliases a ON a.entity_id = e.id "
        "WHERE e.kind = ? AND a.normalized = ? AND e.id != ? ORDER BY e.id LIMIT 1",
        (kind, _normalize_name(name), entity_id)).fetchone()
    if other is None:
        return
    target = other[0]
    conn.execute("UPDATE facts SET entity_id = ? WHERE entity_id = ?", (target, entity_id))
    conn.execute("UPDATE observations SET entity_id = ? WHERE entity_id = ?", (target, entity_id))
    conn.execute("UPDATE relations SET from_entity_id = ? WHERE from_entity_id = ?", (target, entity_id))
    conn.execute("UPDATE relations SET to_entity_id = ? WHERE to_entity_id = ?", (target, entity_id))
    # an edge between the two is now an edge from the entity to itself
    conn.execute("DELETE FROM relations WHERE from_entity_id = ? AND to_entity_id = ?", (target, target))
    for (alias,) in conn.execute("SELECT alias FROM aliases WHERE entity_id = ?", (entity_id,)).fetchall():
        _add_alias(conn, target, alias)
    # extracted beats inferred: the merged entity was written about if either was
    conn.execute("UPDATE entities SET inferred = MIN(inferred, (SELECT inferred FROM entities WHERE id = ?)) "
                 "WHERE id = ?", (entity_id, target))
    conn.execute("DELETE FROM aliases WHERE entity_id = ?", (entity_id,))
    conn.execute("DELETE FROM entities WHERE id = ?", (entity_id,))


def _apply(conn: sqlite3.Connection, c: dict) -> str | None:
    """Applies one correction; returns why it couldn't, or None."""
    op = c["op"]
    if op == "delete_fact":
        fact_ids = _find_facts(conn, c["fact"])
        if not fact_ids:
            return "the quote is no longer a fact of this kind in that note"
        _delete_facts(conn, fact_ids)
        return None

    entity_id = _find_entity(conn, c["entity"])
    if entity_id is None:
        return f"no {c['entity']['kind']} called {c['entity']['name']!r} any more"

    if op == "add_fact":
        conn.execute("INSERT OR IGNORE INTO notes (note_path, layer, episode_order, title) VALUES (?, ?, NULL, ?)",
                     (MANUAL_NOTE, "canon", "Manual corrections"))
        cur = conn.execute(
            "INSERT INTO facts (entity_id, quote, note_path, verified, layer) VALUES (?, ?, ?, 0, ?)",
            (entity_id, c["text"], MANUAL_NOTE, c.get("layer", "canon")))
        conn.execute("INSERT INTO facts_fts (rowid, quote) VALUES (?, ?)", (cur.lastrowid, c["text"]))
    elif op == "set_field":
        conn.execute("DELETE FROM observations WHERE entity_id = ? AND field = ?", (entity_id, c["field"]))
        if c.get("value") not in (None, ""):
            conn.execute("INSERT INTO observations (entity_id, field, value, note_path, layer) "
                         "VALUES (?, ?, ?, NULL, ?)", (entity_id, c["field"], c["value"], c.get("layer", "canon")))
    elif op == "rename":
        conn.execute("UPDATE entities SET canonical_name = ? WHERE id = ?", (c["name"], entity_id))
        _add_alias(conn, entity_id, c["name"])
        _merge_into_namesake(conn, entity_id)
    elif op == "set_kind":
        conn.execute("UPDATE entities SET kind = ? WHERE id = ?", (c["kind"], entity_id))
        _merge_into_namesake(conn, entity_id)
    elif op == "delete_entity":
        _delete_facts(conn, [r[0] for r in conn.execute("SELECT id FROM facts WHERE entity_id = ?", (entity_id,))])
        conn.execute("DELETE FROM relations WHERE from_entity_id = ? OR to_entity_id = ?", (entity_id, entity_id))
        conn.execute("DELETE FROM observations WHERE entity_id = ?", (entity_id,))
        conn.execute("DELETE FROM aliases WHERE entity_id = ?", (entity_id,))
        conn.execute("DELETE FROM entities WHERE id = ?", (entity_id,))
    else:
        return f"unknown correction {op!r}"
    return None


def summary(c: dict) -> str:
    """One line a person can read: what the correction does and to what."""
    op = c["op"]
    if op == "delete_fact":
        f = c["fact"]
        return f"delete fact of {f['entity']['name']} ({f['entity']['kind']}) in [[{f['note_path']}]]: \"{f['quote']}\""
    who = f"{c['entity']['name']} ({c['entity']['kind']})"
    return {
        "add_fact": lambda: f"add fact to {who}: \"{c['text']}\"",
        "set_field": lambda: f"set {c['field']} of {who} to {c.get('value')!r}",
        "rename": lambda: f"rename {who} to {c['name']!r}",
        "set_kind": lambda: f"make {who} a {c['kind']}",
        "delete_entity": lambda: f"delete {who}",
    }.get(op, lambda: f"{op} {who}")()


def _record_status(conn: sqlite3.Connection, c: dict, problem: str | None) -> dict:
    status = "orphaned" if problem else "applied"
    conn.execute("INSERT INTO corrections (id, op, summary, status, problem) VALUES (?, ?, ?, ?, ?)",
                 (c["id"], c["op"], summary(c), status, problem))
    return {"id": c["id"], "summary": summary(c), "status": status, "problem": problem}


def apply_all(conn: sqlite3.Connection, entries: list[dict]) -> list[dict]:
    """Every correction in file order — a later one may name an entity by
    the name an earlier one gave it."""
    conn.executescript(TABLE_SQL)
    return [_record_status(conn, c, _apply(conn, c)) for c in entries]


# ---------------- recording a new one ----------------

def _validate(c: dict) -> None:
    if c.get("op") not in OPS:
        raise ValueError(f"unknown correction {c.get('op')!r}; use one of {', '.join(OPS)}")
    if c.get("layer", "canon") not in EXTRACTABLE_LAYERS:
        raise ValueError(f"invalid layer {c['layer']!r}; use one of {', '.join(EXTRACTABLE_LAYERS)}")
    for key in {"add_fact": ("text",), "set_field": ("field",), "rename": ("name",), "set_kind": ("kind",)}.get(
            c["op"], ()):
        if not str(c.get(key) or "").strip():
            raise ValueError(f"{c['op']} needs a non-empty {key}")


def record(db_path: Path, correction: dict) -> dict:
    """Saves a correction to the world's corrections.json and applies it to
    its world.db at once, so it shows without a rebuild. Returns its status."""
    _validate(correction)
    path = path_for(db_path)
    entries = load(path)
    c = {"id": max((e["id"] for e in entries), default=0) + 1,
         "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), **correction}
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(TABLE_SQL)
        problem = _apply(conn, c)
        if problem:
            raise ValueError(problem)
        status = _record_status(conn, c, None)
        _save(path, entries + [c])
        conn.commit()
    finally:
        conn.close()
    return status


def remove(db_path: Path, correction_id: int) -> dict:
    """Takes a correction out of corrections.json. What it already changed
    in world.db stays until the next rebuild — a deleted fact can't be put
    back without re-reading the result files."""
    path = path_for(db_path)
    entries = load(path)
    kept = [e for e in entries if e["id"] != correction_id]
    if len(kept) == len(entries):
        raise ValueError(f"no correction with id {correction_id}")
    _save(path, kept)
    removed = next(e for e in entries if e["id"] == correction_id)
    return {"id": correction_id, "summary": summary(removed)}


def statuses(conn: sqlite3.Connection, db_path: Path) -> list[dict]:
    """Every correction in the file, with what the last build (or live edit)
    made of it; one added since then shows as pending."""
    known = {}
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'corrections'").fetchone():
        known = {r[0]: (r[1], r[2]) for r in conn.execute("SELECT id, status, problem FROM corrections")}
    return [{"id": c["id"], "summary": summary(c), "status": known.get(c["id"], ("pending", None))[0],
             "problem": known.get(c["id"], (None, None))[1]} for c in load(path_for(db_path))]
