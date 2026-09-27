# Assignment: Campaign Index and Lookup CLI

> **How to use this file.** Paste it into Claude Code, or save it beside the
> other specs and say: *"Implement `CAMPAIGN_INDEX_SPEC.md`. Answer the Open
> Questions with me before writing code."*
>
> Fill in the `<<< >>>` placeholders first.

---

## Context

Extraction, merging, and alias resolution are complete. The result is roughly
7MB of JSON across five files: `characters`, `locations`, `events`, `threads`,
`relations`. That is far too large to load into any model's context, and too
awkward to read by hand.

This assignment builds two things:

1. A SQLite database that indexes all of it.
2. A small CLI that answers questions against that database in Markdown.

The CLI is the **only** interface anything uses afterward. I will call it from
the terminal during prep. Claude Code will call it instead of reading the JSON.
The JSON files remain on disk as the rebuildable source; nothing queries them
directly again.

**Configuration:**

- JSON input path: `<<< /path/to/final >>>`
- Alias map: `<<< /path/to/aliases.yaml >>>`
- Database output: `<<< /path/to/campaign.db >>>`
- Vault path (for link generation): `<<< /path/to/vault >>>`
- Tooling: `<<< Python 3.11+, stdlib sqlite3, no ORM >>>`

## Non-goals

- No vector store, no embeddings, no semantic search. Names and full-text are
  what I actually search by.
- No web UI, no server, no API. A CLI is the whole interface.
- No writes back into the vault. Note generation is a separate script.
- No hand-editing of the database. It is a derived index, always rebuildable.

---

## Requirements

### D1 — Schema

Design tables along these lines; adjust field names to match the actual JSON.

- `entities` — `id`, `canonical_name`, `kind` (`character` | `location` |
  `event` | `thread`), `mention_count`, `first_seen_note`, `last_seen_note`
- `aliases` — `entity_id`, `alias`, `normalized`
- `facts` — `id`, `entity_id`, `claim`, `quote`, `note_path`, `chunk_index`,
  `layer`, `session_date`
- `relations` — `id`, `from_entity_id`, `to_entity_id`, `nature`, `quote`,
  `note_path`, `layer`
- `observations` — `entity_id`, `field`, `value`, `note_path`, `layer` (this is
  where the conflicting scalars from the merge step land: status, role, type)
- `notes` — `note_path`, `layer`, `session_date`, `title`, `sha256`

Requirements:

1. `layer` (`plan` | `record` | `player_record` | `reference`) is present on
   every fact, relation, and observation, and is never dropped. Every query
   result must be able to say which layer a claim came from.
2. `session_date` on facts, denormalised from note frontmatter, so chronological
   ordering needs no join.
3. FTS5 virtual table over `facts.claim` and `facts.quote`, with the
   `unicode61` tokenizer and `remove_diacritics 0`. Verify Cyrillic tokenises
   correctly — write a test for it.
4. Indexes on `aliases.normalized`, `facts.entity_id`, `relations.from_entity_id`
   and `relations.to_entity_id`, `facts.note_path`.
5. Foreign keys declared and enforced.

### D2 — Loader

1. `build.py` reads the five JSON files plus the alias map and writes
   `campaign.db` from scratch. Always a full rebuild; never an in-place update.
2. Write to a temp file and rename on success, so an interrupted build cannot
   leave a half-populated database in place.
3. Apply the alias map: every name variant resolves to one `entity_id`. Names
   absent from the map become their own entity and are **listed in the build
   report** so I can add them to the map later.
4. Store a `build_meta` table: build timestamp, source file hashes, alias map
   hash, row counts.
5. Print a summary: entities per kind, facts per layer, relations, unmapped
   names, entities with zero facts.

### D3 — Query CLI

A single entry point, `campaign`, with these subcommands. **All output is
Markdown**, because both readers are Markdown readers.

- `who <name>` — resolve through aliases; print identity, status observations
  with their layers, fact count, and last appearance. Ambiguous input prints
  the candidates rather than guessing.
- `facts <name> [--layer L] [--limit N] [--since DATE]` — facts about an
  entity, chronological, each with quote, `[[note]]` link, and layer tag.
- `search <text> [--kind K] [--layer L]` — FTS across claims and quotes.
- `related <name> [--depth 1]` — relations one hop out; depth 2 permitted but
  capped, with a hard result limit.
- `threads [--status open] [--stale-since DATE]` — open threads, oldest first,
  with where each was last touched.
- `timeline [--from DATE] [--to DATE] [--entity NAME]` — events ordered by
  session date.
- `where <name>` — every note a given entity appears in, with mention counts.
- `unexecuted [--entity NAME]` — `plan` facts with no corresponding `record` or
  `player_record` fact for the same entity. Prep material I wrote and never
  spent.

Global flags: `--json` (machine output), `--limit N` (default 20),
`--quiet` (drop quotes, keep claims and links).

### D4 — Output contract

This is the part that determines whether the tool is usable by an agent.

1. Default output for any single command stays **under ~1500 tokens**. Truncate
   with an explicit `… N more results, use --limit` line rather than dumping
   everything.
2. Every fact line carries its `[[note path]]` and a layer tag, so a citation
   is always available to whatever is reading.
3. Never merge or paraphrase across layers in output. A `plan` fact and a
   `player_record` fact that disagree are printed as two lines, both labelled.
4. Empty results print a plain "no matches" line, never an empty section or an
   error.
5. Exit codes: 0 on success including no matches, 1 on bad input, 2 on a
   missing or stale database.

### D5 — Staleness check

1. On every command, compare stored source hashes against the files on disk.
2. If they differ, print a one-line warning to stderr and continue. Do not
   block. A stale answer with a warning beats no answer mid-session.

### D6 — Agent integration

1. Write a `campaign` skill for Claude Code that documents each subcommand with
   one example invocation and one example of its output.
2. Include in it the standing rule: **query the CLI for campaign facts; never
   read the JSON or the database directly.**

---

## Testing

1. Cyrillic FTS: searching `Каладвен` finds facts containing it. Non-negotiable,
   test it first.
2. Alias resolution: every variant in the map resolves to the same entity.
3. Ambiguous name input lists candidates instead of picking one.
4. Layer filters return only the requested layer.
5. `unexecuted` correctly excludes plans that have a matching record fact.
6. Truncation triggers at the limit and prints the more-results line.
7. Build is idempotent: two builds from identical input produce identical row
   counts and hashes.
8. A missing database exits 2 with a useful message.

## Acceptance criteria

- `build.py` completes in under a minute on the full 7MB.
- `campaign who Каладвен` returns a cited answer in well under a second.
- No command's default output exceeds ~1500 tokens.
- Every factual line in every output carries a note link and a layer tag.
- Deleting `campaign.db` and rebuilding loses nothing.

## Working agreement

- Propose the schema first and wait for sign-off before implementing queries.
- Stdlib only unless you ask.
- Keep it one file per concern: `build.py`, `query.py`, `cli.py`.

## Open Questions

1. Confirm the exact field names in the five final JSON files before writing the
   loader.
2. Do `events` and `threads` have stable IDs after merging, or do they need
   synthetic ones generated at build time?
3. Is `session_date` present in frontmatter for the DM notes, or only for the
   player journal? This determines whether `timeline` can order the full corpus
   or only part of it.
