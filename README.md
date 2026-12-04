# World Index

**A memory for your campaign that an AI assistant can actually search.**

World Index turns a campaign's notes into a searchable database of facts and serves it to Claude (or any MCP client) through a set of tools. You ask a question in plain words — *"what was the name of the first mate on Kaladwen's ship?"* — and the assistant looks it up in your notes instead of guessing, with a link back to the exact note the answer came from.

It is not an AI game master. It does not write your campaign or run your sessions. It is a prep tool: it lets you work on your world with an assistant that knows what you have already written. And it's token-efficient.

## Why

Long campaigns outgrow their GM's memory. After a year of play you have hundreds of notes: NPC cards, session logs, lore, the player's journal, plans that changed three times. The answer to "did I already name this tavern?" is somewhere in there, but finding it takes longer than inventing a new one — and that is how contradictions creep in.

An AI assistant could help, but only if it can see the notes. Pasting documents into a chat does not scale: a big campaign does not fit, and the assistant forgets everything the next day. World Index solves this the other way round: the notes stay where they are, and the assistant gets tools to search them when it needs to.

## What it does

- **Extracts facts from your notes.** Each note is broken into short, self-contained facts about people, places, items and events, and every fact keeps a link to the note it came from.
- **Separates what is true from what the players think.** Facts are kept in two layers: **canon** — the GM's notes, what is actually true in the world, and **account** — the players' journal, what they saw and believe. The assistant can tell "the cultist is lying" from "the player wrote down a lie".
- **Answers with sources.** Every answer can be traced to a note, and the full note can be opened to read the context around a fact.
- **Holds several worlds.** Each campaign is its own world. A published sourcebook can be loaded as a world too as **reference**, so the assistant can check official lore without mixing it into your canon.
- **Knows the published setting.** For Forgotten Realms campaigns, the assistant can also search the Forgotten Realms wiki — clearly labeled as published lore, never confused with your notes. Where the two disagree, your notes win.

## How it works

1. **Extraction.** A pipeline reads the campaign notes (markdown), splits them into facts with an LLM, and links each fact to its entities and its source note.
2. **Storage.** Everything goes into a single SQLite database per world, with full-text search over the facts.
3. **Serving.** An MCP server exposes the database to the assistant through a small set of tools.

The server supplies shared [query instructions](world_index/instructions.md)
for citations, source layers, and interpreting evidence. These are part of World
Index, independent of the client. For terminal usage, see the
[CLI guide](world_index/CLI_README.md); the optional Claude Code adapter and
its local installation are described in the [MCP guide](world_index/MCP_README.md).

## Tools

| Tool | What it does |
| --- | --- |
| `list_worlds` / `select_world` | Choose which campaign to work with |
| `search` | Full-text search across facts, with boolean queries |
| `facts` | All facts about an entity |
| `who` | Find people by role or description |
| `where` | Which notes mention an entity, and how often |
| `read_note` | Read a note in full, paged |
| `note_context` | The text around a specific fact, to see it in context |
| `lore_search` / `lore_page` | Search and read the Forgotten Realms wiki (published lore) |

## Getting started

An AI agent (Claude Code, Codex, ...) can do all of this for you: point it at
[SETUP.md](SETUP.md), which walks it through installing, connecting your notes,
saving your API key, building a world and connecting a chat app.

### What you need

