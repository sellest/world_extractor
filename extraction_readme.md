# Extraction Pipeline ? Operating Guide

The dashboard is the default workflow. Run `python main.py`, choose a provider
and model in **System > Setup**, create a world, and press **Build world**.
Use **Update world** after changing your notes. This runs extraction, merging,
automatic name grouping, combining, and database rebuilding in order.

**Advanced > Extraction** and **Advanced > Build Database** expose individual
stages, scoped runs, dry runs, manual name grouping, and optional alias review.
Alias check is not part of the normal World button. Use it in Advanced to
compare names with an existing database before combining.

## Prerequisites

- Install uv as described in [README.md](README.md). Run the commands below
  from the project folder through uv, e.g. `uv run python -m extraction_pipeline.cli ...`,
  or with the project's `.venv` activated.
- Choose **Claude** or **ChatGPT** and save an API key in the dashboard, or set
  `ANTHROPIC_API_KEY` / `OPENAI_API_KEY`. An environment variable takes priority
  over a saved key. Extraction and automatic grouping incur API charges.
- Select a model your account can use. The provider receives selected note
  content for extraction and extracted names for grouping.
- Choose your Markdown notes folder and an output folder. Notes are read;
  generated data is written to the output folder. Keep output separate from
  source notes; the current output folder is automatically excluded.

The dashboard creates `extraction_pipeline/config.local.yaml` for model and
concurrency settings. This file is ignored by Git. CLI commands prefer it when
present, otherwise use the portable `config.yaml`; `--config` selects another
file explicitly. World folders live in the user's world registry rather than
in the public defaults.

## Output layout

Under your chosen output folder:

- `process/<schema>/`: reusable raw per-chunk JSON cache.
- `process/extraction_manifest.json`: the current extraction plan.
- `process/merged/<schema>/`: current per-note merged results.
- `process/name_groups.json`: cross-note entity name groups.
- `process/name_groups.previous.json`: the preceding grouping report, when replaced.
- `process/_quarantine/`: units that failed validation.
- `result/`: one flat JSON file per schema, `note_layers.json`, and the extraction
  quality report `RUN_SUMMARY.md`.
- `world.db`: the finished SQLite database.
- `backup/`: up to three previous database versions.

Schemas are characters, locations, items, factions, events, and
relationships. Relationships depend on characters and run last.

## 1. Extract notes

```powershell
python -m extraction_pipeline.cli --vault "<notes folder>" --out "<output folder>" --provider openai --model "<model ID>"
```

Use `--provider anthropic` for Claude.
Useful flags:

- `--only "chapters/*"`: select vault-relative globs; repeat to include several.
  Explicitly naming an excluded folder includes it, except for the output folder.
- `--schema characters`: select entity types; repeat for several. With none,
  every type of the world runs (see "Entity types" below).
- `--layer canon`, `account`, or `reference`: choose the source's meaning.
- `--sample N` / `--limit N`: process at most N notes.
- `--dry-run`: make real sample calls and estimate runtime without writing
  extraction output. API calls in a dry run are still billed.
- `--max-chunk-chars N`: cap the chunk size, preserving paragraph boundaries.
- `--force`: bypass cached results.
- `--concurrency N`: change the number of parallel extraction calls.

Each unit is validated and quote-checked. Invalid structure is retried; an
exhausted unit is quarantined. A quote that does not match its source is retained
with `verified: false`, so inspect the summary's quote-match and quarantine data.

Successful units are written atomically. Rerunning reuses valid cache entries,
and renamed notes can reuse unchanged content without another model call.
Model output can vary between identical calls.

## Entity types

What each pass looks for is listed in `extraction_pipeline/entity_types.yaml`:
characters, locations, items, factions and events, plus the fixed
`relationships` pass whenever characters are on the list. A world can use its
own list instead: copy that file into the world's output folder (next to
`world.db`) and edit it. Add a type with a `describe` line and its fields and a
prompt is generated for it from `prompts/custom_entity.md`; remove a type to
stop paying for it. The comments at the top of the file explain every key.

Editing a generated type re-extracts only that type. The built-in types keep
their hand-written prompts, so their cached results stay valid.

The dashboard's **Types and entities** screen and `world types` make the common
changes without editing the file: switch a type off (`enabled: false`; it stays
in the file and a field linking to it keeps its text without the relation), switch
it back on, or add a simple type from a name, a description and a few fields.
The first change copies the defaults into the world's folder; after that the
world keeps its own list and later changes to the defaults don't reach it.

## 2. Merge current chunks

```powershell
python -m extraction_pipeline.merge --out "<output folder>"
```

The manifest selects the current note hashes, chunk indexes, model, prompt
version, chunk budget, and source layer. Raw chunks from deleted or renamed notes, surplus
chunks from shortened notes, and stale output from failed re-extraction stay in
cache but do not contribute to the new merged results.

A scoped extraction preserves unchanged results outside the scope. Changed,
deleted, excluded, or too-short notes are omitted until eligible and extracted
again. To update everything, leave the folder selection empty. Start with an
extraction run after upgrading a legacy output folder; directories without a
manifest still support the legacy merge behavior.

Merge combines exact entity names within a note, deduplicates identical quotes,
and keeps conflicting scalar values visible rather than choosing one silently.

## 3. Inspect names (optional)

```powershell
python -m extraction_pipeline.list_names --root "<output folder>/process/merged"
```

This is a deterministic audit of extracted entity names and references, with
no model call.

## 4. Group name variants

The World button performs this automatically with Sol or Opus, independently
of the extraction model. A local extraction run uses a saved Claude key first,
then an OpenAI key. Existing groups are reused while the name set and prompt
version are unchanged; additions or removals regenerate them and preserve the
previous report. This is the model-assisted post-processing stage.

Without an API key, use **Advanced > Build Database > Build the hand-off**,
copy the prompt into your chat client, then paste and validate its JSON result.

The standalone CLI uses your configured provider/model:

```powershell
python -m extraction_pipeline.group_names --root "<output folder>/process/merged" --out "<output folder>/process/name_groups.json"
```

Review low-confidence groups if identity matters. Invented names are dropped,
duplicate claims keep their first group, and omitted names become singletons.

## 5. Combine and build the database

```powershell
python -m extraction_pipeline.combine_entities --merged "<output folder>/process/merged" --groups "<output folder>/process/name_groups.json" --out "<output folder>/result"
python -m world_index.build --result "<output folder>/result=canon" --out "<output folder>/world.db"
```

Combine folds characters, locations, items, and factions using the name groups.
Other schemas are flattened. Empty schema files are rewritten too, so deleting
the last entity cannot leave an old result behind.

Repeat `--result DIR=LAYER` to build from additional result folders. Per-note
layers in `note_layers.json` override that folder's declared fallback layer.
The new database is built in a temporary file and replaces the current database
only on success; the previous database is backed up first.

The MCP server refreshes its read-only in-memory snapshot on the next query
following a rebuild. Restart an existing server once after upgrading from the
older version that kept a database file open on Windows. See the [MCP guide](world_index/MCP_README.md)
and [CLI query guide](world_index/CLI_README.md) for querying the finished world.

## Migrating an old output layout

If output predates the `process/` and `result/` split:

```powershell
python -m extraction_pipeline.reorganize_output --out "<output folder>"
```

This moves existing generated files into the new layout. Already-moved or
missing files are skipped. Rerun extraction and the subsequent stages to create
a manifest and reconcile current notes.
