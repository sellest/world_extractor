"""
The `world` CLI's management commands: everything the dashboard does to a
world, for agents and scripts. The dashboard calls the same functions.

    key --provider P            save an API key, read from stdin or a hidden prompt (never an argument)
    model [--provider P --model M]  the model every extraction uses; --list asks the provider (free)
    check                       is everything set up: key, model, worlds, chat apps
    worlds                      list registered worlds
    create NAME --notes --out   register a world
    edit NAME [--notes] [--out] point a world at other folders (its results move along)
    notes                       which notes the world reads; --include/--exclude PATH, --layer PATH=LAYER
    update                      extract → merge → group names → combine → build
    update --estimate           what update would extract, with no model call
    types                       the world's entity types
    types --init                copy the default types into the world, to edit
    types --disable/--enable T  switch a type off or on (on = extracted on the next update)
    types --add LABEL ...       add a type of the world's own; --change T changes it, --remove T takes it out
    types --show T              a type as saved, and the prompt the model gets for it
    types --estimate T          what extracting a type from every chosen note would send (no model call)
    types --try T --note PATH   extract a type from 1-3 notes to see what it finds (paid)
    fix ...                     manual corrections (see world_index.corrections)
    connect                     add the world server to Claude Desktop / ChatGPT

Paid commands: `update` without --estimate calls the configured models.
"""
from __future__ import annotations

import argparse
import shutil
import sqlite3
import sys
from pathlib import Path

import yaml

from extraction_pipeline import entity_types
from extraction_pipeline.config import default_config_path, ensure_local_config, load_settings
from extraction_pipeline.layers import CANON, EXTRACTABLE_LAYERS
from extraction_pipeline import api_keys
from extraction_pipeline.providers import PROVIDERS, ProviderConfigError, list_models

from . import corrections, notes_selection, query, render, update as world_update, world_types, worlds

REPO_ROOT = Path(__file__).resolve().parents[1]
COMMANDS = ("key", "model", "check", "worlds", "create", "edit", "notes", "update", "types", "fix", "connect")
CHARS_PER_TOKEN = 3.5


