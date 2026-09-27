# world_index MCP server

Exposes the eight world queries (`who`, `facts`, `search`, `related`,
`threads`, `timeline`, `where`, `unexecuted`), the three source-checking
tools (`neighbors`, `note_context`, `read_note`), `list_entities` (browse
without already knowing a name), and `list_worlds`/`select_world` as
MCP tools so the **Claude desktop app** — plain chat, no terminal — can
answer world questions.

Every tool returns the same Markdown the CLI prints (it shares
`world_index.render`): each fact line is `"quote" — [[note]] (layer)`, output
is capped at ~1500 tokens, a truncated result ends `… showing X of Y, use
--limit for more`, and an empty result is `no matches`.

The Claude Code `world` skill (`.claude/skills/world/`) is the equivalent
for Claude Code. Use that in the terminal / IDE; use this in the desktop app.

## Prerequisites

```
pip install "mcp>=1.2,<2"          # already in requirements.txt
python -m world_index.build ...  # world.db must exist
```

## Register it with the Claude desktop app

Edit the app's config file:

- **Windows:** `%APPDATA%\Claude\claude_desktop_config.json`
- **macOS:** `~/Library/Application Support/Claude/claude_desktop_config.json`

Add a `world` server (merge into `mcpServers` if the key already exists):

```json
{
  "mcpServers": {
    "world": {
      "command": "d:\\Python\\Projects\\qwen\\.venv\\Scripts\\python.exe",
      "args": ["-m", "world_index.mcp_server"],
      "cwd": "d:\\Python\\Projects\\qwen",
      "env": {
        "PYTHONPATH": "d:\\Python\\Projects\\qwen",
        "WORLD_DB": "D:\\DnD\\Campaigns\\Tyranny of Dragons\\Knowledge Base\\Context\\world.db"
      }
    }
  }
}
```

- `command` must be the venv's Python (it has `mcp` and the project deps).
- `cwd` has to be the repo root so `world_index` imports — but set
  `PYTHONPATH` too and **never omit `env` entirely**. Some MCP clients
  don't reliably honor `cwd` for `-m` module resolution when a server
  config has no `env` key at all, which fails as `ModuleNotFoundError: No
  module named 'world_index'` despite `cwd` being correct.
  `PYTHONPATH` sidesteps that regardless of how the client spawns the
  process. The dashboard's MCP Setup tab always sets this correctly.
- `WORLD_DB` is optional and normally omitted — worlds come from the
  registry (see below). It's the legacy single-world fallback, used
  only when nothing is registered. There is no built-in database path: one
  machine's world location means nothing on another's.

Restart the desktop app. The eleven tools appear under the 🔌 / tools menu.

## Multiple worlds

Worlds are registered by name in a small JSON registry file (read and
written by `world_index/worlds.py`), managed from the dashboard's
**World** card — set a world's vault and output folder and press
Save; its `world.db` is derived from the output folder. The registry
lives at `~/.world_index/worlds.json` by default (`WORLD_REGISTRY`
env var overrides that).

- **One world registered:** nothing to call first, it's used
  automatically. Same for `WORLD_DB` when the registry is empty.
- **None registered:** every tool reports that, rather than guessing a
  path. Save a world in the dashboard first.
- **More than one registered:** call `select_world(name)` once at the
  start of a conversation (`list_worlds()` first if you don't already
  know the names) — every other tool then runs against that world until
  it's called again. Every tool also takes an optional `world=` argument
  to override the active one for a single call.

The server process (and its `select_world` state) can outlive any one
conversation — if answers ever seem to be coming from the wrong world,
just call `select_world` again.

## Browsing and disambiguation by id

`list_entities(kind=..., layer=...)` enumerates entities without needing a
name up front — every character, every event, everything of one kind, or
the whole world. Each result shows `[id N]`. `who`, `facts`, `related`,
and `where` all take an `id` argument as an alternative to `name` — pick
one from `list_entities`, or from an earlier ambiguous `who`/`facts`
result's own candidate list, and re-call with `id` to resolve it directly
without re-triggering the ambiguity. `timeline` and `unexecuted` take
`entity_id` the same way, alongside their existing `entity` filter.

## Checking what a quote actually is

A quote can be accurate as text and still be wrong as meaning, because the
note around it says what kind of text it is — a recorded event, a scenario
someone planned, an illusion a character saw. Three tools reach that context,
cheapest first:

- **`neighbors(fact_id)`** — the facts written just before and after this one
  in the same note. No file access at all; usually enough. If the facts around
  "stabbed her in the back" mention an illusion, the question is answered.
- **`note_context(fact_ids)`** — the section of the note each quote sits in,
  plus the chain of headings above it. Up to 20 ids per call, and batching is
  the point. The heading path alone often settles it: a quote under
  `Потенциальные сценарии > Сценарий 1` is a plan, and nothing in the quote
  says so.
- **`read_note(path)`** — a whole note, paged, for reading a chapter plan or a
  status document end to end.

`facts` and `search` print the id to pass, as `#fN` after each quote.
`note_context` returns `mode: section|window` (a window when the section is
too long, the note has no headings, or the enclosing block is too short to say
anything) and `quote_found: false` when the quote is no longer in the note
verbatim — which means the note was edited since the build and the fact is no
longer evidenced.

A heading-path entry wrapped in asterisks — `**Событие 3: Раскрытие плана**` —
is an all-bold line the author used as a separator rather than a `#` heading.
Most notes in this vault carry their structure that way, and it is usually a
heading in all but syntax; treat it as the weaker of the two signals.

## Standing rule for the model

Same as the skill: **answer world questions only from these tools.** Do not
open the vault notes, the JSON, or `world.db` yourself — the tools are what
resolve aliases, tag each fact with its layer, and cite sources. That includes
note text: `note_context` and `read_note` are how a note gets read, because
they resolve the path against the vault the index was built from and say so
when it no longer exists. Quote; don't paraphrase loosely. Geography and
affiliation come only from tool output.

## Notes

- Each world's database is opened **read-only**, once per server process,
  and the connection reused for the rest of that process's life.
- Staleness (a source note changed since the last build) is checked the first
  time each world is connected to; the warning goes to the server's
  stderr, which the app shows as a server log. A stale answer is still
  returned — rebuild and restart the server to clear it.
- `timeline` is chapter order, not a calendar (the notes carry no dates). Scope
  it with `from_episode`/`to_episode` (e.g. `03.00`..`03.99`) or an `entity`.
- Known data-quality gaps (frontmatter lines extracted as facts on a few
  entities; role-synonym sprawl on major characters) carry over from the index
  and need a phase-1 re-extraction to fix. Read past them.

## Run it by hand

```
WORLD_DB=... python -m world_index.mcp_server   # speaks MCP over stdio; Ctrl-C to stop
```
