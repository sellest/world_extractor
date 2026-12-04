# world_index MCP server

Exposes the seven world queries (`who`, `facts`, `search`, `related`,
`timeline`, `where`, `unexecuted`), the three source-checking
tools (`neighbors`, `note_context`, `read_note`), `list_entities` (browse
without already knowing a name), `list_worlds`/`select_world`, and two
published-lore lookups (`lore_search`, `lore_page`), and the correction tools
(see "Corrections" below) as MCP tools so the
**Claude Desktop or ChatGPT desktop** — plain chat, no terminal — can answer world
questions.

Every tool returns the same Markdown the CLI prints (it shares
`world_index.render`): each fact line is `"quote" — [[note]] (layer)`, output
is capped at ~1500 tokens, a truncated result ends `… showing X of Y, use
--limit for more`, and an empty result is `no matches`.

## Shared assistant instructions

[instructions.md](instructions.md) contains the shared rules for evidence,
citations, layers, world selection, source context, and published lore. The
server sends this file as its MCP instructions when a client connects. These
rules belong to World Index and do not depend on a client's local skill folder.
Restart your client's World Index MCP server after changing the instructions.

The [CLI guide](CLI_README.md) documents the equivalent terminal queries.
Claude Code can use the small [world skill adapter](claude_code/SKILL.md) to
discover those queries and load the same shared instructions. Install it locally
from the repository root:

```powershell
New-Item -ItemType Directory -Force .claude/skills/world
Copy-Item world_index/claude_code/SKILL.md .claude/skills/world/SKILL.md
```

On macOS or Linux:

```bash
mkdir -p .claude/skills/world
cp world_index/claude_code/SKILL.md .claude/skills/world/SKILL.md
```

`.claude/` is ignored by Git. The adapter template, shared instructions, and CLI
guide stay tracked under `world_index/`. MCP clients do not need the local adapter.

## Prerequisites

Start the dashboard once (`uv run main.py`), so uv creates the project's
`.venv`, and build a world: `world.db` must exist.

## Register through the dashboard

Open **System → MCP Setup**, choose **Claude Desktop** or **ChatGPT desktop /
Codex**, then press **Install / update** and restart the selected client.
The installer uses the running Python environment, preserves other servers
and settings, and backs up an existing config as `<config filename>.bak`.
The server reads the saved world registry, so the dashboard installation
does not need a fixed `WORLD_DB` path.

## Register manually with ChatGPT desktop / Codex

The ChatGPT desktop app, Codex CLI and IDE extension share MCP settings in
`~/.codex/config.toml`. If `CODEX_HOME` is set, use its `config.toml` instead.
Add a stdio server using your project's absolute paths:

```toml
[mcp_servers.world]
command = "/absolute/path/to/qwen/.venv/bin/python"
args = ["-m", "world_index.mcp_server"]
cwd = "/absolute/path/to/qwen"

[mcp_servers.world.env]
PYTHONPATH = "/absolute/path/to/qwen"
```

