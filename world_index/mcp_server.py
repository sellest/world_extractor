"""
MCP server exposing the world index to Claude, ChatGPT, and other MCP clients.

Each tool is a thin wrapper: resolve the query through world_index.query,
format it through world_index.render — the same rendering the CLI uses, so
a tool result reads exactly like `python -m world_index.cli <cmd>` would.

The two exceptions are lore_search / lore_page, which read the published
Forgotten Realms wiki rather than any world (world_index.lore_wiki). They
take no world= argument, need no database, and their results are not this
campaign's canon — see their docstrings.

Multiple worlds: names and db paths come from the registry
(world_index.worlds — see MCP_README.md for how the dashboard manages
it). Call select_world(name) once at the start of a conversation; every
other tool then runs against that world until select_world is called
again, or pass world=... on any individual call to override it for just
that call. With exactly one world registered (or none, falling back to
WORLD_DB — the pre-multi-world behavior) select_world is optional:
it's chosen automatically.

Each world's database is copied into a read-only in-memory snapshot,
refreshed when the source file changes. No file handle is held between queries,
so rebuilding also works on Windows. Staleness goes to stderr
(the app shows it as a server log); a stale answer is still returned.

Setup: see world_index/MCP_README.md
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
from pathlib import Path

import yaml

from mcp.server.fastmcp import FastMCP

from extraction_pipeline.layers import ALL_LAYERS
from extraction_pipeline.providers import ProviderConfigError

from . import corrections
from . import manage
from . import lore_wiki as lw
from . import note_context as nc
from . import worlds as registry
from . import query as q
from . import render
from . import source_extraction as se
from . import update as world_update
from . import world_types
from .cli import _check_staleness

VALID_LAYERS = set(ALL_LAYERS)

INSTRUCTIONS_PATH = Path(__file__).with_name("instructions.md")
TYPE_GUIDE_PATH = Path(__file__).with_name("entity_type_guide.md")
mcp = FastMCP("world", instructions=INSTRUCTIONS_PATH.read_text(encoding="utf-8"))
_conns: dict[str, sqlite3.Connection] = {}
_generations: dict[str, tuple] = {}
_active_world: str | None = None


def _resolve_worlds() -> dict[str, Path]:
    """name -> db path: the registry, or a single implicit "default" from
    $WORLD_DB when the registry is empty."""
    return registry.available_dbs()


def _connect(name: str | None = None) -> sqlite3.Connection:
    """Opens (or reuses) the read-only connection for `name`, or for the
    already-active world / the sole registered world if `name` is
    omitted. Raises if no world can be resolved unambiguously, or if
    the resolved world's database doesn't exist — both are meant to
    surface as plain tool errors, same as any other bad input here."""
    global _active_world
    worlds = _resolve_worlds()
    if not worlds:
        raise ValueError(registry.NOTHING_REGISTERED)

    if name is None:
        if _active_world is not None:
            name = _active_world
        elif len(worlds) == 1:
            name = next(iter(worlds))
        else:
            raise ValueError(
                "no world selected — call select_world(name) first. "
                f"Available: {', '.join(sorted(worlds))}"
            )
    if name not in worlds:
        raise ValueError(f"unknown world {name!r}; available: {', '.join(sorted(worlds))}")

    path = worlds[name].resolve()
    if not path.is_file():
        raise FileNotFoundError(
            f"no world database at {path} for world {name!r} — run "
            f"`python -m world_index.build` or fix the registry entry"
        )
    stat = path.stat()
    generation = (path, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    if name not in _conns or _generations.get(name) != generation:
        conn = sqlite3.connect(":memory:")
        try:
            source = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
            try:
                source.backup(conn)
            finally:
                source.close()
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only = ON")
            _check_staleness(conn)
        except BaseException:
            conn.close()
            raise
        previous = _conns.get(name)
        _conns[name] = conn
        _generations[name] = generation
        if previous is not None:
            previous.close()

    _active_world = name
    return _conns[name]


def _vault(name: str | None = None) -> Path:
    """The vault root for the world a note-reading tool is about to read.

    Goes through _connect first so the world is resolved and recorded exactly
    as it is for every other tool — the vault has to belong to the same world
    the fact ids were looked up in, or the paths won't match.
    """
    _connect(name)
    return registry.resolve_vault(_active_world)


def _bad_enum(layer: str | None, kind: str | None, world: str | None = None) -> str | None:
    """Layers are fixed, so a bad one is caught before the database is
    opened. Kinds are whatever entity types the world was built with, so
    they are read from its database."""
    if layer and layer not in VALID_LAYERS:
        return f"invalid layer {layer!r}; use one of {sorted(VALID_LAYERS)}"
    if kind:
        kinds = {row[0] for row in _connect(world).execute("SELECT DISTINCT kind FROM entities")}
        if kind not in kinds:
            return f"invalid kind {kind!r}; this world has {sorted(kinds)}"
    return None


@mcp.tool()
def list_worlds() -> str:
    """Names of every registered world, and which one (if any) is
    currently active for this conversation. Call this if you don't already
    know the world name, then select_world(name) — do this first,
    before who/facts/search/etc., whenever more than one world is
    registered."""
    worlds = _resolve_worlds()
    lines = [f"- {name}" + (" (active)" if name == _active_world else "") for name in sorted(worlds)]
    return "\n".join(lines)


@mcp.tool()
def select_world(name: str) -> str:
    """Picks which world the rest of this conversation's queries run
    against by default — call this once at the start of a conversation
    whenever more than one world is registered (see list_worlds).
    Every tool below also takes an optional world= argument that
    overrides this for a single call."""
    try:
        _connect(name)
    except (FileNotFoundError, ValueError) as e:
        return str(e)
    return f"Active world: {name}"


@mcp.tool()
def list_entities(world: str | None = None, kind: str | None = None, layer: str | None = None,
                   limit: int = 100, offset: int = 0, inferred: bool = False) -> str:
    """Enumerates entities — every character, location, faction or event (or
    everything, unfiltered by kind) — for browsing what exists instead of
    already knowing a name to look up. Each line shows [id N] and a fact
    count; pass that id to who/facts/related/where to resolve it directly,
    without needing its exact name.

    Entities nothing was extracted about — named only by a relationship, so
    they carry edges but no facts — are left out; pass inferred=true to
    include them."""
    return _bad_enum(layer, kind, world) or render.render_list(
        q.list_entities(_connect(world), kind=kind, layer=layer, limit=limit, offset=offset,
                        include_inferred=inferred), kind
    )


@mcp.tool()
def who(name: str | None = None, id: int | None = None, world: str | None = None,
        layer: str | None = None, kind: str | None = None, as_json: bool = False) -> str:
    """Identity card for a character/location/faction/event: observations, fact
    count, last appearance. If the name is ambiguous the candidate list comes
    back instead — re-call with id (from that list) to pick one directly, or
    with layer ('canon' = what's true in the world, 'account' = what someone recorded or believes, e.g. player journals)
    and/or kind ('character'/'location'/'faction'/'event') to narrow it.
    Identical observations in one layer are collapsed in Markdown. Pass
    as_json=true for the complete original observation list."""
    error = _bad_enum(layer, kind, world)
    if error:
        return error
    result = q.who(_connect(world), name, id=id, layer=layer, kind=kind)
    return json.dumps(result, ensure_ascii=False, indent=2) if as_json else render.render_who(
        result, name, json_hint="call who with as_json=true"
    )


@mcp.tool()
def facts(name: str | None = None, id: int | None = None, world: str | None = None,
          layer: str | None = None, kind: str | None = None, since: str | None = None, limit: int = 20, offset: int = 0,
          positions: bool = False, quiet: bool = False) -> str:
    """Every verified quote about an entity, in the order it was written —
    chapter order across notes, and within one note the order the quotes
    appear in the document. Quotes are grouped beneath their [[note]] citation;
    a shared layer is in the header, mixed layers are tagged on each quote.
    Pass positions=true for a `chunk:offset` key: within the SAME note a larger
    key means later; across notes compare by chapter instead. You only need
    the key to merge two separate answers into one chronology — a single
    answer is already in order. 'since' is an episode_order string like
    '05.00'. Nothing is paraphrased — report what the quotes say. id works
    instead of name, same as who. Equal quote/layer rows collapse across
    notes with all source links retained; positions=true preserves distinct
    occurrences. quiet=true omits quote text."""
    return _bad_enum(layer, kind, world) or render.render_facts(
        q.facts_for(_connect(world), name, id=id, layer=layer, kind=kind, since=since, limit=limit, offset=offset), name,
        positions=positions, quiet=quiet,
    )


@mcp.tool()
def search(text: str, world: str | None = None, kind: str | None = None, layer: str | None = None,
           limit: int = 20, offset: int = 0, inferred: bool = False) -> str:
    """Full-text search over every fact quote (Cyrillic works), PLUS entities
    whose own name or an alias contains the query — those are listed first,
    separately, because a name is not a citation. The name match is a
    substring, so a partial name finds it ("Лотар" -> "Валасраэ Лотари") and
    so do digits written into an event's name. Bare multi-word queries are
    OR-joined and ranked so quotes matching more of the words come first; a
    partial-match line is tagged ⟨word⟩. Use a "quoted phrase", OR/AND/NOT/
    NEAR, or prefix* for exact FTS control over the quote search (the name
    match ignores that syntax and just looks for the words).

    The name-match block leaves out entities nothing was extracted about —
    named only by a relationship, so they carry edges but no facts. Pass
    inferred=true to include them."""
    return _bad_enum(layer, kind, world) or render.render_search(
        q.search(_connect(world), text, kind=kind, layer=layer, limit=limit, offset=offset,
                 include_inferred=inferred), text
    )


@mcp.tool()
def related(name: str | None = None, id: int | None = None, world: str | None = None, depth: int = 1,
            layer: str | None = None, kind: str | None = None, limit: int = 20, offset: int = 0) -> str:
    """Relationship edges touching an entity (depth 1, or 2 for one extra hop).
    Grouped by note and layer; a uniform layer is stated once in the header.
    Exact duplicates including evidence quote and direction collapse within
    a layer, retaining source links from other notes.
    Locations carry no edges. id works instead of name, same as who."""
    return _bad_enum(layer, kind, world) or render.render_related(
        q.related(_connect(world), name, id=id, depth=depth, layer=layer, kind=kind, limit=limit, offset=offset), name
    )


@mcp.tool()
def timeline(world: str | None = None, from_episode: str | None = None, to_episode: str | None = None,
             entity: str | None = None, entity_id: int | None = None, layer: str | None = None,
             kind: str | None = None, limit: int = 20, offset: int = 0, positions: bool = False) -> str:
    """Events in reading order (NOT a calendar — the notes track no dates).
    Events from numbered chapters come first, tagged with their chapter
    position; events from a note with no chapter numbering are tagged
    [unplaced] and ordered by where in their document they were written.
    Pass positions=true for `chunk:offset` keys, comparable within one note only.
    Scope with from_episode/to_episode (e.g. '03.00'..'03.99' for chapter 3)
    — a range asks about chapter-placed events only — or entity/entity_id
    for events a given character was involved in (entity_id works instead
    of entity)."""
    return _bad_enum(layer, kind, world) or render.render_timeline(
        q.timeline(_connect(world), from_=from_episode, to=to_episode, entity=entity, entity_id=entity_id,
                   layer=layer, kind=kind, limit=limit, offset=offset),
        entity, positions=positions,
    )


@mcp.tool()
def where(name: str | None = None, id: int | None = None, world: str | None = None,
          layer: str | None = None, kind: str | None = None, limit: int = 20, offset: int = 0) -> str:
    """Which notes mention an entity most, by fact count. id works instead of
    name, same as who."""
    return _bad_enum(layer, kind, world) or render.render_where(
        q.where(_connect(world), name, id=id, layer=layer, kind=kind, limit=limit, offset=offset), name
    )


@mcp.tool()
def note_context(fact_ids: list[int], scope: str = "section", window_chars: int = 1200,
                 world: str | None = None) -> str:
    """The part of the source note each fact's quote was extracted from, with
    the chain of headings it sits under. Pass the `#fN` ids printed after
    quotes by facts/search — up to 20 at once, and batching them is the point.

    Call this when a quote is accurate as text but you cannot tell what kind of
    text it is. The heading path alone usually settles it: a quote under
    "Потенциальные сценарии" is a scenario someone planned, not something that
    happened, and nothing in the quote itself says so. The returned text will
    also show the few lines around it — whether the stabbing was real or an
    illusion someone cast.

    `scope="window"` returns a bounded excerpt instead of the enclosing
    section; it is also used automatically when a section is too long or the
    note has no headings at all (a journal written as continuous prose), and
    `mode` in the output always says which you got.

    Read the returned text as the note's own words. It is not summarised or
    filtered, and where a quote occurs more than once every occurrence comes
    back — none of them chosen over the others. Try `neighbors` first when all
    you need is what was recorded either side of a fact: it costs far less and
    touches no files."""
    if scope not in ("section", "window"):
        return f"invalid scope {scope!r}; use 'section' or 'window'"
    try:
        conn, vault = _connect(world), _vault(world)
    except (registry.WorldLookupError, FileNotFoundError, ValueError) as e:
        return str(e)
    try:
        result = nc.gather(conn, vault, fact_ids, scope=scope, window_chars=window_chars)
    except ValueError as e:
        return str(e)
    return render.render_note_context(result)


@mcp.tool()
def read_note(path: str, offset: int = 0, limit: int = 8000, world: str | None = None) -> str:
    """A whole note, paged, as it is written in the vault. `path` is the note
    path printed inside a [[link]] by any other tool.

    For reading a document end to end — a status note or a chapter plan before
    a session — rather than a quote at a time. When you only need the context
    around one fact, note_context is far cheaper. The footer gives the offset
    to pass for the next page."""
    try:
        vault = _vault(world)
    except (registry.WorldLookupError, FileNotFoundError, ValueError) as e:
        return str(e)
    try:
        source = se.load_note(vault, path)
    except se.SourceError as e:
        return f"{e.code}: {path}" + (f" — tried {e.detail}" if e.detail else "")
    return render.render_read_note(se.read_note(source, offset=offset, limit=limit))


@mcp.tool()
def neighbors(fact_id: int, n: int = 3, world: str | None = None, positions: bool = False) -> str:
    """The facts extracted just before and just after one fact, from the same
    note, in the order they were written. `fact_id` is the `#fN` printed after
    a quote by facts/search.

    Use this when a quote is accurate as text but you cannot tell what kind of
    text it is — whether an event was played or merely planned, whether it
    happened or was an illusion someone saw. The neighbouring facts usually
    settle it, and this costs a fraction of reading the note. When they don't,
    note_context returns the actual paragraph. Exact entity/kind/quote/layer
    duplicates collapse, always retaining the requested fact's id. Pass
    positions=true to preserve distinct occurrences with chunk:offset keys
    for merging separate answers."""
    return render.render_neighbors(q.neighbors(_connect(world), fact_id, n=n), positions=positions)


@mcp.tool()
def lore_search(query: str, limit: int = 8, offset: int = 0) -> str:
    """Searches the Forgotten Realms wiki — the PUBLISHED setting, not this
    campaign. Returns matching article titles, each with its opening sentence
    so you can tell which one you want before opening it.

    This is the wrong tool for anything about the campaign: what the party did,
    what a GM note says, what a player wrote down. Use search/who/facts for
    that. Reach for this one when the question is about canon Faerûn — who the
    Zhentarim are, where Darkhold is, what a beholder can do — or when a name
    in the notes is clearly lifted from published lore and you want the
    background the notes assume the reader already has.

    Published lore is NOT this world's canon. A campaign freely contradicts
    the books, and where the two disagree the notes win. Say which source an
    answer came from, and never merge a wiki claim into a list of extracted
    facts as though it were one."""
    try:
        return render.render_lore_search(lw.search(query, limit=limit, offset=offset))
    except (lw.WikiError, ValueError) as e:
        return str(e)


@mcp.tool()
def lore_page(title: str, offset: int = 0, limit: int = lw.MAX_PAGE_CHARS) -> str:
    """One Forgotten Realms wiki article: its infobox as fields, then the prose,
    paged. `title` is a title or the pageid printed by lore_search.

    Citations, navigation and image markup are stripped, so what comes back is
    the article's own text — roughly 40% shorter than the source. Long articles
    are paged: the footer gives the offset for the next call. Redirects are
    followed and reported. The url is included because the wiki is CC BY-SA and
    an answer drawing on it should say where it came from.

    Same caution as lore_search: this is the published setting, and the
    campaign's notes override it wherever they disagree."""
    try:
        return render.render_lore_page(lw.page(title, offset=offset, limit=limit))
    except (lw.WikiError, ValueError) as e:
        return str(e)


@mcp.tool()
def unexecuted(world: str | None = None, entity: str | None = None, entity_id: int | None = None,
               limit: int = 20, offset: int = 0) -> str:
    """Plan-layer facts with no matching canon fact. Empty in this corpus (no
    plan-layer data)."""
    return render.render_unexecuted(
        q.unexecuted(_connect(world), entity=entity, entity_id=entity_id, limit=limit, offset=offset), entity
    )


# ---------------- corrections: the only tools that write ----------------
#
# Each one saves a correction to corrections.json next to the world's
# world.db and applies it to world.db at once. Every rebuild applies the file
# again, so a correction outlives re-extraction (world_index.corrections).


def _db_path(world: str | None) -> tuple[sqlite3.Connection, Path]:
    conn = _connect(world)
    return conn, _resolve_worlds()[_active_world].resolve()


def _entity_target(conn: sqlite3.Connection, name: str | None, id: int | None, kind: str | None) -> dict | str:
    """The correction target for one entity, or text saying why there isn't
    exactly one."""
    try:
        return corrections.resolve_entity(conn, name, id, kind)
    except corrections.AmbiguousEntity as e:
        return render.render_who(q._ambiguous(conn, e.candidates), name) + \
            "\n\nAmbiguous: call again with id (or kind) to pick one."
    except ValueError as e:
        return str(e)


def _record(world: str | None, correction: dict) -> str:
    try:
        status = corrections.record(_db_path(world)[1], correction)
    except ValueError as e:
        return f"not saved: {e}"
    return f"saved correction #{status['id']}: {status['summary']}"


def _record_for_entity(world, name, id, kind, correction: dict) -> str:
    conn, _ = _db_path(world)
    if kind and (error := _bad_enum(None, kind, world)):
        return error
    target = _entity_target(conn, name, id, kind)
    if isinstance(target, str):
        return target
    return _record(world, {**correction, "entity": target})


@mcp.tool()
def delete_fact(fact_id: int, world: str | None = None) -> str:
    """Correction: remove a wrong fact (the #f id shown next to it). Only
    when the user says the fact is wrong — never on your own judgement. The
    fact stays removed after re-extraction as long as the same quote comes
    back."""
    conn, _ = _db_path(world)
    try:
        target = corrections.fact_target(conn, fact_id)
    except ValueError as e:
        return str(e)
    return _record(world, {"op": "delete_fact", "fact": target})


@mcp.tool()
def add_fact(text: str, name: str | None = None, id: int | None = None, kind: str | None = None,
             layer: str = "canon", world: str | None = None) -> str:
    """Correction: record something the user states about an entity that the
    notes don't say. It is stored as the user's own words, never as a quote
    from a note."""
    return _record_for_entity(world, name, id, kind, {"op": "add_fact", "text": text, "layer": layer})


@mcp.tool()
def set_field(field: str, value: str | None, name: str | None = None, id: int | None = None,
              kind: str | None = None, world: str | None = None) -> str:
    """Correction: replace every value of one observation field (role, type,
    leader, ...) with `value`; an empty value clears the field."""
    return _record_for_entity(world, name, id, kind, {"op": "set_field", "field": field, "value": value})


@mcp.tool()
def rename_entity(new_name: str, name: str | None = None, id: int | None = None, kind: str | None = None,
                  world: str | None = None) -> str:
    """Correction: change the name an entity is shown under. Its old names
    still find it. If another entity of the same kind already has that name,
    the two become one."""
    return _record_for_entity(world, name, id, kind, {"op": "rename", "name": new_name})


@mcp.tool()
def change_kind(new_kind: str, name: str | None = None, id: int | None = None, kind: str | None = None,
                world: str | None = None) -> str:
    """Correction: the entity is of another kind (e.g. a faction extracted as
    a character). If an entity of that kind with the same name exists, the
    two become one."""
    return _record_for_entity(world, name, id, kind, {"op": "set_kind", "kind": new_kind})


@mcp.tool()
def delete_entity(name: str | None = None, id: int | None = None, kind: str | None = None,
                  world: str | None = None) -> str:
    """Correction: remove an entity that isn't real (an extraction mistake),
    with its facts and relations. Confirm with the user first."""
    return _record_for_entity(world, name, id, kind, {"op": "delete_entity"})


@mcp.tool()
def list_corrections(world: str | None = None) -> str:
    """Every saved correction and whether it still applies. 'orphaned' means
    re-extraction changed the notes' data so the correction no longer matches
    anything: tell the user, who can make it again or undo it."""
    conn, path = _db_path(world)
    rows = corrections.statuses(conn, path)
    if not rows:
        return "no corrections"
    return "\n".join(
        f"- #{r['id']} [{r['status']}] {r['summary']}" + (f" — {r['problem']}" if r["problem"] else "")
        for r in rows)


@mcp.tool()
def undo_correction(correction_id: int, world: str | None = None) -> str:
    """Remove a saved correction. world.db keeps what it changed until the
    next rebuild."""
    try:
        removed = corrections.remove(_db_path(world)[1], correction_id)
    except ValueError as e:
        return str(e)
    return f"removed correction #{removed['id']}: {removed['summary']} (takes effect at the next rebuild)"


# ---------------- Entity types ----------------
# What a world extracts. Changing them changes what the next update pays for;
# entity_type_guide.md is the procedure, and type_guide() hands it to the agent.


def _type_world(world: str | None) -> str:
    """The world a type tool acts on. Unlike the query tools it needs no
    built database: a new world can get its types before its first update."""
    global _active_world
    names = sorted(registry.load_registry())
    name = world or _active_world or (names[0] if len(names) == 1 else None)
    if name is None:
        raise ValueError(f"no world selected — call select_world(name) first. Available: {', '.join(names)}")
    if name not in names:
        raise ValueError(f"unknown world {name!r}; available: {', '.join(names) or 'none'}")
    _active_world = name
    return name


def _type_change(action, *args, **kwargs) -> str | None:
    try:
        action(*args, **kwargs)
    except ValueError as e:
        return f"not saved: {e}"
    return None


@mcp.tool()
def type_guide() -> str:
    """How to design a new entity type with the user, step by step. Read it
    before adding or changing a type, and follow it."""
    return TYPE_GUIDE_PATH.read_text(encoding="utf-8")


@mcp.tool()
def list_types(world: str | None = None) -> str:
    """The world's entity types as YAML: each type's label, what counts as
    one, its fields and the types they link to. `enabled: false` marks a
    type that is switched off."""
    return world_types.details(_type_world(world))


@mcp.tool()
def preview_type(label: str | None = None, describe: str | None = None, named: bool | None = None,
                 fields: list[dict] | None = None, type_name: str | None = None,
                 world: str | None = None) -> str:
    """Checks a new type (or, with type_name, a change to one) without
    saving it, and returns its YAML entry and the prompt the model would
    get. `fields`: [{label, type: text|list|enum, values, describe, required,
    link: [type names], edge}]. Free."""
    name = _type_world(world)
    try:
        shown = world_types.preview(name, manage.default_settings().prompts_dir, type_name, label=label,
                                    describe=describe, named=named, fields=fields)
    except ValueError as e:
        return f"not valid: {e}"
    entry = yaml.safe_dump({shown["name"]: shown["spec"]}, sort_keys=False, allow_unicode=True)
    return f"{entry}\n--- prompt ---\n{shown['prompt']}"


@mcp.tool()
def add_type(label: str, describe: str, named: bool = True, fields: list[dict] | None = None,
             world: str | None = None) -> str:
    """Saves a new entity type, after the user agreed to what preview_type
    showed. Free by itself; the next update extracts it from every chosen
    note (paid). Fields as in preview_type."""
    name = _type_world(world)
    try:
        type_name = world_types.add_type(name, label, describe, named, fields)
    except ValueError as e:
        return f"not saved: {e}"
    return f"saved type {type_name!r}; the next update extracts it from every chosen note (paid)"


@mcp.tool()
def update_type(type_name: str, label: str | None = None, describe: str | None = None, named: bool | None = None,
                fields: list[dict] | None = None, world: str | None = None) -> str:
    """Changes a type added for this world; what is not given stays.
    `fields` replaces all its fields. The next update (or trial) extracts
    this type again. Default types can only be switched off or on."""
    name = _type_world(world)
    return _type_change(world_types.change_type, name, type_name, label=label, describe=describe, named=named,
                        fields=fields) or f"changed {type_name!r}; the next update extracts it again (paid)"


@mcp.tool()
def set_type_enabled(type_name: str, enabled: bool, world: str | None = None) -> str:
    """Switches a type off (free: left out of the next build) or on (the next
    update extracts it from every chosen note, paid)."""
    name = _type_world(world)
    return _type_change(world_types.set_enabled, name, type_name, enabled) or (
        f"switched {type_name!r} {'on' if enabled else 'off'}")


@mcp.tool()
def remove_type(type_name: str, world: str | None = None) -> str:
    """Deletes a type added for this world. Confirm with the user first."""
    name = _type_world(world)
    return _type_change(world_types.remove_type, name, type_name) or f"removed {type_name!r}"


@mcp.tool()
def estimate_type(type_name: str, world: str | None = None) -> str:
    """How much extracting this type from every chosen note would send to the
    model on the next update. Reads files only; no model call."""
    name = _type_world(world)
    try:
        return manage.plan_text(world_update.estimate(name, manage.default_settings(), schemas=[type_name]))
    except ValueError as e:
        return str(e)


@mcp.tool()
def try_type(type_name: str, notes: list[str], world: str | None = None) -> str:
    """PAID: extracts one saved type from 1-3 notes (paths as in `[[...]]`
    links, relative to the notes folder) and shows what it found. Only after
    the user agreed to this call and these notes. Results are cached: if the
    type is not changed afterwards, the next update reuses them."""
    name = _type_world(world)
    try:
        return world_types.trial_text(world_types.try_type(name, type_name, notes, manage.default_settings()))
    except (ValueError, ProviderConfigError) as e:
        return str(e)


def main() -> None:
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    mcp.run()


if __name__ == "__main__":
    main()