def add_parsers(sub, common_sub: argparse.ArgumentParser) -> None:
    p = sub.add_parser("key", help="save an API key on this computer (read from stdin or a hidden prompt)")
    p.add_argument("--provider", choices=tuple(PROVIDERS), help="anthropic (Claude) or openai (ChatGPT)")
    p.add_argument("--name", default="personal", help="what to call this key (several can be saved)")
    p.add_argument("--list", action="store_true", help="only list the saved keys' names, never the keys")
    p.add_argument("--test", action="store_true",
                   help="only check that the key in use works, by listing its models (free)")

    p = sub.add_parser("model", help="the provider and model every extraction uses")
    p.add_argument("--provider", choices=tuple(PROVIDERS))
    p.add_argument("--model", help="a model id, as --list prints them")
    p.add_argument("--list", action="store_true", help="the models the key in use can reach (free call)")

    sub.add_parser("check", help="is everything set up: key, model, worlds, chat apps (no model call)")

    sub.add_parser("worlds", help="list registered worlds")

    p = sub.add_parser("create", help="register a world: its notes folder and the folder its data goes in")
    p.add_argument("name")
    p.add_argument("--notes", type=Path, required=True, help="the folder of notes (the vault)")
    p.add_argument("--out", type=Path, required=True, help="where the world's data and world.db go")
    p.add_argument("--source", action="append", default=[], metavar="DIR[=LAYER]",
                   help="another result/ folder to build from, e.g. a player journal's (repeatable)")
    p.add_argument("--replace", action="store_true", help="overwrite a world of the same name")

    p = sub.add_parser("edit", help="point a world at another notes folder or results folder")
    p.add_argument("name")
    p.add_argument("--notes", type=Path, help="the new notes folder")
    p.add_argument("--out", type=Path, help="the new folder for the world's results; what is in the old one moves there")
    p.add_argument("--no-move", dest="move", action="store_false",
                   help="don't move the old results: the next update starts from nothing (and pays for it)")

    p = sub.add_parser("connect", help="add the world server to Claude Desktop (or ChatGPT) — restart it after")
    p.add_argument("--client", choices=("claude", "chatgpt"), default="claude")
    p.add_argument("--check", action="store_true",
                   help="only say, for each app, whether the world server is missing, outdated or ok")

    p = sub.add_parser("notes", parents=[common_sub],
                       help="which notes the world reads, and what each folder's notes are (remembered)")
    p.add_argument("--include", action="append", default=[], metavar="PATH",
                   help="read this folder or note, with everything in it (repeatable)")
    p.add_argument("--exclude", action="append", default=[], metavar="PATH",
                   help="leave this folder or note out of the world (repeatable)")
    p.add_argument("--layer", action="append", default=[], metavar="PATH=LAYER",
                   help=f"what a folder's notes are: {', '.join(EXTRACTABLE_LAYERS)} (repeatable)")
    p.add_argument("--files", action="store_true", help="list every note, not only folders")
    p.add_argument("--config", type=Path, default=None, help="settings file; default: the dashboard's")

    p = sub.add_parser("update", parents=[common_sub],
                       help="extract new or changed notes and rebuild the world (calls paid models)")
    p.add_argument("--only", action="append", default=[], metavar="FOLDER",
                   help="only notes in this vault folder (repeatable); default: the notes chosen with `notes`")
    p.add_argument("--layer", choices=EXTRACTABLE_LAYERS, default=None,
                   help="what these notes are (default canon); with --only or --layer, the remembered note "
                        "choice is not used and other notes stay as they are")
    p.add_argument("--schema", action="append", help="entity types to extract (repeatable); default: all")
    p.add_argument("--estimate", action="store_true", help="only report what would be extracted; no model calls")
    p.add_argument("--config", type=Path, default=None, help="settings file; default: the dashboard's")
    p.add_argument("--status-file", type=Path, help="write live extraction progress here (for the dashboard)")
    p.add_argument("--stop-file", type=Path, help="stop before the next step once this file exists")

    p = sub.add_parser("types", parents=[common_sub], help="the world's entity types")
    p.add_argument("--init", action="store_true",
                   help="copy the default types into the world's folder so they can be edited")
    change = p.add_mutually_exclusive_group()
    change.add_argument("--disable", metavar="TYPE", help="stop extracting a type and leave it out of the database")
    change.add_argument("--enable", metavar="TYPE",
                        help="switch a type back on: the next update extracts it from every note (paid)")
    change.add_argument("--remove", metavar="TYPE", help="remove a type added with --add")
    change.add_argument("--add", metavar="LABEL", help="add a type, e.g. --add Храмы --describe '...'")
    change.add_argument("--change", metavar="TYPE",
                        help="change a type added for this world: the flags given replace what it has "
                             "(the next update extracts it again, paid)")
    change.add_argument("--show", metavar="TYPE", help="a type as saved, and the prompt the model gets for it")
    change.add_argument("--estimate", metavar="TYPE",
                        help="what extracting this type from every chosen note would send; no model call")
    change.add_argument("--try", dest="try_type", metavar="TYPE",
                        help="extract this type from the --note notes and print what it finds (paid)")
    p.add_argument("--label", help="with --change: a new display name")
    p.add_argument("--describe", help="with --add/--change: what counts as one of this type")
    p.add_argument("--occurrence", action="store_true",
                   help="with --add/--change: each one is a separate occurrence (like events), not a named thing")
    p.add_argument("--field", action="append", default=[], metavar="LABEL[:text|list|enum[:A,B]][>TYPE,TYPE]",
                   help="with --add/--change: an extra field (repeatable), e.g. --field Статус:enum:цел,разрушен; "
                        "`>characters` makes its value a link to characters")
    p.add_argument("--fields-file", type=Path,
                   help="with --add/--change: the fields as a YAML list of {name or label, type, values, "
                        "required, link, edge, describe}")
    p.add_argument("--note", action="append", default=[], metavar="PATH",
                   help=f"with --try: a note to try the type on (up to {world_types.MAX_TRY_NOTES})")
    p.add_argument("--config", type=Path, default=None, help="settings file; default: the dashboard's")

    p = sub.add_parser("fix", parents=[common_sub], help="manual corrections that survive a rebuild")
    fix = p.add_subparsers(dest="fix_command", required=True)
    fix.add_parser("list", parents=[common_sub], help="every correction and whether it still applies")
    f = fix.add_parser("undo", parents=[common_sub], help="remove a correction (world.db keeps it until rebuilt)")
    f.add_argument("correction_id", type=int)
    f = fix.add_parser("delete-fact", parents=[common_sub], help="remove a wrong fact")
    f.add_argument("fact_id", type=int, help="as printed after a quote: #fN")
    for command, help_text, positional in (
        ("add-fact", "record something the notes don't say", ("text",)),
        ("set-field", "replace an observation such as role", ("field", "value")),
        ("rename", "change the name an entity is shown under", ("new_name",)),
        ("change-kind", "make the entity another kind", ("new_kind",)),
        ("delete-entity", "remove an entity that isn't real, with its facts", ()),
    ):
        f = fix.add_parser(command, parents=[common_sub], help=help_text)
        for name in positional:
            f.add_argument(name)
        f.add_argument("--name", help="the entity's name (any alias)")
        f.add_argument("--id", type=int, help="the entity's id, as printed by `list` or an ambiguous answer")
        f.add_argument("--kind", help="narrow --name to one kind")
        if command == "add-fact":
            f.add_argument("--layer", choices=EXTRACTABLE_LAYERS, default=CANON)