- **Windows or macOS.**
- **[uv](https://docs.astral.sh/uv/)** — it downloads Python and every
  dependency on first start; nothing else needs to be installed by hand.
- **A Claude (Anthropic) or OpenAI API key**, with access to the models
  you use and available API credit. Model calls are billed to that account.
- **Claude Desktop or the ChatGPT desktop app** — optional chat interfaces
  for asking questions about the finished database. You can
  also check the database through the dashboard's query tool.

### Install

Install uv once. `start.bat` and `start.command` offer to do it for you the
first time if uv is missing. To install it yourself on Windows, in PowerShell:

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

On macOS, in Terminal:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

### Run the dashboard

Double-click `start.bat` (Windows) or `start.command` (macOS) in the project
folder. Or, from a terminal in the project folder:

```powershell
uv run main.py
```

The first start takes a minute while uv sets up Python and the dependencies
in `.venv`; later starts are immediate. It opens <http://127.0.0.1:8801> in your browser.
The interface is in English or Russian (the switch is in the header).

To quit, press the power button in the header, or just close the tab: with no tab
open for 30 seconds the dashboard quits by itself, unless a world update is still
running.

1. Open **Settings** (the gear in the header), choose Claude or ChatGPT, save
   your API key, and select a model available to your account.
2. On **Worlds**, press **Create world** and choose your Markdown notes folder
   and a folder for the world's data.
3. Open the world. **Estimate** shows what an update would send to the model,
   for free; **Build world** builds it. Later, use **Update world** after
   editing, adding, moving, or deleting notes.
4. Press the chat button in the header (or **Chat apps** on the world's
   screen) and connect Claude Desktop or ChatGPT desktop / Codex. Quit the app
   completely, open it again, and ask it to select your world. One connection
   serves every world. If the project moves, the window says the connection is
   outdated: press **Update**. See the [MCP guide](world_index/MCP_README.md).

**Change folders** (on the world's screen) points the world at another notes folder or results folder; the results move with it, so nothing is extracted again.

**Types and entities** (on the world's screen) switches entity types on and
off, adds types of your own, and lets you look entities up. Corrections to
facts are made by asking Claude in Claude Desktop (see the MCP guide).

**Developer** holds the pipeline step by step (the old dashboard): single
steps, PDF conversion, the extraction queue, prompts and queries. Its Help
tab explains them.

Extraction and automatic name grouping use your provider's API and incur
charges. Selected note content is sent to the extraction provider; extracted
names are sent to the grouping provider. Grouping uses Sol or Opus separately
from your extraction model; a manual hand-off is available under **Developer > Advanced**. Try a small folder first. An Advanced dry run also makes
real model calls.

Keys live in `~/.world_index/api_keys.json`; worlds are registered in
`~/.world_index/worlds.json`. Model choices are saved in the ignored
`extraction_pipeline/config.local.yaml`. The tracked `config.yaml` contains
portable defaults. The CLI prefers the local file; `--config` can select a
different configuration. For detailed commands, see the [operating guide](extraction_readme.md).

The launcher starts the dashboard implemented in `extraction_pipeline/control/app.py`.
The `.venv` folder contains the Python environment and dependencies, not the app's source.

### Limitations

- Extraction quality depends on how the notes are written. Short, clear notes extract better than stream-of-consciousness.
- It reads notes; it does not write them. Keeping notes up to date is still the GM's job.
- Tool responses can be large, and MCP work burns tokens quickly. Narrow queries work best.
- The dashboard listens on your own computer (`127.0.0.1`); it is intended
  for local use. It has no multi-user accounts or authentication.
- Raw cached chunks are retained, but a manifest keeps retired chunks out
  of new builds. A scoped update keeps unchanged results outside its scope;
  changed or deleted notes outside that scope are omitted until re-extracted.
- MCP caches database snapshots in memory and refreshes them after rebuilding.
  Restart an already-running MCP server once after upgrading to this version.

### Tests

Working on the code itself: the repository root always stays on `main`, and each change is made in its own
worktree under `branches/` — see [AGENTS.md](AGENTS.md) and [.agents/AGENTS.md](.agents/AGENTS.md).

```powershell
uv run pytest -q
```

The test workflow covers Windows, macOS, and Linux on Python 3.10 and 3.14,
including installation and dashboard startup. Tests use fake model responses;
they do not establish extraction quality or model access for your API account.

### License

A license has not been selected yet; it will be finalized before the public release.
