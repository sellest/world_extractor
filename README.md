# World Index

Turns a folder of worldbuilding notes (a TTRPG campaign, a novel series, a
shared setting) into a database you can ask questions
of — "who is Rezmir", "what happened in chapter 3", "which plot threads are
still open" — in Claude Desktop or the ChatGPT desktop app.

Claude or OpenAI models read your notes and pull out characters, locations,
events, plot threads and relationships, keeping quotes and source references
for each fact. The result is an ordinary database file in your own folder.
Ollama is an optional alternative for running extraction locally.

## What you need

- **Windows or macOS.**
- **Python 3.10 or newer** — developed and tested on 3.14.
- **A Claude (Anthropic) or OpenAI API key**, with access to the models
  you use and available API credit. Model calls are billed to that account.
  You don't need Ollama or a GPU for this setup.
- **Claude Desktop or the ChatGPT desktop app** — optional chat interfaces
  for asking questions about the finished database. You can
  also check the database through the dashboard's query tool.

## Install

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

## Run the dashboard

```powershell
python -m extraction_pipeline.control.app
```

It opens <http://127.0.0.1:8801> in your browser. Everything below happens
there; the Help tab inside repeats these steps in more detail.

## Using it

**First, set up the model.** Open **System → Setup**, select **Claude** or
**ChatGPT**, add your API key, and choose an extraction model from the
models available to that key. Keys are saved on your computer, outside
the project folder. Extraction sends the selected notes to that provider;
the source notes and generated database stay in your folders.

**Then, name a world.** Press **Create world** beside the **World** selector,
give it a name, pick the folder your notes are in, and press **Save world**.
The output folder fills in by itself — everything generated goes there, and
the card shows you exactly where. You only ever pick these two folders;
every other path is worked out from them. Select a saved world from the
header; use **Edit world** to change its name or folders. Actions stay
disabled until their prerequisites are met, with a message explaining
what to do next.

**Build or update it from the World tab.** Choose which notes to include
(leave the selection empty for all notes), say what kind of notes they are,
and press **Build world** on the first run or **Update world** afterward.
The app extracts the notes, merges results, groups names with Sol or Opus,
combines entities, and rebuilds the database. The progress card shows each
stage and its result. Your previous database stays available until the new
one is ready, with a backup kept when it is replaced.

If a step fails, **Resume build** or **Resume update** continues from the
saved checkpoint. Changed notes, prompts, or settings restart extraction;
its cache still reuses unchanged work. **Stop** interrupts extraction;
later stages finish their current step before stopping. Automatic name
grouping requires a Claude or OpenAI API key. Finish or clear any existing
extraction queue before starting this workflow.

For more control, open **Advanced**, which contains the two original tabs:

1. **Extraction** — reads your notes through the model. Pick which folders
   to include, run a dry run to see how long it'll take, then queue it.
   It's resumable: re-running skips unchanged work when the model,
   prompts and extraction settings are unchanged.
2. **Build Database** — five steps in order: merge the per-chunk files,
   group name variants (the same character gets written differently across
   notes — a nickname, a title, a short form; an API key lets Sol or Opus
   group these automatically), optionally check the new
   names against the existing database, combine, and rebuild. **Run all
   steps** does the whole thing and only stops if it needs a decision from
   you. Without an API key, use the manual name-grouping hand-off first.

Name grouping uses **Sol for OpenAI** or **Opus for Claude**, billed to the
selected provider's API key, even when extraction uses a cheaper model.
With local extraction, it uses a saved Claude key first, then an OpenAI key.
Existing groups are reused when they cover every name and the prompt version
hasn't changed. Regeneration keeps `name_groups.previous.json` alongside the
new report. A failed grouping call stops the build before combining or rebuilding.

Under **System** you'll find model setup, a query tool for checking what
landed in the database, and the desktop app connections.

## Optional: local extraction with Ollama

If you prefer local extraction, install [Ollama](https://ollama.com) and
choose **Local (Ollama)** in **System → Setup**. The dashboard checks your
GPU, recommends a model that fits, and lets you download it. A GPU helps
a lot; CPU-only extraction works but is slower.

On Windows, you can install Ollama with:

```powershell
winget install Ollama.Ollama
```

On macOS, install it from the Ollama website. Make sure Ollama is running;
the dashboard connects to it at `localhost:11434`.

Local extraction needs no API key. If you have a Claude or OpenAI key saved,
automatic name grouping still sends the name list to that provider. For a
workflow without API calls, leave those keys unset and use the manual
name-grouping hand-off instead.

## Asking questions in Claude Desktop or ChatGPT desktop

In **System → MCP Setup**, choose **Claude Desktop** or **ChatGPT desktop /
Codex**, then press **Install / update** and restart that client. Both use
the same local MCP server and saved worlds. The app can then answer about
any world you've saved, and it cites the note each
answer came from. With more than one world saved, start a conversation
by asking it to pick one.

ChatGPT desktop shares its MCP configuration with Codex in
`~/.codex/config.toml` (or under `CODEX_HOME` if set). The installer preserves
other settings and servers and backs up an existing config before updating it.
See the [official MCP setup documentation](https://learn.chatgpt.com/docs/extend/mcp).

ChatGPT on the web doesn't read that local configuration. Connecting the
local server there requires a separate plugin through a
[Secure MCP Tunnel](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels);
the dashboard's installer configures desktop access.

## Where your data lives

Your notes are never modified. Everything generated goes under the output
folder you chose:

```text
<output folder>
  process\             working files — the model's raw output, the cache
  process\name_groups.json
  result\              the finished extraction, one file per kind
  world.db             the database the MCP server reads
  backup\              the three previous databases
```

Delete `process\` and you'll pay for the extraction again; delete
`world.db` and you can rebuild it in a minute from `result\`.

## Running it from a terminal instead

Every step the dashboard does is a command you can run yourself — see
[extraction_readme.md](extraction_readme.md) for the pipeline and
[world_index/MCP_README.md](world_index/MCP_README.md) for the
database and desktop app wiring.

## Tests

```powershell
python -m pytest -q
```
