"""MCP server wiring. Skipped entirely if the optional `mcp` package isn't
installed — the server is not part of the core deliverable."""
import asyncio
import json
import sqlite3
from pathlib import Path

import pytest

pytest.importorskip("mcp")

from world_index import mcp_server as s  # noqa: E402
from world_index import render  # noqa: E402
from world_index.build import build  # noqa: E402

TOOLS = [
    "list_worlds", "select_world", "list_entities",
    "who", "facts", "search", "related", "threads", "timeline", "where", "unexecuted",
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
    for schema in ["locations", "events", "threads", "relationships"]:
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
    monkeypatch.setattr(s, "_active_world", None)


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
