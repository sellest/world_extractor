# Extraction Pipeline — Operating Guide

How to turn an Obsidian vault of worldbuilding notes into structured JSON
(characters, locations, events, threads, relationships). Covers what to
run, in what order, what each step needs before it can run, and what it
produces. See [assignments/EXTRACTION_PIPELINE_SPEC.md](assignments/EXTRACTION_PIPELINE_SPEC.md)
for the underlying requirements (R1–R10) this implements.

## Output layout

Everything under `--out` splits into two folders:

- **`process/`** — system/intermediate files: raw per-chunk output (this
  doubles as the resumability cache, R5), merge working files, the name
  audit, `name_groups.json`, quarantined units. Not meant to be read by
  hand.
- **`result/`** — the final, flat, human-facing output: one JSON file per
  schema (`characters.json`, `locations.json`, `events.json`,
  `threads.json`, `relationships.json`) plus `RUN_SUMMARY.md`. Nothing
  else lives here.

## Prerequisites (once, before any run)

- **Ollama running locally** with the model pulled:
  ```powershell
  ollama pull qwen3:32b
  curl http://localhost:11434/api/version   # confirms it's up
  ```
  On Windows, prefer the Ollama desktop app (auto-starts its server) over
  manually running `ollama.exe serve` — running both fights over the port
  and can crash a job mid-run.
- **Python environment**:
  ```powershell
  cd d:\Python\Projects\qwen
  .venv\Scripts\activate
  pip install -r requirements.txt
  ```
