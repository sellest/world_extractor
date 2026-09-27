# Assignment: Campaign Vault Extraction Pipeline (Phase 1)

## Context

I am a tabletop RPG game master resuming a two-year campaign after a break. My
notes are ~510 Markdown files in an Obsidian vault. I want to mine them into
structured, per-note JSON records describing characters, locations, events, and
unresolved plot threads. Later phases will merge and synthesise these records;
this phase only extracts.

Extraction runs against a local model served by Ollama on a single RTX 5090.
The model is cheap to call but unreliable, so the pipeline's job is to make its
failures **visible and cheap**, not to trust it.

**Configuration:**

- Vault path: `D:\DnD\Campaigns\Tyranny of Dragons\Knowledge Base`
- Output path: `D:\DnD\Campaigns\Tyranny of Dragons\Knowledge Base\Context`
- Ollama model: `qwen3:32b`
- Language/tooling: `Python`

## Non-goals

Do not implement these. They are separate scripts in later phases.

- Deduplication or alias resolution across notes
- Synthesis, dossier writing, or timeline reconstruction
- Contradiction detection
- Any write, move, or rename inside the vault

---

## Requirements

### R1 — Scope and safety

1. The vault is **read-only**. Never write, move, rename, or delete anything
   inside it. All output goes to the separate output directory.
2. Determinism: temperature 0 and a fixed seed. Rerunning on unchanged input
   with an unchanged prompt must produce identical output.
3. No network calls other than to the local Ollama host.

### R2 — Input discovery

1. Walk the vault recursively for `.md` files.
2. Exclude `.obsidian/`, `.claude/`, `.git/`, `Attachments/`, `Templates/`, and
   the output directory. The exclusion list must live in a config file, not in
   the source.
3. Parse YAML frontmatter separately from the body. Pass both to the model;
   store the frontmatter verbatim in the output record.
4. Assign each file a `layer` of either `master` or `player`, resolved
   from path-prefix rules in config. This distinction is load-bearing for later
   phases: the journal records what a player *believed*, not what is true.
   Default to `canon` and log any file that matched no rule.
5. Use the vault-relative path as the note ID. Also compute and store a
   SHA-256 of the file contents.
6. Skip files under 200 characters, but log every skip so they can be reviewed.

### R3 — Chunking

1. Chunk a note only when it exceeds the configured context budget. Most notes
   will not need it.
2. Split on top-level Markdown headings. Never split mid-paragraph.
3. Prepend the note title and frontmatter to every chunk so the model always
   knows which document it is reading.
4. Record `chunk_index` and `chunk_total` on every output record.

### R4 — Ollama invocation

1. Set `num_ctx` **explicitly** from config. The Ollama default is small and
   truncates input silently rather than erroring. Assert that prompt plus chunk
   fits the budget; chunk further if not.
2. Use Ollama's `format` parameter with a JSON schema for structured output
   rather than relying on the model to emit clean JSON unprompted.
3. Set `keep_alive` long enough that the model is not unloaded and reloaded
   between calls.
4. Cap `num_predict` so a runaway generation cannot hang the run.
5. Default concurrency is 1. Provide a flag to raise it, but do not default
   above 1 without a benchmark.

### R5 — Caching and resumability

This is the most important requirement. 510 notes across 4 schemas is 2,000+
calls, and the run **will** be interrupted.

1. Cache key: `sha256(file_contents) + schema_name + prompt_version +
   model_name + chunk_index`.
2. On startup, skip any unit whose cache key already has a valid stored result.
   This is default behaviour, not opt-in.
3. `--force` recomputes everything; `--force --only <glob>` recomputes a subset.
4. Write every result atomically (temp file, then rename) so an interrupt
   mid-write cannot leave truncated or corrupt JSON on disk.

### R6 — Validation

Apply three gates in order to every response.

1. **Structure.** Response parses as JSON and validates against the schema.
   Use Pydantic models as the single source of truth for the schema, and derive
   the Ollama `format` payload from them.
2. **Quote verification.** Every extracted fact carries a `quote` field. That
   quote must appear verbatim in the source chunk after whitespace
   normalisation. Facts failing this check move into a `rejected` array on the
   record. They are neither kept as valid nor silently dropped.
3. **Sanity bounds.** Flag (do not fail) records with zero entities from a
   substantial note, or an implausible count such as 50+ characters in one note.

The aggregate quote-match rate is the primary signal of whether the model and
prompt are working. Print it live during the run.

### R7 — Retry and quarantine

1. On structure failure, retry up to 3 times. On retries 2 and 3, append the
   validation error to the prompt.
2. After exhausting retries, write the raw response plus its input to
   `_quarantine/` and continue. A single bad file must never abort the run.
3. **Never** retry on quote-verification failure. That is a signal about the
   model, not a transient error.

### R8 — Prompts

1. Prompts live in `prompts/{schema}.md`, one file per entity type:
   `characters`, `locations`, `events`, `threads`.
2. Each prompt file has YAML frontmatter containing a `version` string.
3. That version is part of the cache key, so editing one prompt invalidates
   only that schema's cached results.
4. Prompts are never inlined in Python source.

### R9 — Output layout