def _fail(message: str, code: int = 1) -> int:
    print(f"error: {message}", file=sys.stderr)
    return code


def _world_name(args) -> str:
    name = getattr(args, "world", None)
    if name:
        return name
    registered = worlds.load_registry()
    if len(registered) == 1:
        return next(iter(registered))
    raise ValueError("name a world with --world: " + (", ".join(sorted(registered)) or "none registered"))


def default_settings():
    """The dashboard's settings, for callers without command-line flags."""
    return _settings()


def _settings(args=None):
    config = getattr(args, "config", None) or default_config_path()
    # The world's own folders replace these; load_settings needs something there.
    settings = load_settings(config, vault_path=Path("."), output_path=Path("."))
    if not settings.prompts_dir.is_absolute():
        # An MCP client may start the server in another folder.
        settings = settings.model_copy(update={"prompts_dir": REPO_ROOT / settings.prompts_dir})
    return settings


def world_overview(name: str) -> dict:
    """What a person wants to see about a world at a glance: where it lives,
    whether it is built, how its last update ended, its size, and how many
    corrections no longer match anything. File reads only."""
    entry = worlds.load_registry()[name]
    paths = worlds.entry_paths(entry)
    if paths is None:
        return {"name": name, "notes": None, "data": None, "db": str(entry), "built": Path(entry).is_file()}
    state = world_update.load_state(paths)
    overview = {
        "name": name, "notes": str(paths.vault), "data": str(paths.out), "db": str(paths.db),
        "built": paths.db.is_file(), "last_completed": state.get("last_completed"),
        "last_status": state.get("status"), "last_error": state.get("error"),
        "sources": [(str(p), layer) for p, layer in worlds.entry_sources(entry)[1:]],
        "entities": None, "facts": None, "corrections": 0, "orphaned": [],
    }
    if overview["built"]:
        conn = sqlite3.connect(f"{paths.db.as_uri()}?mode=ro", uri=True)
        try:
            overview["entities"] = conn.execute("SELECT COUNT(*) FROM entities WHERE inferred = 0").fetchone()[0]
            overview["facts"] = conn.execute("SELECT COUNT(*) FROM facts").fetchone()[0]
            rows = corrections.statuses(conn, paths.db)
        except sqlite3.Error as e:  # built by an older version: the next update rebuilds it
            overview["db_error"] = str(e)
            return overview
        finally:
            conn.close()
        overview["corrections"] = len(rows)
        overview["orphaned"] = [r for r in rows if r["status"] == "orphaned"]
    return overview