On Windows, use the environment's `.venv/Scripts/python.exe` and Windows
paths (forward slashes work in TOML strings). Restart the client after
saving. You can also add the server in **Settings → MCP servers**. See the
[official MCP documentation](https://learn.chatgpt.com/docs/extend/mcp).

This config connects a desktop client. ChatGPT on the web does not read
local config files; it needs a plugin connection through a public endpoint
or [Secure MCP Tunnel](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels).
The existing stdio server can be used through that tunnel, but the dashboard
does not create or manage tunnels.

## Register manually with the Claude desktop app

Edit the app's config file:

- **Windows:** `%APPDATA%\Claude\claude_desktop_config.json`
- **macOS:** `~/Library/Application Support/Claude/claude_desktop_config.json`

Add a `world` server (merge into `mcpServers` if the key already exists):

```json
{
  "mcpServers": {
    "world": {
      "command": "C:/path/to/world-index/.venv/Scripts/python.exe",
      "args": ["-m", "world_index.mcp_server"],
      "cwd": "C:/path/to/world-index",
      "env": {
        "PYTHONPATH": "C:/path/to/world-index"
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

Replace the example paths with your checkout's paths and restart the desktop app.
The world tools appear in the client's tools menu.

The server keeps read-only in-memory database snapshots, leaving the source
database file free for updates on Windows. A changed database or registry path
is picked up on the next query. Restart existing MCP processes once after
upgrading from the earlier version that held database files open.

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

`facts` groups quotes beneath one `[[note path]]` heading per note. When a
page has one layer it is named once in the header; mixed layers remain tagged
on each quote. `who` collapses identical observations within each layer and
keeps their source links. For its complete original observation list, call
`who(..., as_json=true)`.

`related` also groups relationships by note. A uniform layer is stated once
in the header; mixed layers have separate layer subheadings within each note.
Exact duplicate relationships (including their evidence quote and direction)
are collapsed within the same layer, even across notes, with the additional
source links retained.

Markdown also collapses equal quote/layer facts across notes and equal
entity/kind/quote/layer rows in `neighbors`, retaining the requested target
fact id. This applies to each returned page; stored rows, raw JSON, counts,
and pagination offsets remain unchanged. `positions=true` preserves distinct
document positions in `facts` and `neighbors` for chronology.

Position keys (`chunk:offset`) are hidden by default. Pass `positions=true`
to `facts`, `timeline`, or `neighbors` when merging separate answers into
chronology. Keys compare only within the same note; they are not file offsets.
`note_context` returns `mode: section|window` (a window when the section is
too long, the note has no headings, or the enclosing block is too short to say
anything) and `quote_found: false` when the quote is no longer in the note
verbatim — which means the note was edited since the build and the fact is no
longer evidenced.

A heading-path entry wrapped in asterisks — `**Событие 3: Раскрытие плана**` —
is an all-bold line the author used as a separator rather than a `#` heading.
Most notes in this vault carry their structure that way, and it is usually a
heading in all but syntax; treat it as the weaker of the two signals.

## Published lore (the Forgotten Realms wiki)

Two tools read the **published setting** instead of a world:

- **`lore_search(query)`** — matching wiki article titles, each with its
  opening sentence. That sentence is synthesized here, not supplied: this wiki
  returns no search snippets (`srprop=snippet` and the REST `/search/page`
  endpoint both come back empty), so `search` opens the top hits in one batched
  request to annotate them. It also means there is no result total — only
  whether more exist.
- **`lore_page(title)`** — one article: its infobox as fields, then the prose,
  paged like `read_note`. Citations, templates, navigation and image markup are
  stripped, which takes roughly 40% off the source. Redirects are followed and
  reported. The url comes back because the wiki is CC BY-SA.

They take **no `world=` argument** and need no database — nothing here came
from a vault, so tagging it with a world would imply it did. Content is fetched
live and never stored.

**Published lore is not this world's canon.** A campaign contradicts the books
freely, and where the two disagree the notes win. Say which source an answer
came from, and never fold a wiki claim into a list of extracted facts as if it
were one. Use these for background the notes assume the reader already has —
who the Zhentarim are, what a beholder can do — not for what happened at the
table.

Known cosmetic wrinkle: a few infobox fields are template flags rather than
facts (`inhabitants: yes`). They are left in rather than filtered, since a
`yes` is occasionally load-bearing and dropping it silently is worse.

## Standing rule for the model

Same as the skill: **answer world questions only from these tools.** Do not
open the vault notes, the JSON, or `world.db` yourself — the tools are what
resolve aliases, tag each fact with its layer, and cite sources. That includes
note text: `note_context` and `read_note` are how a note gets read, because
they resolve the path against the vault the index was built from and say so
when it no longer exists. Quote; don't paraphrase loosely. Geography and
affiliation come only from tool output.

`lore_search`/`lore_page` are the one exception to "these tools are the world":
they are a *different source*, not another index query. A question about this
campaign is answered from the index even when the wiki has an article on the
same name, and an answer that draws on both says which part came from where.

## Corrections

The only tools that change a world's facts. Ask in plain words ("that fact is wrong",
"Mira is a merchant, not a priestess") and the model calls one of:

| Tool | Does |
|---|---|
| `delete_fact` | removes a wrong fact (by its `#f` id) |
| `add_fact` | records something the notes don't say, as the user's own words |
| `set_field` | replaces an observation such as `role` or `type` |
| `rename_entity` | changes the name an entity is shown under; old names still find it |
| `change_kind` | makes it another kind, e.g. a faction extracted as a character |
| `delete_entity` | removes an entity that isn't real, with its facts and relations |
| `list_corrections` | lists them, and which no longer match anything |
| `undo_correction` | removes one (world.db keeps its effect until the next rebuild) |

Each correction is saved to `corrections.json` next to the world's `world.db`
and applied to world.db at once. Every rebuild applies the file again, so a
correction outlives re-extraction. It names its target by kind and name, or
by note and quote — not by database id, which changes on every build. A
rename or change of kind that lands on an existing entity's kind and name
merges the two, so their facts and relations aren't split. When
re-extraction changes the data so a correction matches nothing, the build
prints it and `list_corrections` shows it as `orphaned`; it is never dropped
silently.

## Entity types

A world's own entity types are added here rather than in the dashboard: the
model can look at the notes, link the new type to the existing ones, and try
it before the whole world pays for it. Ask in plain words ("I want to track
temples: whom each serves and who its priests are"). The model reads
`type_guide` ([entity_type_guide.md](entity_type_guide.md)) and follows it.

| Tool | Does |
|---|---|
| `type_guide` | the procedure the model follows to design a type with you |
| `list_types` | the world's types as YAML: fields, and the types they link to |
| `preview_type` | checks a draft and shows its YAML entry and the exact prompt, without saving |
| `add_type` / `update_type` | saves a new type / changes one added for this world (fields can link to other types and make relations) |
| `set_type_enabled` / `remove_type` | switches a type off or on / deletes one added for this world |
| `estimate_type` | what extracting the type from every chosen note would send, with no model call |
| `try_type` | **paid:** extracts the type from 1–3 notes and shows what it found; the model asks before each call |

Saving a type extracts nothing. The next "Update world" extracts it from
every chosen note, which is paid. A trial's results are cached and reused if
the type is not changed afterwards. Default types (characters, locations,
items, factions, events) have hand-written prompts and can only be switched
off or on. A new type links to them, not the other way round.

## Notes

- Each world's database is read through a read-only snapshot, refreshed when
  the file changes. The correction tools write to the file itself.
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