- **`extraction_pipeline/config.yaml`** points at the right vault and
  output folder (`vault_path`, `output_path`), and lists any folders that
  should never be scanned (`exclude_dirs` — already excludes the
  pipeline's own output folder and the player-journal folder).
- The vault is only ever **read** — nothing in this pipeline writes back
  into it (R1.1). All output goes under `output_path`.

## Step 1 — Extraction (required, run first)

```powershell
python -m extraction_pipeline.cli --out "<output dir>" [--only "<glob>"] [--schema NAME ...] [--dry-run]
```

**Prerequisites:** Ollama up, vault readable, `--out` writable.

**Key flags:**
- `--only "chapters/*"` — repeatable, OR'd together; scope the run to
  vault-relative path globs instead of the whole vault.
- `--schema characters` — repeatable; default is all five
  (characters, locations, events, threads, relationships).
- `--dry-run` — times a few real sample calls and prints a projected
  total runtime, without writing any output. Always worth running before
  committing to a multi-hour job — but treat the estimate as a rough
  order of magnitude, not a promise: it samples a small, fixed set of
  calls, so a scope dominated by unusually dense notes can under- or
  overshoot noticeably.
- `--sample N` / `--limit N` — process only N notes (useful for a quick
  smoke test).
- `--force` — ignore the cache and reprocess everything.

**Expected result:** for every (note, schema, chunk) unit, one JSON file
under `<out>/process/<schema>/<note relative path, minus .md>.chunk-<N>.json`,
plus `<out>/result/RUN_SUMMARY.md` (files touched, units cached/quarantined,
per-schema entity counts, quote-match rate, worst-mismatch files).

**Notes on running it:**
- Safe to kill at any time (Ctrl+C, closing the terminal, a crash) — every
  output file is written atomically, so there is never a partial/corrupt
  file. Re-running the exact same command afterwards resumes: already-done
  units are skipped via their cache key (note content hash + schema +
  prompt version + model + chunk index), only the interrupted unit and
  whatever's left actually re-run.
- A note that fails structural validation is retried up to 3 times with
  the error fed back to the model; if it still fails, that unit is
  quarantined (logged, skipped, run continues) rather than blocking the
  rest of the job.
- A fact/quote that can't be found verbatim in the source note is **not**
  discarded — it's kept in the output tagged `verified: false`, so no data
  is silently lost. The quote-match rate in `RUN_SUMMARY.md` is a quality
  signal to spot-check, not a pass/fail gate.
- `relationships` always runs after `characters` for the same note/chunk
  (it depends on the characters that were extracted), regardless of the
  order given in `config.yaml` or `--schema`.
- Determinism is *not* fully guaranteed in practice: `temperature=0` and a
  fixed seed are set, but identical input can still produce a somewhat
  different quote-match rate between runs on this GPU/Ollama setup — a
  known, accepted limitation, not something a re-run will "fix" reliably.

## Step 2 — Merge chunks (required before Steps 3–5)

```powershell
python -m extraction_pipeline.merge --out "<same output dir as Step 1>" [--schema NAME ...]
```

**Prerequisites:** Step 1 has produced at least one
`process/<schema>/*.chunk-N.json` file. `--out` is the same top-level
folder given to Step 1 (not `process/` itself — it's added automatically).

**What it does:** groups a note's chunk files by schema, combines each
group into one file. Entities are merged only on an *exact* name match;
facts with an identical quote are deduped; conflicting scalar values
become a list instead of one being silently chosen; every fact is tagged
with the note and chunk it came from. Deliberately **no model calls, no
fuzzy matching, no cross-note logic** — same input always gives the same
output.

**Expected result:** `<out>/process/merged/<schema>/<note relative path,
minus .md>.json` — one file per note per schema.

## Step 3 — List entity names (required before Step 4)

```powershell
python -m extraction_pipeline.list_names --root "<out>/process/merged" [--out "<file>"]
```

**Prerequisites:** Step 2's `process/merged/` folder exists.

**What it does:** recursively scans the merged JSON for every entity with
a `name` field (characters, locations) and flattens them into one list —
a plain audit, no model call, no deduplication.

**Expected result:** a text report of every entity name found (printed to
stdout, or written to `--out` if given — put it under `process/` too,
it's diagnostic, not a final deliverable). This exists to see the
cross-note name-variant problem (e.g. "Каладвен" vs "Каладвен д'Аранетт")
before asking the model to solve it in Step 4.

## Step 4 — Group name variants (required before Step 5)

In the dashboard, **Run all steps** includes this automatically when a
Claude or OpenAI API key is available. Grouping uses Opus (`claude-opus-5`)
or Sol (`gpt-6-sol`) independently of the extraction model. With local
extraction, a saved Claude key is preferred, then an OpenAI key. Calls are
billed to that key. Complete existing groups are reused until new names
appear or the prompt version changes; regeneration keeps the previous
report in `name_groups.previous.json`. Without an API key, use the manual
hand-off in the dashboard. The CLI command below uses the configured
provider and model unless `--model` overrides the model.

```powershell
python -m extraction_pipeline.group_names --root "<out>/process/merged" --out "<out>/process/name_groups.json" [--model NAME]
```

**Prerequisites:** Step 2's `process/merged/` folder exists; Ollama up.
**This is the only post-processing step that calls the model** — every
other step in this pipeline (merge, list_names, combine_entities) is
deterministic and model-free by design.

**What it does:** sends the flat name list to qwen3 once, asking it to
cluster names that refer to the same character/location and rate its
confidence (`high` / `medium` / `low`) per group. Every input name is
guaranteed to end up in exactly one output group — any name the model
omits is recovered as its own singleton group (flagged
`ungrouped: model omitted this name`); any name claimed by more than one
group keeps only its first claim (flagged as `duplicated_across_groups`).

**Expected result:** `<out>/process/name_groups.json` — `{groups:
[{names: [...], confidence: "..."}], issues: {...}}`. Worth a quick human
skim before Step 5, especially any `medium`/`low`-confidence groups or
flagged issues, since this file directly decides what gets merged as "the
same entity."

## Step 5 — Produce result/ (final step)

```powershell
python -m extraction_pipeline.combine_entities --merged "<out>/process/merged" --groups "<out>/process/name_groups.json" --out "<out>/result"
```

**Prerequisites:** Steps 2 and 4 both done.

**What it does:** for characters/locations (the schemas with a `name`
field), applies `name_groups.json`'s groupings to fold matching entities
from *different notes* into one combined record — canonical name is the
longest variant in the group, other variants become aliases, facts are
merged/deduped the same way Step 2 does. For events/threads/relationships
(no `name` field, so nothing to group by), it just flattens every note's
merged entities into one list — no data lost, since each fact already
carries the note/chunk it came from. No model calls either way — purely
mechanical application of Step 2 and Step 4's output.

**Expected result:** `<out>/result/characters.json`,
`locations.json`, `events.json`, `threads.json`, `relationships.json` —
one flat file per schema, nothing else in the folder besides
`RUN_SUMMARY.md` (from Step 1).

## Full pipeline, start to finish

```powershell
$out = "D:\DnD\Campaigns\Tyranny of Dragons\Knowledge Base\Context\<Name>"

python -m extraction_pipeline.cli --out $out --dry-run                                          # size it first
python -m extraction_pipeline.cli --out $out                                                     # Step 1
python -m extraction_pipeline.merge --out $out                                                   # Step 2
python -m extraction_pipeline.list_names --root "$out\process\merged" --out "$out\process\entity_names.txt"   # Step 3
python -m extraction_pipeline.group_names --root "$out\process\merged" --out "$out\process\name_groups.json"  # Step 4
python -m extraction_pipeline.combine_entities --merged "$out\process\merged" --groups "$out\process\name_groups.json" --out "$out\result"  # Step 5
```

**End-to-end expected result:** given N `.md` notes under `--out`'s
scope, `<out>/result/` ends up with one clean flat file per schema
(every entity/event/thread/relationship the run found, each fact traced
back to its source note and chunk) plus `RUN_SUMMARY.md` as the run's
quality report (quarantine count, quote-match rate, worst files).
Everything else the pipeline produced along the way — raw per-chunk
output, merge working files, the name audit, `name_groups.json` — stays
in `<out>/process/`.

Steps 3–5 only need re-running when Step 1 is re-run over a changed or
expanded scope (new notes → new name variants to resolve). Step 1 itself
is safe and cheap to re-run any time — cached units are skipped.

## Migrating an old-layout output folder

Output produced before this process/result split existed sits flat —
`<out>/<schema>/`, `<out>/merged/`, `<out>/combined/`, etc. Reorganize it
in place (no re-extraction, no model calls except none — it's pure
filesystem moves plus rerunning Step 5's logic against the moved files):

```powershell
python -m extraction_pipeline.reorganize_output --out "<output dir>"
```

Safe to run more than once — anything already in the new layout, or
simply missing, is skipped. Requires `merged/` and `name_groups.json` to
already exist (i.e. Steps 2 and 4 already ran under the old layout) to
regenerate `result/`; otherwise it moves what it can and tells you what's
still missing.