def create_world(name: str, notes: Path, out: Path, sources: list[dict] | None = None,
                 replace: bool = False) -> None:
    """Registers a world, or raises ValueError saying what is wrong."""
    name = name.strip()
    if not name:
        raise ValueError("give the world a name")
    if name in worlds.load_registry() and not replace:
        raise ValueError(f"a world called {name!r} exists; pass --replace to overwrite it")
    if not Path(notes).is_dir():
        raise ValueError(f"no notes folder at {notes}")
    for source in sources or []:
        if source.get("layer", CANON) not in EXTRACTABLE_LAYERS:
            raise ValueError(f"unknown layer {source['layer']!r} for {source['path']}")
    Path(out).mkdir(parents=True, exist_ok=True)
    worlds.add_world(name, Path(notes).resolve(), Path(out).resolve(), sources)


def _has_results(out: Path) -> bool:
    return (out / "process").is_dir() or (out / "world.db").is_file()


EDIT_EVENTS = {
    "reused": "using the results already in the new folder",
    "moved": "moved the results to the new folder",
    "left": "left the old results where they were: the next update extracts every note again",
    "notes": "notes are now read from the new folder",
}


def edit_world(name: str, notes: Path | None = None, out: Path | None = None, move: bool = True) -> list[str]:
    """Points a world at another notes folder and/or results folder, keeping
    everything else it remembers. The results folder holds the extraction
    cache, so a world pointed at an empty one would pay to extract every
    note again: by default its old results move to the new folder. A new
    folder that already holds results (moved by hand) is just used.
    Returns what happened, as EDIT_EVENTS keys."""
    entry = worlds.load_registry().get(name)
    if entry is None:
        raise ValueError(f"unknown world {name!r}")
    paths = worlds.entry_paths(entry)
    if paths is None:
        raise ValueError(f"world {name!r} has only a database path; register it again with `create --replace`")
    new_notes = Path(notes).resolve() if notes else paths.vault
    new_out = Path(out).resolve() if out else paths.out
    if not new_notes.is_dir():
        raise ValueError(f"no notes folder at {new_notes}")
    done = []
    if new_out != paths.out.resolve():
        if new_out.is_relative_to(paths.out.resolve()):
            raise ValueError("the new results folder can't be inside the old one")
        if _has_results(new_out):
            done.append("reused")
        elif move and _has_results(paths.out):
            if new_out.is_dir() and any(new_out.iterdir()):
                raise ValueError(f"{new_out} is not empty; choose an empty folder or move the results yourself")
            new_out.mkdir(parents=True, exist_ok=True)
            for child in list(paths.out.iterdir()):
                shutil.move(str(child), str(new_out / child.name))
            done.append("moved")
        else:
            new_out.mkdir(parents=True, exist_ok=True)
            if _has_results(paths.out):
                done.append("left")
    if new_notes != paths.vault.resolve():
        done.append("notes")
    sources = (entry.get("sources") or []) if isinstance(entry, dict) else []
    worlds.add_world(name, new_notes, new_out, sources)
    return done


def connect(client: str = "claude", config_path: Path | None = None) -> Path:
    """Adds the world MCP server — one for every registered world — to the
    desktop app's config, keeping a .bak of the old one. Returns the config
    file written. The app must be restarted to pick it up."""
    from extraction_pipeline.control import mcp_setup

    if client not in mcp_setup.CLIENTS:
        raise ValueError(f"unknown client {client!r}; use one of {', '.join(mcp_setup.CLIENTS)}")
    path = config_path or mcp_setup.default_config_path(client)
    mcp_setup.install(path, mcp_setup.build_world_server_entry(None), client)
    return path


def is_connected(client: str = "claude", config_path: Path | None = None) -> bool:
    return connection_status(client, config_path) != "missing"


