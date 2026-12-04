"""
D1 — schema for the world index. Always built from scratch by build.py
(CAMPAIGN_INDEX_SPEC.md: "Always a full rebuild; never an in-place
update"), so there is no migration story here — just the current shape.
"""
from __future__ import annotations

import sqlite3

SCHEMA_SQL = """
CREATE TABLE notes (
    note_path TEXT PRIMARY KEY,
    layer TEXT NOT NULL CHECK (layer IN ('plan', 'canon', 'account', 'reference')),
    episode_order TEXT,  -- sortable "NN.NN..." key from chapters/ numbering; NULL outside chapters/
    title TEXT NOT NULL
);

CREATE TABLE entities (
    id INTEGER PRIMARY KEY,
    canonical_name TEXT NOT NULL,
    -- the entity type's `kind` (extraction_pipeline/entity_types.yaml, or the
    -- world's own entity_types.yaml): not a fixed list, so no CHECK here
    kind TEXT NOT NULL,
    -- 1 when nothing was ever extracted ABOUT this entity: it exists only
    -- because a relationship, event participant or held_by field named it.
    -- Such a row carries real edges but no facts, and there are thousands
    -- of them (inflected forms, and people the characters pass never
    -- covered), so `list` and `search` leave them out unless asked.
    inferred INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX idx_entities_canonical_name ON entities(canonical_name);

CREATE TABLE aliases (
    entity_id INTEGER NOT NULL REFERENCES entities(id),
    alias TEXT NOT NULL,
    normalized TEXT NOT NULL
);
CREATE INDEX idx_aliases_normalized ON aliases(normalized);

CREATE TABLE facts (
    id INTEGER PRIMARY KEY,
    entity_id INTEGER NOT NULL REFERENCES entities(id),
    quote TEXT NOT NULL,
    note_path TEXT NOT NULL REFERENCES notes(note_path),
    chunk_index INTEGER,
    -- Where the quote sits inside its chunk. Every fact from one note
    -- shares an episode_order, so (chunk_index, position) is the only
    -- thing that orders facts written in the same document.
    position INTEGER,
    -- Whether the quote was found verbatim in the note it cites. A 0 is
    -- the model's own wording for something it read, not a citation: the
    -- extraction keeps it (it is usually true and often the only record
    -- of it) but nothing may present it as a quote from the notes.
    verified INTEGER NOT NULL DEFAULT 1,
    layer TEXT NOT NULL,
    episode_order TEXT
);
CREATE INDEX idx_facts_entity_id ON facts(entity_id);
CREATE INDEX idx_facts_note_path ON facts(note_path);

CREATE TABLE relations (
    id INTEGER PRIMARY KEY,
    from_entity_id INTEGER NOT NULL REFERENCES entities(id),
    to_entity_id INTEGER NOT NULL REFERENCES entities(id),
    nature TEXT NOT NULL,
    quote TEXT,
    note_path TEXT NOT NULL REFERENCES notes(note_path),
    verified INTEGER NOT NULL DEFAULT 1,
    layer TEXT NOT NULL,
    episode_order TEXT
);
CREATE INDEX idx_relations_from ON relations(from_entity_id);
CREATE INDEX idx_relations_to ON relations(to_entity_id);

-- note_path nullable: a character/location's conflicting scalar (role,
-- type, ...) is a merge-time value spanning multiple notes with no single
-- note of origin left to attribute it to. An event/thread instance (never
-- merged across notes — see merge.py) DOES have one, and gets it here.
CREATE TABLE observations (
    entity_id INTEGER NOT NULL REFERENCES entities(id),
    field TEXT NOT NULL,
    value TEXT NOT NULL,
    note_path TEXT REFERENCES notes(note_path),
    layer TEXT NOT NULL
);
CREATE INDEX idx_observations_entity_id ON observations(entity_id);

CREATE TABLE build_meta (
    built_at TEXT NOT NULL,
    source_files TEXT NOT NULL,  -- JSON: {relative_path: sha256}
    row_counts TEXT NOT NULL     -- JSON: {table: count}
);

-- Standalone (not content-linked) FTS5 table: this is a from-scratch
-- build every time, not an incrementally-updated index, so the
-- external-content trigger machinery buys nothing here. rowid is set
-- explicitly to match facts.id on insert so a match can join straight
-- back to its fact.
CREATE VIRTUAL TABLE facts_fts USING fts5(
    quote,
    tokenize = 'unicode61 remove_diacritics 0'
);
"""


def create_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA_SQL)
