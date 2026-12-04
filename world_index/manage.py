"""
The `world` CLI's management commands: everything the dashboard does to a
world, for agents and scripts. The dashboard calls the same functions.

    worlds                      list registered worlds
    create NAME --notes --out   register a world
    update                      extract → merge → group names → combine → build
    update --estimate           what update would extract, with no model call
    types                       the world's entity types
    types --init                copy the default types into the world, to edit
    fix ...                     manual corrections (see world_index.corrections)

Paid commands: `update` without --estimate calls the configured models.
"""
from __future__ import annotations

import argparse
import shutil
import sqlite3
import sys
from pathlib import Path

from extraction_pipeline import entity_types
from extraction_pipeline.config import default_config_path, load_settings
from extraction_pipeline.layers import CANON, EXTRACTABLE_LAYERS
from extraction_pipeline.providers import ProviderConfigError

from . import corrections, query, render, update as world_update, worlds

COMMANDS = ("worlds", "create", "update", "types", "fix")
CHARS_PER_TOKEN = 3.5


def add_parsers(sub, common_sub: argparse.ArgumentParser) -> None:
    sub.add_parser("worlds", help="list registered worlds")

    p = sub.add_parser("create", help="register a world: its notes folder and the folder its data goes in")
    p.add_argument("name")
    p.add_argument("--notes", type=Path, required=True, help="the folder of notes (the vault)")
    p.add_argument("--out", type=Path, required=True, help="where the world's data and world.db go")
    p.add_argument("--source", action="append", default=[], metavar="DIR[=LAYER]",
                   help="another result/ folder to build from, e.g. a player journal's (repeatable)")
    p.add_argument("--replace", action="store_true", help="overwrite a world of the same name")

    p = sub.add_parser("update", parents=[common_sub],
                       help="extract new or changed notes and rebuild the world (calls paid models)")
    p.add_argument("--only", action="append", default=[], metavar="FOLDER",
                   help="only notes in this vault folder (repeatable); default: every note")
    p.add_argument("--layer", choices=EXTRACTABLE_LAYERS, default=CANON, help="what these notes are")
    p.add_argument("--schema", action="append", help="entity types to extract (repeatable); default: all")
    p.add_argument("--estimate", action="store_true", help="only report what would be extracted; no model calls")
    p.add_argument("--config", type=Path, default=None, help="settings file; default: the dashboard's")
    p.add_argument("--status-file", type=Path, help="write live extraction progress here (for the dashboard)")
    p.add_argument("--stop-file", type=Path, help="stop before the next step once this file exists")

    p = sub.add_parser("types", parents=[common_sub], help="the world's entity types")
    p.add_argument("--init", action="store_true",
                   help="copy the default types into the world's folder so they can be edited")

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


def _settings(args):
    config = getattr(args, "config", None) or default_config_path()
    # The world's own folders replace these; load_settings needs something there.
    return load_settings(config, vault_path=Path("."), output_path=Path("."))


def cmd_worlds(args) -> int:
    registered = worlds.load_registry()
    if not registered:
        print("no worlds registered — add one with `create`")
        return 0
    for name, entry in sorted(registered.items()):
        paths = worlds.entry_paths(entry)
        if paths is None:
            print(f"- {name}: database {entry} (no notes folder recorded)")
            continue
        state = world_update.load_state(paths)
        built = "built" if paths.db.is_file() else "not built yet"
        last = f", last update {state['last_completed']}" if state.get("last_completed") else ""
        pending = f", last run {state['status']}: {state.get('error')}" if state.get("status") in (
            "failed", "stopped", "running") else ""
        print(f"- {name}: notes {paths.vault}, data {paths.out} — {built}{last}{pending}")
    return 0


def cmd_create(args) -> int:
    if args.name in worlds.load_registry() and not args.replace:
        return _fail(f"a world called {args.name!r} exists; pass --replace to overwrite it")
    if not args.notes.is_dir():
        return _fail(f"no notes folder at {args.notes}")
    sources = []
    for raw in args.source:
        path, _, layer = raw.rpartition("=")
        if not path:
            path, layer = raw, CANON
        if layer not in EXTRACTABLE_LAYERS:
            return _fail(f"unknown layer {layer!r} in --source {raw!r}")
        sources.append({"path": Path(path), "layer": layer})
    args.out.mkdir(parents=True, exist_ok=True)
    worlds.add_world(args.name, args.notes.resolve(), args.out.resolve(), sources)
    print(f"registered {args.name!r}: notes {args.notes.resolve()}, data {args.out.resolve()}")
    return 0


def cmd_update(args) -> int:
    name = _world_name(args)
    settings = _settings(args)
    if args.estimate:
        plan = world_update.estimate(name, settings, folders=args.only, layer=args.layer, schemas=args.schema)
        tokens = (plan["characters"] + plan["prompt_characters"]) / CHARS_PER_TOKEN
        print(f"{plan['to_extract']} of {plan['units']} units to extract from {plan['notes']} notes "
              f"with {plan['provider']}/{plan['model']}: about {tokens:,.0f} input tokens "
              f"({plan['characters']:,} characters of notes). Name grouping also calls its model again "
              "whenever the set of names changes — including when notes changed since their last "
              "extraction drop out of a run limited by --only.")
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


def cmd_types(args) -> int:
    paths, _ = world_update.world_paths(_world_name(args))
    own = paths.out / entity_types.FILE_NAME
    if args.init:
        if own.is_file():
            print(f"{own} already exists")
        else:
            own.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(entity_types.DEFAULTS_PATH, own)
            print(f"copied the default types to {own} — edit it, then run update")
        return 0
    registry = entity_types.for_output(paths.out)
    print(f"entity types of this world ({own if own.is_file() else 'the defaults'}):")
    for name, t in registry.types.items():
        fields = ", ".join(f.name for f in t.fields) or "no fields"
        prompt = t.prompt or "generated prompt"
        print(f"- {name} (kind {t.kind}, {'named' if t.named else 'occurrences'}): {fields}; {prompt}")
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
    handlers = {"worlds": cmd_worlds, "create": cmd_create, "update": cmd_update, "types": cmd_types,
                "fix": cmd_fix}
    try:
        return handlers[args.command](args)
    except (ValueError, worlds.WorldLookupError, ProviderConfigError) as e:
        return _fail(str(e))
