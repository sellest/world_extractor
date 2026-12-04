"""MCP server wiring. Skipped entirely if the optional `mcp` package isn't
installed — the server is not part of the core deliverable."""
import asyncio
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("mcp")

from world_index import mcp_server as s  # noqa: E402
from world_index import render  # noqa: E402
from world_index.build import build  # noqa: E402


def test_mcp_initialization_supplies_shared_instructions():
    import anyio
    from mcp import ClientSession

    expected = Path(s.__file__).with_name("instructions.md").read_text(encoding="utf-8")

    async def connect():
        client_write, server_read = anyio.create_memory_object_stream(10)
        server_write, client_read = anyio.create_memory_object_stream(10)

        async def serve():
            await s.mcp._mcp_server.run(server_read, server_write,
                                       s.mcp._mcp_server.create_initialization_options())

        with anyio.fail_after(5):
            async with anyio.create_task_group() as tasks:
                tasks.start_soon(serve)
                async with ClientSession(client_read, client_write) as client:
                    initialized = await client.initialize()
                    assert initialized.instructions == expected
                    listed = await client.list_tools()
                    assert {tool.name for tool in listed.tools} == set(TOOLS)
                tasks.cancel_scope.cancel()

    anyio.run(connect)

TOOLS = [
    "list_worlds", "select_world", "list_entities",
    "who", "facts", "search", "related", "timeline", "where",
    "note_context", "read_note", "neighbors",
    "lore_search", "lore_page",   # published lore, not this world — no world= arg
    "unexecuted",
    # corrections: the only tools that write
    "delete_fact", "add_fact", "set_field", "rename_entity", "change_kind", "delete_entity",
    "list_corrections", "undo_correction",
    # entity types: what the world extracts
    "type_guide", "list_types", "preview_type", "add_type", "update_type", "set_type_enabled", "remove_type",
    "estimate_type", "try_type",
]


def _write(path: Path, entities: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"entities": entities}), encoding="utf-8")


def _build_db(tmp_path: Path, subdir: str, name: str = "Каладвен") -> Path:
    d = tmp_path / subdir / "canon"
    _write(d / "characters.json", [
        {"name": name, "aliases": [], "source_names": [name], "role": "капитан",
         "facts": [{"quote": "Капитан отряда", "verified": True,
                    "note_path": "chapters/01. Совет/01. Собрание.md", "chunk_index": 0}]},
    ])
    for schema in ["locations", "events", "relationships"]:
        _write(d / f"{schema}.json", [])
    out = tmp_path / subdir / "world.db"
    conn = sqlite3.connect(out)
    conn.row_factory = sqlite3.Row
    build(conn, [(d, "canon")])
    conn.close()
    return out


@pytest.fixture(autouse=True)
def isolated_registry(tmp_path, monkeypatch):
    """Every test gets its own registry location, never the real user's
    ~/.world_index/worlds.json, and a clean connection cache."""
    monkeypatch.setenv("WORLD_REGISTRY", str(tmp_path / "worlds.json"))
    monkeypatch.setattr(s, "_conns", {})
    monkeypatch.setattr(s, "_generations", {})
    monkeypatch.setattr(s, "_active_world", None)
    yield
    for conn in s._conns.values():
        conn.close()


@pytest.fixture
def db(tmp_path: Path, monkeypatch) -> Path:
    out = _build_db(tmp_path, "single")
    monkeypatch.setenv("WORLD_DB", str(out))
    return out


def test_all_tools_are_registered():
    names = [t.name for t in asyncio.run(s.mcp.list_tools())]
    assert names == TOOLS


def test_tool_output_matches_the_renderer(db):
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    from world_index import query as q
    expected = render.render_who(q.who(conn, "Каладвен"), "Каладвен")
    assert s.who("Каладвен") == expected
    assert "[[chapters/01. Совет/01. Собрание.md]]" in s.facts("Каладвен")


def test_who_truncation_has_an_executable_mcp_hint_and_raw_json(db):
    with sqlite3.connect(db) as conn:
        entity_id = conn.execute("SELECT id FROM entities LIMIT 1").fetchone()[0]
        conn.executemany("INSERT INTO observations (entity_id, field, value, layer) VALUES (?, 'role', ?, 'canon')",
                         [(entity_id, f"role {i}") for i in range(8)])
    out = s.who("Каладвен")
    assert "as_json=true" in out
    assert "--json" not in out
    raw = json.loads(s.who("Каладвен", as_json=True))
    assert len(raw["observations"]) == 9


