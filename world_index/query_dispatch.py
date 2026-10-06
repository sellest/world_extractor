"""
Dispatch table for the 8 world_index query commands, factored out of
cli.py so the NiceGUI Query tab (extraction_pipeline/control/app.py) can
wrap them without duplicating the query.py/render.py call shape — same
functions, same output cli.py itself produces, just parameterized from
GUI field values instead of argv.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from . import query as q
from . import render

# Which GUI fields each command uses, and which are required — the single
# source of truth for both the Query tab's field visibility and this
# module's own argument extraction below.
COMMAND_FIELDS: dict[str, dict[str, list[str]]] = {
    "who": {"fields": ["name", "id", "layer", "kind"], "required": []},
    "facts": {"fields": ["name", "id", "layer", "since", "kind", "limit", "offset", "quiet", "positions"], "required": []},
    "search": {"fields": ["text", "kind", "layer", "limit", "offset", "quiet"], "required": ["text"]},
    "related": {"fields": ["name", "id", "depth", "layer", "kind", "limit", "offset"], "required": []},
    "threads": {"fields": ["status", "stale_since", "limit", "offset", "unverified"], "required": []},
    "timeline": {"fields": ["from_", "to", "entity", "entity_id", "layer", "kind", "limit", "offset", "positions"], "required": []},
    "where": {"fields": ["name", "id", "layer", "kind", "limit", "offset"], "required": []},
    "unexecuted": {"fields": ["entity", "entity_id", "limit", "offset"], "required": []},
    "list": {"fields": ["kind", "layer", "limit", "offset"], "required": []},
}

# Short description + a worked example per command, for the Query tab's
# collapsible hint — description text and examples drawn from
# .claude/skills/world/SKILL.md, the canonical write-up of these same
# eight commands.
COMMAND_HELP: dict[str, dict[str, str]] = {
    "who": {
        "description": (
            "Identity card for one entity: observations (role, etc.), fact count, last appearance. "
            "Give Id instead of Name to resolve directly — e.g. after an earlier ambiguous result."
        ),
        "example": 'Name "Юкка Сарасти", Layer "canon" — who is this character, per the canon notes.',
    },
    "facts": {
        "description": (
            "Every quote about an entity, in chapter reading order. --since filters to episode N onward. "
            "Id works instead of Name, same as who."
        ),
        "example": 'Name "Элдрион Касра", Limit 3 — the first 3 recorded facts about him.',
    },
    "search": {
        "description": (
            "Full-text search over all fact quotes (Cyrillic works). Multi-word queries are OR-joined and "
            "ranked by how many words each quote matches."
        ),
        "example": 'Search text "филактерий Саммастер" — every quote mentioning either word.',
    },
    "related": {
        "description": "Relationship edges out of an entity, depth 1 or 2. Locations have none. Id works instead of Name.",
        "example": 'Name "Юкка Сарасти", Depth 1 — who/what is directly connected to him.',
    },
    "threads": {
        "description": "Open questions, mysteries, and plot threads — not scoped to one entity.",
        "example": 'Status "open" — every thread not yet resolved.',
    },
    "timeline": {
        "description": (
            "Events in chapter reading order — episode_order comes from chapters/ folder numbering, "
            "not a calendar. Unfiltered is a wall of archive events; scope it with From/To, or Entity/Entity id "
            "for events a given character was involved in."
        ),
        "example": 'From "03.00", To "03.99" — everything that happened in chapter 3.',
    },
    "where": {
        "description": "Which notes mention an entity most, ranked by mention count. Id works instead of Name.",
        "example": 'Name "Элдрион Касра" — the notes that talk about him most.',
    },
    "unexecuted": {
        "description": "Plan-layer facts with no matching canon-layer fact — plans that were never followed through on.",
        "example": "No fields needed — leave Entity blank to check the whole world.",
    },
    "list": {
        "description": (
            "Every entity, optionally filtered by Kind/Layer — for browsing what exists (every character, "
            "every event…) without already knowing a name. Each row shows an id you can paste into "
            "who/facts/related/where."
        ),
        "example": 'Kind "character" — every character entity, with its id and fact count.',
    },
}


def _dispatch(command: str, conn: sqlite3.Connection, values: dict) -> tuple[object, str]:
    """(raw_result, rendered_markdown) for one command — the exact same
    query.py + render.py calls world_index.cli itself makes."""
    kind = values.get("kind") or None
    layer = values.get("layer") or None
    limit = values.get("limit") or 20
    offset = values.get("offset") or 0
    name = values.get("name") or None
    entity_id = values.get("id")
    if command == "who":
        result = q.who(conn, name, id=entity_id, layer=layer, kind=kind)
        return result, render.render_who(result, name)
    if command == "facts":
        result = q.facts_for(conn, name, id=entity_id, layer=layer, limit=limit, since=values.get("since") or None, kind=kind, offset=offset)
        return result, render.render_facts(result, name, quiet=bool(values.get("quiet")), positions=bool(values.get("positions")))
    if command == "search":
        result = q.search(conn, values["text"], kind=kind, layer=layer, limit=limit, offset=offset)
        return result, render.render_search(result, values["text"], quiet=bool(values.get("quiet")))
    if command == "related":
        result = q.related(conn, name, id=entity_id, depth=values.get("depth") or 1, limit=limit, layer=layer, kind=kind, offset=offset)
        return result, render.render_related(result, name)
    if command == "threads":
        result = q.threads(conn, status=values.get("status") or None, stale_since=values.get("stale_since") or None,
                           limit=limit, offset=offset, include_unverified=bool(values.get("unverified")))
        return result, render.render_threads(result)
    if command == "timeline":
        entity = values.get("entity") or None
        result = q.timeline(conn, from_=values.get("from_") or None, to=values.get("to") or None, entity=entity,
                             entity_id=values.get("entity_id"), limit=limit, layer=layer, kind=kind, offset=offset)
        return result, render.render_timeline(result, entity, positions=bool(values.get("positions")))
    if command == "where":
        result = q.where(conn, name, id=entity_id, limit=limit, layer=layer, kind=kind, offset=offset)
        return result, render.render_where(result, name)
    if command == "unexecuted":
        entity = values.get("entity") or None
        result = q.unexecuted(conn, entity=entity, entity_id=values.get("entity_id"), limit=limit, offset=offset)
        return result, render.render_unexecuted(result, entity)
    if command == "list":
        result = q.list_entities(conn, kind=kind, layer=layer, limit=limit, offset=offset)
        return result, render.render_list(result, kind)
    raise ValueError(f"unknown command: {command!r}")


def run_query_command(db_path: Path, command: str, values: dict, as_json: bool = False) -> str:
    """Opens world.db, runs one command, and returns either its
    rendered Markdown (matching world_index.cli's default output) or
    its raw JSON (matching --json). UI-free, so it's safe to run off the
    event loop via nicegui's run.io_bound."""
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        result, markdown_text = _dispatch(command, conn, values)
    finally:
        conn.close()
    return json.dumps(result, ensure_ascii=False, indent=2) if as_json else markdown_text