One JSON file per note per schema. The model returns **only** the `entities`
array; the script assembles everything else. Keeping the model's output surface
this small is deliberate.

**Envelope** (identical across all four schemas):

```json
{
  "note_path": "Sessions/S042 - The Grey Baron.md",
  "note_sha256": "3f9a…",
  "layer": "canon",
  "frontmatter": { "date": "2025-04-11", "tags": ["session"] },
  "schema": "characters",
  "prompt_version": "1.0.0",
  "model": "qwen3:30b-instruct-q4_K_M",
  "extracted_at": "2026-08-30T14:22:10Z",
  "chunk_index": 0,
  "chunk_total": 1,
  "entities": [],
  "rejected": [],
  "flags": [],
  "stats": {
    "entity_count": 7,
    "quote_checks": 23,
    "quote_matches": 21,
    "quote_match_rate": 0.913,
    "retries": 0,
    "duration_ms": 4120
  }
}
```

`rejected` holds items that failed quote verification, each as
`{ "entity_name": "…", "field": "facts[2].quote", "reason":
"quote_not_found", "value": { … } }`. `flags` holds sanity-bound strings such
as `zero_entities` or `implausible_count`.

Where a note produced multiple chunks, each chunk gets its own file suffixed
`.chunk-0.json`. **Do not merge chunks.** Merging is Phase 2.

**Entity shapes.** Every `fact` and every relationship carries a `quote`: a
verbatim span of at most 20 words from the source chunk. Anything the model
cannot quote must be omitted rather than guessed. Any field not literally
stated in the text is `null`, never inferred.

`characters`:

```json
{
  "name": "as written in this note",
  "aliases": ["other names used in THIS note only"],
  "role": "short phrase or null",
  "facts": [{ "fact": "one atomic claim", "quote": "…" }],
  "relationships": [{ "to": "name", "nature": "short phrase", "quote": "…" }]
}
```

`locations`:

```json
{
  "name": "as written",
  "aliases": [],
  "type": "settlement | building | region | plane | other | null",
  "parent_location": "name or null",
  "facts": [{ "fact": "…", "quote": "…" }]
}
```

`events`:

```json
{
  "summary": "one sentence",
  "participants": ["character names as written"],
  "location": "name or null",
  "time_marker": "raw phrase as written, e.g. 'three days after the festival'",
  "anchor": "what the marker is relative to, or null",
  "absolute_date": "null unless a literal date appears in the text",
  "facts": [{ "fact": "…", "quote": "…" }],
  "quote": "…"
}
```

Time handling matters here: capture markers as raw strings with their anchors
and leave `absolute_date` null. Resolving relative time into a chronology is a
later phase and must not be attempted by the local model.

`threads` (unresolved hooks, promises, prophecies, debts, mysteries):

```json
{
  "description": "one sentence",
  "kind": "hook | promise | prophecy | debt | mystery | other",
  "raised_by": "character name or null",
  "involves": ["names"],
  "status": "open | resolved | unknown, as stated in THIS note only",
  "quote": "…"
}
```

Note that `status` and `aliases` are scoped to the single note. A character
alive in note 40 and dead in note 60 is correct output at this phase, not a
contradiction to resolve.

### R10 — CLI

Flags: `--vault`, `--out`, `--schema` (repeatable, defaults to all), `--only
<glob>`, `--sample N`, `--limit N`, `--model`, `--concurrency`, `--force`,
`--dry-run`.

`--dry-run` performs no extraction. It reports file count, chunk count,
projected call count, and an estimated total runtime derived from timing three
real sample calls.

### R11 — Run summary

At the end of every run, write a Markdown summary containing: files processed,
skipped, and quarantined; entity counts per type; overall and per-schema
quote-match rate; the ten files with the worst failure rates; and total wall
time. This is the artifact I actually read to decide whether to trust a run.

---

## Testing

1. Write real unit tests. Cover the **chunker** and the **quote verifier**
   specifically, with fixtures for smart quotes, em dashes, non-breaking
   spaces, and quoted text spanning a line break. These are where verbatim
   matching quietly breaks.
2. Build against a fake Ollama client injected via an interface, so the test
   suite runs without a GPU.
3. Include an end-to-end test over a small fixture vault covering: a normal
   note, an oversized note requiring chunking, an empty note, a note with
   malformed frontmatter, and a note in the `player_journal` layer.

## Acceptance criteria

- `--dry-run` on the real vault reports plausible counts and finishes in
  seconds.
- `--sample 10 --schema characters` produces readable JSON with source quotes
  that I can verify by hand against the original notes.
- Interrupting a full run with Ctrl-C and restarting resumes without redoing
  completed work and without corrupt files on disk.
- Editing one prompt's `version` invalidates only that schema on the next run.
- The test suite passes with no Ollama server running.

---

## Working agreement

- Ask about anything under **Open Questions** before writing code.
- Propose the module layout and the Pydantic schemas first, and wait for my
  sign-off before implementing the runner.
- Keep the first version small. No web UI, no database, no plugin system.

## Open Questions

1. Confirm the path-prefix rules that map folders to `canon` vs
   `player_journal`.
2. Confirm the four entity schemas' exact fields before implementation.
3. Confirm whether any vault folders beyond the defaults should be excluded.
