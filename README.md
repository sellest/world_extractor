# World Index

**A memory for your campaign that an AI assistant can actually search.**

World Index turns a campaign's notes into a searchable database of facts and serves it to Claude (or any MCP client) through a set of tools. You ask a question in plain words — *"what was the name of the first mate on Kaladwen's ship?"* — and the assistant looks it up in your notes instead of guessing, with a link back to the exact note the answer came from.

It is not an AI game master. It does not write your campaign or run your sessions. It is a prep tool: it lets you work on your world with an assistant that knows what you have already written. And it's token-efficitent.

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

### What you need

- **Windows or macOS.**
- **Python 3.10 or newer** — developed and tested on 3.14.
- **A Claude (Anthropic) or OpenAI API key**, with access to the models
  you use and available API credit. Model calls are billed to that account.
  You don't need Ollama or a GPU for this setup.
- **Claude Desktop or the ChatGPT desktop app** — optional chat interfaces
  for asking questions about the finished database. You can
  also check the database through the dashboard's query tool.

### Install

From the project folder on Windows:

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

On macOS:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### Run the dashboard

Activate venv in the project folder

```powershell
.\.venv\Scripts\Activate.ps1
```

```powershell
python main.py
```

It opens <http://127.0.0.1:8801> in your browser. Open the Help tab to learn about the process.

The launcher starts the dashboard implemented in `extraction_pipeline/control/app.py`.
The `.venv` folder contains the Python environment and dependencies, not the app's source.

### Limitations

- Extraction quality depends on how the notes are written. Short, clear notes extract better than stream-of-consciousness.
- It reads notes; it does not write them. Keeping notes up to date is still the GM's job.
- Tool responses can be large, and MCP work burns tokens quickly. Narrow queries work best.

### Tests

```powershell
python -m pytest -q
```

### License

> License goes here.