def test_position_keys_are_opt_in_in_mcp_and_preserve_fact_ids(db):
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE facts SET position = 1278")
        fact_id = conn.execute("SELECT id FROM facts LIMIT 1").fetchone()[0]
    assert "0:1278" not in s.facts("Каладвен")
    assert "0:1278" in s.facts("Каладвен", positions=True)
    assert f"#f{fact_id}" in s.facts("Каладвен")
    assert "0:1278" not in s.neighbors(fact_id)
    assert "0:1278" in s.neighbors(fact_id, positions=True)


def test_list_entities_shows_id_for_use_with_who(db):
    out = s.list_entities()
    assert "Каладвен" in out
    assert "[id " in out


def test_id_resolves_without_a_name(db):
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    entity_id = conn.execute("SELECT id FROM entities WHERE canonical_name = 'Каладвен'").fetchone()["id"]
    conn.close()

    assert "Каладвен" in s.who(id=entity_id)
    assert "Каладвен" in s.facts(id=entity_id)


def test_tool_rejects_a_bad_enum_without_touching_the_db(monkeypatch):
    # _connect would raise if reached — a bad layer must short-circuit first
    monkeypatch.setattr(s, "_connect", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("db touched")))
    assert s.who("X", layer="nonsense").startswith("invalid layer 'nonsense'")


def test_missing_database_raises_a_clear_error(tmp_path, monkeypatch):
    monkeypatch.setenv("WORLD_DB", str(tmp_path / "nope.db"))
    with pytest.raises(FileNotFoundError, match="no world database"):
        s.who("Каладвен")


# ---------------- multi-world ----------------

def test_single_world_is_auto_selected_with_no_registry(db):
    # No registry file at all — WORLD_DB alone still works exactly as
    # before the registry existed.
    assert "no matches" not in s.who("Каладвен")
    assert s._active_world == "default"


def test_list_worlds_lists_registry_entries(tmp_path, monkeypatch):
    from world_index import worlds as registry
    a = _build_db(tmp_path, "a", name="Alice")
    b = _build_db(tmp_path, "b", name="Bob")
    registry.save_registry({"World A": str(a), "World B": str(b)})

    out = s.list_worlds()
    assert "- World A" in out
    assert "- World B" in out


def test_select_world_switches_the_active_db(tmp_path):
    from world_index import worlds as registry
    a = _build_db(tmp_path, "a", name="Alice")
    b = _build_db(tmp_path, "b", name="Bob")
    registry.save_registry({"World A": str(a), "World B": str(b)})

    assert s.select_world("World A") == "Active world: World A"
    assert "Alice" in s.who("Alice")  # answering from A's database, not B's
    assert s._active_world == "World A"

    assert s.select_world("World B") == "Active world: World B"
    assert s._active_world == "World B"


def test_select_unknown_world_returns_a_message_not_an_exception(tmp_path):
    from world_index import worlds as registry
    a = _build_db(tmp_path, "a", name="Alice")
    registry.save_registry({"World A": str(a)})

    result = s.select_world("Nonexistent")
    assert "unknown world" in result
    assert "World A" in result


def test_querying_with_multiple_worlds_and_none_selected_is_a_clear_error(tmp_path):
    from world_index import worlds as registry
    a = _build_db(tmp_path, "a", name="Alice")
    b = _build_db(tmp_path, "b", name="Bob")
    registry.save_registry({"World A": str(a), "World B": str(b)})

    with pytest.raises(ValueError, match="no world selected"):
        s.who("Alice")


def test_per_call_world_override_does_not_change_the_active_world(tmp_path):
    from world_index import worlds as registry
    a = _build_db(tmp_path, "a", name="Alice")
    b = _build_db(tmp_path, "b", name="Bob")
    registry.save_registry({"World A": str(a), "World B": str(b)})

    s.select_world("World A")
    s.who("Bob", world="World B")  # one-off override
    assert s._active_world == "World B"  # _connect() always updates it