def connection_status(client: str = "claude", config_path: Path | None = None) -> str:
    """"missing" (the app has no world server), "outdated" (it starts the
    server from another install or Python, e.g. after the project moved:
    connect again), or "ok". Raises ValueError if the app's config can't be
    read."""
    from extraction_pipeline.control import mcp_setup

    if client not in mcp_setup.CLIENTS:
        raise ValueError(f"unknown client {client!r}; use one of {', '.join(mcp_setup.CLIENTS)}")
    path = config_path or mcp_setup.default_config_path(client)
    try:
        status = mcp_setup.describe_status(path, mcp_setup.build_world_server_entry(None), client)
    except (ValueError, OSError) as e:  # a hand-edited config with a typo, or unreadable
        raise ValueError(f"can't read {path}: {e}") from e
    if not status["world_present"]:
        return "missing"
    return "ok" if status["up_to_date"] else "outdated"


def _read_secret(prompt: str) -> str:
    """A key from piped stdin, or typed without echo. Never from argv: an
    argument lands in shell history and process listings."""
    if not sys.stdin.isatty():
        return sys.stdin.readline().strip()
    import getpass
    return getpass.getpass(prompt).strip()


def cmd_key(args) -> int:
    provider = args.provider or _settings().provider
    if args.list:
        names = api_keys.key_names(provider)
        source = api_keys.key_source(provider)
        print(f"{PROVIDERS[provider]} keys: {', '.join(names) or 'none saved'}"
              + (f"; in use: {source}" if source else ""))
        return 0
    if args.test:
        key = api_keys.key_for(provider)
        if not key:
            raise ValueError(f"no {PROVIDERS[provider]} key; save one with `key --provider {provider}`")
        models = list_models(provider, key)
        print(f"the {PROVIDERS[provider]} key works: it reaches {len(models)} models")
        return 0
    if not args.provider:
        raise ValueError("name the provider: --provider anthropic (Claude) or --provider openai (ChatGPT)")
    key = _read_secret(f"Paste the {PROVIDERS[provider]} API key (it is not shown): ")
    if not key:
        raise ValueError("no key given")
    api_keys.save_key(provider, args.name, key)
    print(f"saved the {PROVIDERS[provider]} key as {args.name!r} in {api_keys.keys_path()} and made it the one in use")
    return 0


def cmd_model(args) -> int:
    from extraction_pipeline.control import model_setup

    settings = _settings()
    provider = args.provider or settings.provider
    if args.list:
        key = api_keys.key_for(provider)
        if not key:
            raise ValueError(f"no {PROVIDERS[provider]} key; save one with `key --provider {provider}`")
        print("\n".join(list_models(provider, key)))
        return 0
    if args.model:
        model_setup.save_model_choice(ensure_local_config(), args.model, provider)
        print(f"every extraction now uses {provider}/{args.model}. Notes already extracted with another model "
              "are extracted again on the next update (paid).")
        return 0
    if args.provider:
        raise ValueError("give --model too (see --list)")
    print(f"{settings.provider}/{settings.model}")
    return 0


def setup_status() -> list[tuple[bool, str]]:
    """(ok, line) for everything a working setup needs. File reads only:
    no model call and no network."""
    from extraction_pipeline.control import mcp_setup

    settings = _settings()
    rows = [(True, f"settings: {default_config_path()}")]
    rows.append((bool(settings.model), f"model: {settings.provider}/{settings.model or '(none)'}"))
    source = api_keys.key_source(settings.provider)
    rows.append((source is not None, f"{PROVIDERS.get(settings.provider, settings.provider)} key: "
                 + (f"{source} (test it with `key --test`)" if source else
                    f"none — save one with `key --provider {settings.provider}`")))
    registered = worlds.load_registry()
    rows.append((bool(registered), f"worlds: {', '.join(sorted(registered)) or 'none — add one with `create`'}"))
    for name in sorted(registered):
        paths = worlds.entry_paths(registered[name])
        if paths is None:
            rows.append((Path(registered[name]).is_file(), f"  {name}: database only, {registered[name]}"))
            continue
        problems = [f"no notes folder {paths.vault}"] if not paths.vault.is_dir() else []
        state = world_update.load_state(paths).get("status") or "never updated"
        built = "built" if paths.db.is_file() else "not built yet (`update`)"
        rows.append((not problems, f"  {name}: {'; '.join(problems) or built}, last update: {state}"))
    connected = []
    for client, label in mcp_setup.CLIENTS.items():
        try:
            state = connection_status(client)
        except ValueError as e:
            state = str(e)
        connected.append(state == "ok")
        hint = f" — run `connect --client {client}` again" if state == "outdated" else ""
        rows.append((state in ("ok", "missing"), f"{label}: {state}{hint}"))
    rows.append((any(connected), "a chat app is connected" if any(connected) else
                 "no chat app connected — `connect --client claude` (or chatgpt)"))
    return rows


