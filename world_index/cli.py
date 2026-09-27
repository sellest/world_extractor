"""
D3/D4 — the `world` CLI. All output is Markdown; every fact line
carries a [[note]] link and a layer tag; nothing is ever paraphrased or
merged across layers — two disagreeing facts print as two lines.

Formatting lives in world_index.render, shared with the MCP server.

Run: python -m world_index.cli <subcommand> ...
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from pathlib import Path

from . import worlds
from . import query as q
from . import render


def _check_staleness(conn: sqlite3.Connection) -> None:
    row = conn.execute("SELECT source_files FROM build_meta ORDER BY built_at DESC LIMIT 1").fetchone()
    if not row:
        return
    source_files = json.loads(row[0])
    stale = []
    for path_str, stored_hash in source_files.items():
        path = Path(path_str)
        if not path.is_file():
            stale.append(path_str)
            continue
        if hashlib.sha256(path.read_bytes()).hexdigest() != stored_hash:
            stale.append(path_str)
    if stale:
        print(f"warning: database is stale — {len(stale)} source file(s) changed since build: {stale}", file=sys.stderr)


def _connect(db_path: Path) -> sqlite3.Connection:
    if not db_path.is_file():
        print(f"error: no database at {db_path} — run world_index.build first", file=sys.stderr)
        sys.exit(2)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    _check_staleness(conn)
    return conn


def cmd_who(conn: sqlite3.Connection, args) -> int:
    result = q.who(conn, args.name, id=args.id, layer=args.layer, kind=args.kind)
    print(render.render_who(result, args.name))
    return 0


def cmd_facts(conn: sqlite3.Connection, args) -> int:
    result = q.facts_for(conn, args.name, id=args.id, layer=args.layer, limit=args.limit, since=args.since, kind=args.kind, offset=args.offset)
    print(render.render_facts(result, args.name, quiet=args.quiet))
    return 0


def cmd_search(conn: sqlite3.Connection, args) -> int:
    result = q.search(conn, args.text, kind=args.kind, layer=args.layer, limit=args.limit, offset=args.offset,
                      include_inferred=args.inferred)
    print(render.render_search(result, args.text, quiet=args.quiet))
    return 0


def cmd_related(conn: sqlite3.Connection, args) -> int:
    result = q.related(conn, args.name, id=args.id, depth=args.depth, limit=args.limit, layer=args.layer, kind=args.kind, offset=args.offset)
    print(render.render_related(result, args.name))
    return 0


def cmd_threads(conn: sqlite3.Connection, args) -> int:
    result = q.threads(conn, status=args.status, stale_since=args.stale_since, limit=args.limit,
                       offset=args.offset, include_unverified=args.unverified)
    print(render.render_threads(result))
    return 0


def cmd_timeline(conn: sqlite3.Connection, args) -> int:
    result = q.timeline(conn, from_=args.from_, to=args.to, entity=args.entity, entity_id=args.entity_id, limit=args.limit, layer=args.layer, kind=args.kind, offset=args.offset)
    print(render.render_timeline(result, args.entity))
    return 0


def cmd_where(conn: sqlite3.Connection, args) -> int:
    result = q.where(conn, args.name, id=args.id, limit=args.limit, layer=args.layer, kind=args.kind, offset=args.offset)
    print(render.render_where(result, args.name))
    return 0


def cmd_unexecuted(conn: sqlite3.Connection, args) -> int:
    result = q.unexecuted(conn, entity=args.entity, entity_id=args.entity_id, limit=args.limit, offset=args.offset)
    print(render.render_unexecuted(result, args.entity))
    return 0


def cmd_list(conn: sqlite3.Connection, args) -> int:
    result = q.list_entities(conn, kind=args.kind, layer=args.layer, limit=args.limit, offset=args.offset,
                             include_inferred=args.inferred)
    print(render.render_list(result, args.kind))
    return 0


def main() -> None:
    # Windows consoles default to a codepage that can't render Cyrillic
    # note titles or even the em dashes in this file's own error messages —
    # stderr needs this too, not just stdout.
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    # A shared parent, not just top-level flags: argparse only recognizes a
    # subparser's OWN arguments once the subcommand token is consumed, so
    # without this, --db/--json/--limit/--quiet would only work BEFORE the
    # subcommand ("world --limit 5 facts NAME") and error out after it
    # ("world facts NAME --limit 5") — the more natural way to type it.
    #
    # Two copies, not one: a subparser unconditionally re-applies its own
    # actions' defaults into the shared namespace, even for a value the
    # top-level parser already set from tokens before the subcommand — so
    # the top-level copy carries the real defaults, and the subparser copy
    # uses SUPPRESS (set nothing unless the flag actually appears after
    # the subcommand) to avoid clobbering whatever the top level set.
    common_top = argparse.ArgumentParser(add_help=False)
    common_top.add_argument("--db", type=Path, default=None, help="database file; overrides --world")
    common_top.add_argument("--world", default=None, help="a registered world's name")
    common_top.add_argument("--json", action="store_true", default=False)
    common_top.add_argument("--limit", type=int, default=20)
    common_top.add_argument("--offset", type=int, default=0, help="skip this many results — the next page after a truncated one")
    common_top.add_argument("--quiet", action="store_true", default=False)

    common_sub = argparse.ArgumentParser(add_help=False)
    common_sub.add_argument("--db", type=Path, default=argparse.SUPPRESS)
    common_sub.add_argument("--world", default=argparse.SUPPRESS)
    common_sub.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    common_sub.add_argument("--limit", type=int, default=argparse.SUPPRESS)
    common_sub.add_argument("--offset", type=int, default=argparse.SUPPRESS)
    common_sub.add_argument("--quiet", action="store_true", default=argparse.SUPPRESS)

    parser = argparse.ArgumentParser(prog="world", description="Query the world index (see CAMPAIGN_INDEX_SPEC.md).", parents=[common_top])
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("who", parents=[common_sub]); p.add_argument("name", nargs="?"); p.add_argument("--id", type=int); p.add_argument("--layer"); p.add_argument("--kind")
    p = sub.add_parser("facts", parents=[common_sub]); p.add_argument("name", nargs="?"); p.add_argument("--id", type=int); p.add_argument("--layer"); p.add_argument("--since"); p.add_argument("--kind")
    p = sub.add_parser("search", parents=[common_sub]); p.add_argument("text"); p.add_argument("--kind"); p.add_argument("--layer"); p.add_argument("--inferred", action="store_true", help="also show entities nothing was extracted about (referenced only by a relationship)")
    p = sub.add_parser("related", parents=[common_sub]); p.add_argument("name", nargs="?"); p.add_argument("--id", type=int); p.add_argument("--depth", type=int, default=1); p.add_argument("--layer"); p.add_argument("--kind")
    p = sub.add_parser("threads", parents=[common_sub]); p.add_argument("--status"); p.add_argument("--stale-since", dest="stale_since")
    p.add_argument("--unverified", action="store_true",
                   help="also list threads whose quote isn't in the note it cites (hidden by default)")
    p = sub.add_parser("timeline", parents=[common_sub]); p.add_argument("--from", dest="from_"); p.add_argument("--to"); p.add_argument("--entity"); p.add_argument("--entity-id", dest="entity_id", type=int); p.add_argument("--layer"); p.add_argument("--kind")
    p = sub.add_parser("where", parents=[common_sub]); p.add_argument("name", nargs="?"); p.add_argument("--id", type=int); p.add_argument("--layer"); p.add_argument("--kind")
    p = sub.add_parser("unexecuted", parents=[common_sub]); p.add_argument("--entity"); p.add_argument("--entity-id", dest="entity_id", type=int)
    p = sub.add_parser("list", parents=[common_sub]); p.add_argument("--kind"); p.add_argument("--layer"); p.add_argument("--inferred", action="store_true", help="also show entities nothing was extracted about (referenced only by a relationship)")

    args = parser.parse_args()
    valid_kinds = {"character", "location", "item", "faction", "event", "thread"}
    valid_layers = {"plan", "canon", "account", "reference"}
    for attr, valid in (("kind", valid_kinds), ("layer", valid_layers)):
        val = getattr(args, attr, None)
        if val and val not in valid:
            print(f"error: invalid --{attr} {val!r}, must be one of {sorted(valid)}", file=sys.stderr)
            sys.exit(1)
    if args.command in ("who", "facts", "related", "where") and not args.name and args.id is None:
        print(f"error: {args.command} needs a name or --id", file=sys.stderr)
        sys.exit(1)

    # No baked-in database path: where a world lives is a property of
    # the machine it's on, so it comes from the registry (or --db).
    db_path = args.db
    if db_path is None:
        try:
            db_path = worlds.resolve_db(args.world)
        except worlds.WorldLookupError as e:
            print(f"error: {e}", file=sys.stderr)
            sys.exit(1)

    conn = _connect(db_path)
    handlers = {
        "who": cmd_who, "facts": cmd_facts, "search": cmd_search, "related": cmd_related,
        "threads": cmd_threads, "timeline": cmd_timeline, "where": cmd_where, "unexecuted": cmd_unexecuted,
        "list": cmd_list,
    }

    if args.json:
        query_fns = {
            "who": lambda: q.who(conn, args.name, id=args.id, layer=args.layer, kind=args.kind),
            "facts": lambda: q.facts_for(conn, args.name, id=args.id, layer=args.layer, limit=args.limit, since=args.since, kind=args.kind, offset=args.offset),
            "search": lambda: q.search(conn, args.text, kind=args.kind, layer=args.layer, limit=args.limit, offset=args.offset, include_inferred=getattr(args, "inferred", False)),
            "related": lambda: q.related(conn, args.name, id=args.id, depth=args.depth, limit=args.limit, layer=args.layer, kind=args.kind, offset=args.offset),
            "threads": lambda: q.threads(conn, status=args.status, stale_since=args.stale_since, limit=args.limit,
                                         offset=args.offset, include_unverified=args.unverified),
            "timeline": lambda: q.timeline(conn, from_=args.from_, to=args.to, entity=args.entity, entity_id=args.entity_id, limit=args.limit, layer=args.layer, kind=args.kind, offset=args.offset),
            "where": lambda: q.where(conn, args.name, id=args.id, limit=args.limit, layer=args.layer, kind=args.kind, offset=args.offset),
            "unexecuted": lambda: q.unexecuted(conn, entity=args.entity, entity_id=args.entity_id, limit=args.limit, offset=args.offset),
            "list": lambda: q.list_entities(conn, kind=args.kind, layer=args.layer, limit=args.limit, offset=args.offset, include_inferred=getattr(args, "inferred", False)),
        }
        print(json.dumps(query_fns[args.command](), ensure_ascii=False, indent=2))
        sys.exit(0)

    sys.exit(handlers[args.command](conn, args))


if __name__ == "__main__":
    main()