def test_connections_are_cached_per_world(tmp_path):
    from world_index import worlds as registry
    a = _build_db(tmp_path, "a", name="Alice")
    registry.save_registry({"World A": str(a)})

    s.select_world("World A")
    conn1 = s._conns["World A"]
    s.who("Alice")
    assert s._conns["World A"] is conn1


def test_rebuild_works_while_mcp_is_connected_and_next_query_refreshes(db, tmp_path):
    assert "Каладвен" in s.list_entities()
    previous = s._conns["default"]
    _build_db(tmp_path, "replacement", name="New character")
    result = subprocess.run(
        [sys.executable, "-m", "world_index.build", "--result",
         str(tmp_path / "replacement" / "canon"), "--out", str(db)],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    output = s.list_entities()
    assert "New character" in output and "Каладвен" not in output
    assert s._conns["default"] is not previous
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        previous.execute("SELECT 1")


def test_mcp_snapshot_is_read_only(db):
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        s._connect().execute("DELETE FROM entities")


def test_changing_a_worlds_database_path_refreshes_the_snapshot(tmp_path):
    from world_index import worlds as registry
    first = _build_db(tmp_path, "first", name="Alice")
    second = _build_db(tmp_path, "second", name="Bob")
    registry.save_registry({"W": str(first)})
    assert "Alice" in s.list_entities()
    registry.save_registry({"W": str(second)})
    assert "Bob" in s.list_entities()


def test_read_note_rejects_outside_vault_paths(tmp_path):
    _world_with_a_vault(tmp_path, NOTE)
    (tmp_path / "private.md").write_text("private content", encoding="utf-8")
    output = s.read_note("../private.md")
    assert "NOTE_OUTSIDE_VAULT" in output and "private content" not in output


# --- note-reading tools ---------------------------------------------------

def _world_with_a_vault(tmp_path: Path, note_body: str) -> Path:
    """A fully registered world — vault and out — since the note-reading tools
    need the vault the indexer read, which a bare db path doesn't record."""
    from world_index import worlds as registry
    vault = tmp_path / "vault"
    # the same note_path _build_db's fact cites, or every lookup is NOT_FOUND
    note = vault / "chapters" / "01. Совет" / "01. Собрание.md"
    note.parent.mkdir(parents=True)
    note.write_text(note_body, encoding="utf-8")
    out = tmp_path / "out"
    out.mkdir()
    db = _build_db(tmp_path, "single")
    db.replace(out / "world.db")
    registry.save_registry({"W": {"vault": str(vault), "out": str(out)}})
    return vault


NOTE = "# Собрание\n\n## Планы\n\nКапитан отряда стоял у окна.\n"


def test_note_context_returns_the_heading_path(tmp_path):
    _world_with_a_vault(tmp_path, NOTE)
    fact_id = _one_fact_id(tmp_path)
    out = s.note_context([fact_id])
    assert "Планы" in out
    assert "Капитан отряда" in out


def _one_fact_id(tmp_path: Path) -> int:
    conn = sqlite3.connect(tmp_path / "out" / "world.db")
    return conn.execute("SELECT id FROM facts LIMIT 1").fetchone()[0]


def test_note_context_rejects_an_unknown_scope(tmp_path):
    _world_with_a_vault(tmp_path, NOTE)
    assert "invalid scope" in s.note_context([1], scope="sideways")


def test_note_context_says_so_when_the_world_records_no_vault(db):
    """A $WORLD_DB-only world has a database but no vault. That has to read as
    a plain message, not a traceback, since nothing can be read without it."""
    out = s.note_context([1])
    assert "no vault" in out
    assert "Traceback" not in out


def test_read_note_pages_a_note(tmp_path):
    _world_with_a_vault(tmp_path, NOTE)
    out = s.read_note("chapters/01. Совет/01. Собрание.md")
    assert "Капитан отряда стоял у окна." in out


def test_read_note_names_a_missing_note(tmp_path):
    _world_with_a_vault(tmp_path, NOTE)
    out = s.read_note("chapters/nope.md")
    assert "NOTE_NOT_FOUND" in out


def test_neighbors_output_matches_the_renderer(db):
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    from world_index import query as q
    fact_id = conn.execute("SELECT id FROM facts LIMIT 1").fetchone()["id"]
    assert s.neighbors(fact_id) == render.render_neighbors(q.neighbors(conn, fact_id))