def cmd_check(args) -> int:
    rows = setup_status()
    for ok, line in rows:
        print(f"[{'ok' if ok else '!!'}] {line}")
    return 0 if all(ok for ok, _ in rows) else 1


def cmd_worlds(args) -> int:
    registered = worlds.load_registry()
    if not registered:
        print("no worlds registered — add one with `create`")
        return 0
    for name in sorted(registered):
        o = world_overview(name)
        if o["notes"] is None:
            print(f"- {name}: database {o['db']} (no notes folder recorded)")
            continue
        built = ("not built yet" if not o["built"] else f"database unreadable ({o['db_error']})" if o.get("db_error")
                 else f"built: {o['entities']} entities, {o['facts']} facts")
        last = f", last update {o['last_completed']}" if o["last_completed"] else ""
        pending = f", last run {o['last_status']}: {o['last_error']}" if o["last_status"] in (
            "failed", "stopped", "running") else ""
        orphaned = f", {len(o['orphaned'])} corrections no longer match" if o["orphaned"] else ""
        print(f"- {name}: notes {o['notes']}, data {o['data']} — {built}{last}{pending}{orphaned}")
    return 0


def cmd_create(args) -> int:
    sources = []
    for raw in args.source:
        path, _, layer = raw.rpartition("=")
        if not path:
            path, layer = raw, CANON
        sources.append({"path": Path(path), "layer": layer})
    create_world(args.name, args.notes, args.out, sources, replace=args.replace)
    print(f"registered {args.name!r}: notes {args.notes.resolve()}, data {args.out.resolve()}")
    return 0


def cmd_edit(args) -> int:
    if args.notes is None and args.out is None:
        return _fail("give --notes and/or --out")
    events = edit_world(args.name, args.notes, args.out, move=args.move)
    print(f"{args.name}: " + ("; ".join(EDIT_EVENTS[e] for e in events) or "nothing changed"))
    return 0


def cmd_connect(args) -> int:
    from extraction_pipeline.control import mcp_setup

    if args.check:
        for client, label in mcp_setup.CLIENTS.items():
            try:
                state = connection_status(client)
            except ValueError as e:
                state = str(e)
            print(f"{label}: {state}")
        return 0
    path = connect(args.client)
    print(f"added the world server to {path} — restart the app to pick it up")
    return 0


def plan_text(plan: dict) -> str:
    """world_update.estimate()'s result in a sentence."""
    tokens = (plan["characters"] + plan["prompt_characters"]) / CHARS_PER_TOKEN
    return (f"{plan['to_extract']} of {plan['units']} units to extract from {plan['notes']} notes "
            f"with {plan['provider']}/{plan['model']}: about {tokens:,.0f} input tokens "
            f"({plan['characters']:,} characters of notes).")


