# Setting up World Index for a user

This guide is for an AI agent that installs and sets up World Index for the
person it works for. A person can follow it too. It covers what the tool is,
how to install it, connect the user's notes, save their API key, build a
world, connect a chat app, and check that everything works.

If you are changing World Index's code rather than setting it up, read
`.agents/AGENTS.md` instead.

## What it is

World Index turns a tabletop campaign's Markdown notes into a searchable
database of facts, called a **world**. Claude Desktop or ChatGPT desktop /
Codex then answer questions about the campaign through its MCP server, citing
the notes.

- **Extraction:** a model reads every chosen note through the user's own API
  key, which is paid. The cache means unchanged notes are never sent again.
- **Notes and layers:** the notes stay where they are. Each folder's notes are
  either GM notes (`canon`) or a player journal (`account`).
- **Several worlds:** one machine can hold several worlds. One chat-app
  connection serves all of them.
- **Dashboard:** a browser page on `127.0.0.1:8801` does the same things as
  the command line, but every step below can be done without it.

## Ground rules

- **Money.** Extraction (`update`), name grouping (part of `update`) and type
  trials (`types --try`) call the paid model. Before running any of them,
  show the user the free estimate and get a clear yes. Everything else in
  this guide is free.
- **The API key.**
  - Pass the key only through `key`, which reads it from stdin or a hidden
    prompt. Never put it in a command-line argument, a file in the project,
    a log, or your reply.
  - The best option is for the user to type it into the prompt themselves.
  - If the user pastes the key to you, pipe it into `key` once and do not
    repeat it.
- **Privacy.** The notes are private. Their text goes to the extraction
  provider and nowhere else. Do not quote them in anything you publish.
- **Chat apps.**
  - Change a chat app's configuration only with `connect`, which keeps a
    `.bak` of the old file. Never edit that file by hand.
  - Do not close or restart the user's apps yourself. Ask the user to do it.

## Commands

Run every command in the project folder. `world` below stands for:

```text
uv run python -m world_index.cli
```

Every command prints what it did. A non-zero exit code means an error, and
the message says what to do. `world <command> --help` lists the flags.

## 1. Install

1. **Platform.** Windows or macOS. The project folder is wherever the user
   keeps it.
2. **uv.** It installs Python and every dependency.
   - Check whether it is already there with `uv --version`.
   - If not, ask the user before installing it. On Windows, in PowerShell:
     `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`.
     On macOS: `curl -LsSf https://astral.sh/uv/install.sh | sh`.
   - Open a new terminal afterwards so `uv` is on the PATH.
3. **First run.** Run `world check`. The first run takes a minute while uv sets
   up `.venv`. The output lists what is still missing.

## 2. Model and API key

1. **Provider.** Ask which provider the user pays for: `anthropic` (Claude) or
   `openai` (ChatGPT).
2. **Save the key.** Run `world key --provider openai`. The user pastes the
   key into the hidden prompt. If they gave it to you, pipe it instead:
   `... | world key --provider openai`.
   - Keys are stored in `~/.world_index/api_keys.json`, outside the project.
   - Several keys can be saved under different names (`--name work`).
3. **Test the key** with `world key --test`. This is free: it only lists the
   models the key can reach.
4. **Choose the model.** `world model --list` shows the models. Pick one with
   the user, then run `world model --provider openai --model <id>`.
   - The choice is saved in `extraction_pipeline/config.local.yaml`, which git
     ignores.
   - Changing the model later re-extracts every note on the next update
     (paid), so settle it now.

## 3. Create the world

1. **Notes folder.** Ask where the notes are: a folder of `.md` files, such as
   an Obsidian vault.
2. **Data folder.** Choose where the world's data goes. A folder next to the
   notes works well, for example `<notes>-world`. The data folder holds the
   extraction cache, so do not put it in a temporary place.
3. **Create the world:**
   ```text
   world create "Name" --notes "<notes folder>" --out "<data folder>"
   ```

## 4. Choose the notes

Run `world notes --world "Name"`. It prints every folder with how many of its
notes are chosen. By default every note is chosen, except the folders listed
in `exclude_dirs` in the settings (`Templates`, `Attachments` and the like),
and every note is GM notes (`canon`).

Go through the folders with the user:

- `--exclude "Drafts"` leaves a folder out. `--include "Templates/x.md"`
  brings back a single note.
- `--layer "Journal=account"` marks a folder as a player journal: what
  players saw and believe, not necessarily what is true.
- `--files` lists the individual notes too.

The choice is saved with the world, and `update` follows it.

## 5. Build it

1. **Estimate.** `world update --world "Name" --estimate` is free and says
   how much would be sent to the model. Turn it into money with the provider's
   price for the chosen model, tell the user, and wait for their yes.
2. **Build.** `world update --world "Name"` extracts, merges, groups name
   variants and builds `world.db`.
   - A large vault can take a long while.
   - If the run stops, running the same command again resumes it, and nothing
     already extracted is paid for twice.
3. **Later updates.** After the user edits notes, the same command extracts
   only what changed.

## 6. Connect a chat app

1. **Connect.** Run `world connect --client claude` for Claude Desktop, or
   `--client chatgpt` for ChatGPT desktop / Codex.
2. **Restart the app.** Ask the user to quit the app completely (on Windows
   also from the tray) and open it again.
3. **First question.** In the app, the user can ask "list my worlds" and then
   a question about the campaign.

If the project folder moves or is reinstalled, `world connect --check`
reports `outdated`. Run `connect` again.

## 7. Check

`world check` prints `[ok]` or `[!!]` for:

- the settings and the model;
- the key;
- every world, with whether it is built and how its last update ended;
- each chat app's connection.

Its exit code is 0 only when everything is in place. It makes no model call.

To check the data itself, without the chat app:

```text
world list --world "Name" --limit 10
world who "<a name from the notes>" --world "Name"
```

## Day to day

- **Dashboard.** `start.bat` (Windows) or `start.command` (macOS) opens it. It
  can update a world, change the chosen notes, switch entity types on or off,
  and connect the chat apps.
- **In the chat app.** Questions, fixes to wrong facts (corrections) and new
  entity types all happen there. To add a type, the model follows a procedure
  of its own (`type_guide`).
- **Updating World Index.** Run `git pull` in the project folder. Then the user
  restarts the chat app so it picks up the new server.

## When something goes wrong

| Symptom | Cause and fix |
| --- | --- |
| `Access is denied` under `.venv` while uv installs | Claude Desktop is running the server from `.venv`. The user quits it completely, then the command is run again. |
| `no ... key` | Save one: section 2. |
| `connect --check` says `outdated` | The app starts the server from an old place. Run `connect` again and have the user restart the app. |
| The chat app doesn't list the world | It wasn't restarted after `connect`, or `world check` shows a problem. |
| `update` fails part-way | Read the message. Run the same command again to resume. |

## Where things are

| What | Where |
| --- | --- |
| Registered worlds | `~/.world_index/worlds.json` |
| API keys | `~/.world_index/api_keys.json` (or the `ANTHROPIC_API_KEY` / `OPENAI_API_KEY` environment variables, which win) |
| Model and settings | `extraction_pipeline/config.local.yaml` |
| A world's data | its `--out` folder: `world.db`, the extraction cache in `process/`, `notes_selection.json`, `entity_types.yaml`, `corrections.json` |

More detail: [README.md](README.md),
[world_index/CLI_README.md](world_index/CLI_README.md) for every command,
and [world_index/MCP_README.md](world_index/MCP_README.md) for the chat
apps.
