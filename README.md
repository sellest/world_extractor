# World Index

Turns a folder of worldbuilding notes (a TTRPG campaign, a novel series, a
shared setting) into a database you can ask questions
of — "who is Rezmir", "what happened in chapter 3", "which plot threads are
still open" — in a normal Claude chat window.

A local AI model reads every note and pulls out the characters, locations,
events, plot threads and relationships, quoting the note each fact came
from. Nothing is invented and nothing leaves your machine: the model runs
locally, and the result is an ordinary file in your own folder.

## What you need

- **Windows or macOS.**
- **[Ollama](https://ollama.com)** — runs the local model.
- **A GPU helps a lot.** The default model (`qwen3:32b`) measured 28 GB of
  VRAM in use on an RTX 5090; the dashboard checks your card and
  recommends a smaller model if it has to. Without a GPU it still works,
  just slowly.
- **Python 3.10 or newer** — developed and tested on 3.14.
- **[Claude Desktop](https://claude.ai/download)** — optional, and the
  nicest way to actually use the finished database.

## Install

```powershell
winget install Ollama.Ollama          # macOS: download from ollama.com
ollama pull qwen3:32b                 # or a smaller one — see Setup in the dashboard

cd path\to\qwen
python -m venv .venv
.venv\Scripts\activate                # macOS: source .venv/bin/activate
pip install -r requirements.txt
```

There's no API key and no account to set up — everything runs locally.
Ollama starts as a background service on `localhost:11434`; nothing else
to launch.

## Run the dashboard

```powershell
python -m extraction_pipeline.control.app
```

It opens <http://127.0.0.1:8801> in your browser. Everything below happens
there; the Readme tab inside repeats these steps in more detail.

## Using it

**First, name a world.** In the **World** card at the top, press
**New**, pick the folder your notes are in, and press **Save world**.
The output folder fills in by itself — everything generated goes there, and
the card shows you exactly where. You only ever pick these two folders;
every other path is worked out from them.

Then the three numbered tabs, left to right:

1. **Extraction** — reads your notes through the model. Pick which folders
   to include, run a dry run to see how long it'll take, then queue it.
   This is the slow part: budget minutes per note. It's resumable, and
   re-running only processes notes that actually changed.
2. **Build Database** — five steps in order: merge the per-chunk files,
   group name variants (the same character gets written differently across
   notes — a nickname, a title, a short form; you paste that list into
   Claude or ChatGPT and paste the answer back), optionally check the new
   names against the existing database, combine, and rebuild. **Run all
   steps** does the whole thing and only stops if it needs a decision from
   you.

Under **System** you'll find model setup, a query tool for checking what
landed in the database, and the Claude Desktop connection.

## Asking questions in Claude Desktop

**System → MCP Setup → Install / update**, then restart Claude Desktop. It
can then answer about any world you've saved, and it cites the note each
answer came from. With more than one world saved, start a conversation
by asking it to pick one.

## Where your data lives

Your notes are never modified. Everything generated goes under the output
folder you chose:

```text
<output folder>
  process\             working files — the model's raw output, the cache
  process\name_groups.json
  result\              the finished extraction, one file per kind
  world.db          the database Claude reads
  backup\              the three previous databases
```

Delete `process\` and you'll pay for the extraction again; delete
`world.db` and you can rebuild it in a minute from `result\`.

## Running it from a terminal instead

Every step the dashboard does is a command you can run yourself — see
[extraction_readme.md](extraction_readme.md) for the pipeline and
[world_index/MCP_README.md](world_index/MCP_README.md) for the
database and Claude Desktop wiring.

## Tests

```powershell
python -m pytest -q
```