def cmd_update(args) -> int:
    name = _world_name(args)
    settings = _settings(args)
    if args.estimate:
        plan = world_update.estimate(name, settings, folders=args.only, layer=args.layer, schemas=args.schema)
        print(plan_text(plan) + " Name grouping also calls its model again whenever the set of names "
              "changes — including when notes changed since their last extraction drop out of a run "
              "limited by --only.")
        return 0

    def on_step(index: int, label: str) -> None:
        print(f"step {index + 1}/{len(world_update.STEPS)}: {label}", flush=True)

    try:
        state = world_update.update(name, settings, folders=args.only, layer=args.layer, schemas=args.schema,
                                    status_path=args.status_file, stop_path=args.stop_file, on_step=on_step)
    except world_update.UpdateStopped as e:
        print(str(e))
        return 3
    for step, summary in state["summary"].items():
        print(f"{step}: {summary}")
    print(f"world {name!r} updated")
    return 0


def _field_arg(raw: str) -> dict:
    raw, _, links = raw.partition(">")
    label, _, rest = raw.partition(":")
    field_type, _, values = rest.partition(":")
    return {"label": label, "type": field_type or "text", "values": values.split(",") if values else [],
            "link": [t.strip() for t in links.split(",") if t.strip()]}


def _fields(args) -> list[dict] | None:
    if args.fields_file:
        fields = yaml.safe_load(args.fields_file.read_text(encoding="utf-8")) or []
        if not isinstance(fields, list) or not all(isinstance(f, dict) for f in fields):
            raise ValueError(f"{args.fields_file}: expected a YAML list of fields")
        return fields + [_field_arg(f) for f in args.field]
    return [_field_arg(f) for f in args.field] if args.field else None


def _clean(path: str) -> str:
    return path.replace("\\", "/").strip("/")


def change_notes(name: str, exclude_dirs, *, include=(), exclude=(), layers=()) -> dict:
    """Ticks and unticks folders or notes and sets folders' layers, then saves
    the world's choice. Returns the tree of the notes folder with counts
    (notes_selection.tree). With no changes it only reads."""
    paths, _ = world_update.world_paths(name)
    data, notes = notes_selection.current(paths, exclude_dirs)
    for path in include:
        data = notes_selection.include(data, notes, _clean(path), True, exclude_dirs)
    for path in exclude:
        data = notes_selection.include(data, notes, _clean(path), False, exclude_dirs)
    for path, layer in layers:
        data = notes_selection.set_layer(data, notes, _clean(path), layer)
    if include or exclude or layers:
        notes_selection.save(paths, data)
    return notes_selection.tree(data, notes, exclude_dirs)


def cmd_notes(args) -> int:
    layers = []
    for raw in args.layer:
        path, sep, layer = raw.rpartition("=")
        if not sep:
            raise ValueError(f"--layer takes PATH=LAYER, got {raw!r}")
        layers.append((path, layer))
    tree = change_notes(_world_name(args), _settings(args).exclude_dirs,
                        include=args.include, exclude=args.exclude, layers=layers)

    def show(node: dict, depth: int) -> None:
        for folder in node["folders"]:
            layer = "" if folder["layer"] == CANON else f"  [{folder['layer']}]"
            print(f"{'  ' * depth}{folder['name']}/  {folder['selected']} of {folder['total']}{layer}")
            show(folder, depth + 1)
        if args.files:
            for note in node["notes"]:
                layer = "" if note["layer"] == CANON else f"  [{note['layer']}]"
                print(f"{'  ' * depth}[{'x' if note['selected'] else ' '}] {note['name']}{layer}")

    show(tree, 0)
    print(f"{tree['selected']} of {tree['total']} notes selected")
    return 0


