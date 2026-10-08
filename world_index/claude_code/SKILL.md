---
name: world
description: >-
  Answer questions about a saved world's notes using the World Index CLI.
  Use for campaign facts, entities, source context, and recorded plans;
  not for general coding tasks in this repository.
---

# World Index for Claude Code

Read `world_index/instructions.md` from the repository root before answering
world questions. It contains the shared rules for sources, citations, layers,
disambiguation, and source context used by the MCP server too.

Run queries from the repository root using the project's Python environment:

```text
python -m world_index.cli <subcommand> [NAME|TEXT] [flags]
```

For multiple registered worlds, pass `--world NAME`; use `--db PATH` for an
unregistered database. Global flags work before or after the subcommand.

Read `world_index/CLI_README.md` for the relevant command's flags and examples.
The CLI names `list`, `note-context`, and `read-note` correspond to the MCP
tools `list_entities`, `note_context`, and `read_note`. Published-lore tools
are available through MCP; do not invent CLI equivalents.

For a client connected to the World Index MCP server, use its query tools
instead of launching CLI commands. Connection setup is documented in
`world_index/MCP_README.md`.