def cmd_types(args) -> int:
    name = _world_name(args)
    paths, _ = world_update.world_paths(name)
    own = paths.out / entity_types.FILE_NAME
    if args.init:
        print(f"{own} already exists" if own.is_file() else
              f"copied the default types to {world_types.init(name)} — edit it, then run update")
        return 0
    if args.disable or args.enable:
        world_types.set_enabled(name, args.disable or args.enable, enabled=bool(args.enable))
        print(f"switched {args.disable or args.enable} {'on: the next update extracts it from every note (paid)' if args.enable else 'off'}")
    elif args.remove:
        world_types.remove_type(name, args.remove)
        print(f"removed {args.remove}")
    elif args.add:
        type_name = world_types.add_type(name, args.add, args.describe or "", named=not args.occurrence,
                                         fields=_fields(args))
        print(f"added {type_name}: the next update extracts it from every note (paid)")
    elif args.change:
        world_types.change_type(name, args.change, label=args.label, describe=args.describe,
                                named=False if args.occurrence else None, fields=_fields(args))
        print(f"changed {args.change}: the next update extracts it again from every note (paid)")
    elif args.show:
        shown = world_types.preview(name, _settings(args).prompts_dir, args.show)
        print(yaml.safe_dump({shown["name"]: shown["spec"]}, sort_keys=False, allow_unicode=True))
        print(shown["prompt"])
        return 0
    elif args.estimate:
        plan = world_update.estimate(name, _settings(args), schemas=[args.estimate])
        print(plan_text(plan))
        return 0
    elif args.try_type:
        print(world_types.trial_text(world_types.try_type(name, args.try_type, args.note, _settings(args))))
        return 0
    registry = entity_types.for_output(paths.out)
    print(f"entity types of this world ({own if own.is_file() else 'the defaults'}):")
    for t in world_types.list_types(name):
        fields = ", ".join(t["fields"]) or "no fields"
        state = "" if t["enabled"] else " [off]"
        origin = " (added for this world)" if t["custom"] else ""
        print(f"- {t['name']}{state} (kind {t['kind']}, {'named' if t['named'] else 'occurrences'}): "
              f"{fields}{origin}")
    if "relationships" in registry.schemas:
        print("- relationships (between characters; runs whenever characters do)")
    return 0


def _entity_correction(conn: sqlite3.Connection, args, correction: dict) -> dict:
    try:
        target = corrections.resolve_entity(conn, args.name, args.id, args.kind)
    except corrections.AmbiguousEntity as e:
        print(render.render_who(query._ambiguous(conn, e.candidates), args.name))
        raise ValueError("ambiguous: pass --id (or --kind) to pick one") from None
    return {**correction, "entity": target}


def cmd_fix(args) -> int:
    db = getattr(args, "db", None) or worlds.resolve_db(_world_name(args))
    if not db.is_file():
        return _fail(f"no database at {db} — run update first")
    if args.fix_command == "list":
        conn = sqlite3.connect(db)
        rows = corrections.statuses(conn, db)
        conn.close()
        for r in rows:
            print(f"- #{r['id']} [{r['status']}] {r['summary']}" + (f" — {r['problem']}" if r["problem"] else ""))
        if not rows:
            print("no corrections")
        return 0
    if args.fix_command == "undo":
        removed = corrections.remove(db, args.correction_id)
        print(f"removed correction #{removed['id']}: {removed['summary']} (takes effect at the next rebuild)")
        return 0

    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    try:
        if args.fix_command == "delete-fact":
            correction = {"op": "delete_fact", "fact": corrections.fact_target(conn, args.fact_id)}
        else:
            if args.name is None and args.id is None:
                return _fail("name the entity with --name or --id")
            correction = _entity_correction(conn, args, {
                "add-fact": lambda: {"op": "add_fact", "text": args.text, "layer": args.layer},
                "set-field": lambda: {"op": "set_field", "field": args.field, "value": args.value},
                "rename": lambda: {"op": "rename", "name": args.new_name},
                "change-kind": lambda: {"op": "set_kind", "kind": args.new_kind},
                "delete-entity": lambda: {"op": "delete_entity"},
            }[args.fix_command]())
    finally:
        conn.close()
    status = corrections.record(db, correction)
    print(f"saved correction #{status['id']}: {status['summary']}")
    return 0


def run(args) -> int:
    handlers = {"key": cmd_key, "model": cmd_model, "check": cmd_check, "worlds": cmd_worlds, "create": cmd_create, "edit": cmd_edit, "notes": cmd_notes, "update": cmd_update, "types": cmd_types,
                "fix": cmd_fix, "connect": cmd_connect}
    try:
        return handlers[args.command](args)
    except (ValueError, worlds.WorldLookupError, ProviderConfigError) as e:
        return _fail(str(e))
