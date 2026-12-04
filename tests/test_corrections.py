"""Manual corrections: saved in corrections.json, applied by every build, so
they outlive re-extraction; one whose target is gone is reported, not lost."""
import json
import sqlite3
from pathlib import Path

import pytest

from world_index import corrections
from world_index.build import build

NOTE = "chapters/01. Совет/01. Собрание.md"


def _write(path: Path, entities: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"entities": entities}), encoding="utf-8")


def _quote(text: str, note_path: str = NOTE) -> dict:
    return {"quote": text, "verified": True, "note_path": note_path, "chunk_index": 0}


@pytest.fixture
def result(tmp_path: Path) -> Path:
    d = tmp_path / "out" / "result"
    _write(d / "characters.json", [
        {"name": "Мира", "aliases": ["Мирочка"], "source_names": ["Мира"], "role": "жрица",
         "facts": [_quote("Мира служит в храме"), _quote("Они пришли вдвоём")]},
        {"name": "Векс", "aliases": [], "source_names": ["Векс"], "role": None,
         "facts": [_quote("Они пришли вдвоём")]},
        {"name": "Дозорные", "aliases": [], "source_names": ["Дозорные"], "role": None, "facts": []},
    ])
    _write(d / "relationships.json", [
        {"from": "Мира", "to": "Векс", "nature": "друзья", "quote": _quote("Они пришли вдвоём")},
    ])
    return d


def _build(result: Path, entries: list[dict]) -> tuple[sqlite3.Connection, list[dict]]:
    conn = sqlite3.connect(":memory:")
    report = build(conn, [(result, "canon")], entries)
    return conn, report["corrections"]


def _facts(conn, name: str) -> list[str]:
    return [r[0] for r in conn.execute(
        "SELECT f.quote FROM facts f JOIN entities e ON e.id = f.entity_id WHERE e.canonical_name = ? "
        "ORDER BY f.id", (name,))]


MIRA = {"kind": "character", "name": "Мира"}


def test_deleting_a_shared_quote_removes_it_only_from_the_named_entity(result):
    fact = {"entity": MIRA, "note_path": NOTE, "quote": "они  пришли вдвоём"}  # case and spacing don't matter
    conn, status = _build(result, [{"id": 1, "op": "delete_fact", "fact": fact}])
    assert _facts(conn, "Мира") == ["Мира служит в храме"]
    assert _facts(conn, "Векс") == ["Они пришли вдвоём"]
    assert status[0]["status"] == "applied"
    # full-text search no longer finds the deleted row
    hits = conn.execute("SELECT COUNT(*) FROM facts_fts WHERE facts_fts MATCH 'вдвоём'").fetchone()[0]
    assert hits == 1


def test_an_added_fact_is_never_a_verified_quote(result):
    conn, _ = _build(result, [{"id": 1, "op": "add_fact", "entity": {"kind": "character", "name": "мирочка"},
                               "text": "Мира — дочь Векса", "layer": "canon"}])
    row = conn.execute("SELECT verified, note_path FROM facts WHERE quote = 'Мира — дочь Векса'").fetchone()
    assert row == (0, corrections.MANUAL_NOTE)
    assert conn.execute("SELECT COUNT(*) FROM facts_fts WHERE facts_fts MATCH 'дочь'").fetchone()[0] == 1


def test_set_field_replaces_every_value_of_that_field(result):
    conn, _ = _build(result, [{"id": 1, "op": "set_field", "entity": MIRA, "field": "role", "value": "торговка"}])
    values = conn.execute("SELECT o.value FROM observations o JOIN entities e ON e.id = o.entity_id "
                          "WHERE e.canonical_name = 'Мира' AND o.field = 'role'").fetchall()
    assert values == [("торговка",)]


def test_corrections_apply_in_order_so_a_later_one_can_use_a_new_name(result):
    conn, status = _build(result, [
        {"id": 1, "op": "rename", "entity": MIRA, "name": "Мира Светлая"},
        {"id": 2, "op": "set_kind", "entity": {"kind": "character", "name": "Дозорные"}, "kind": "faction"},
        {"id": 3, "op": "add_fact", "entity": {"kind": "character", "name": "Мира Светлая"}, "text": "Новая"},
    ])
    assert [s["status"] for s in status] == ["applied"] * 3
    assert "Новая" in _facts(conn, "Мира Светлая")
    assert conn.execute("SELECT kind FROM entities WHERE canonical_name = 'Дозорные'").fetchone() == ("faction",)
    # the old name still finds her
    assert conn.execute("SELECT COUNT(*) FROM aliases WHERE normalized = 'мира'").fetchone()[0] == 1


def test_a_kind_change_onto_an_existing_namesake_merges_the_two(result):
    _write(result / "factions.json", [
        {"name": "Дозорные", "aliases": ["Дозор"], "source_names": ["Дозорные"], "kind": None, "leader": None,
         "members": [], "based_at": None, "facts": [_quote("Дозорные охраняют ворота")]},
    ])
    _write(result / "relationships.json", [
        {"from": "Мира", "to": "Дозорные", "nature": "служит", "quote": _quote("Мира служит в храме")},
    ])
    conn, status = _build(result, [
        {"id": 1, "op": "set_kind", "entity": {"kind": "character", "name": "Дозорные"}, "kind": "faction"},
        {"id": 2, "op": "add_fact", "entity": {"kind": "faction", "name": "Дозор"}, "text": "Их сто"},
    ])
    assert [s["status"] for s in status] == ["applied", "applied"]
    rows = conn.execute("SELECT id, kind FROM entities WHERE canonical_name = 'Дозорные'").fetchall()
    assert len(rows) == 1 and rows[0][1] == "faction"
    assert _facts(conn, "Дозорные") == ["Дозорные охраняют ворота", "Их сто"]
    # the character's relation now points at the one faction
    assert conn.execute("SELECT to_entity_id FROM relations").fetchall() == [(rows[0][0],)]


def test_a_rename_onto_an_existing_name_merges_the_two(result):
    conn, _ = _build(result, [{"id": 1, "op": "rename", "entity": {"kind": "character", "name": "Векс"},
                               "name": "мира"}])
    assert conn.execute("SELECT COUNT(*) FROM entities WHERE kind = 'character' "
                        "AND canonical_name IN ('Мира', 'Векс', 'мира')").fetchone()[0] == 1
    assert sorted(_facts(conn, "Мира")) == ["Мира служит в храме", "Они пришли вдвоём", "Они пришли вдвоём"]
    assert conn.execute("SELECT COUNT(*) FROM relations").fetchone()[0] == 0  # Мира→Векс became Мира→Мира
    assert conn.execute("SELECT COUNT(*) FROM aliases WHERE normalized = 'векс'").fetchone()[0] == 1


def test_deleting_an_entity_takes_its_facts_and_relations(result):
    conn, _ = _build(result, [{"id": 1, "op": "delete_entity", "entity": {"kind": "character", "name": "Векс"}}])
    assert conn.execute("SELECT COUNT(*) FROM entities WHERE canonical_name = 'Векс'").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM relations").fetchone()[0] == 0
    assert _facts(conn, "Мира") == ["Мира служит в храме", "Они пришли вдвоём"]


def test_a_correction_whose_target_is_gone_is_reported_not_dropped(result):
    conn, status = _build(result, [
        {"id": 1, "op": "delete_fact", "fact": {"entity": MIRA, "note_path": NOTE, "quote": "Этого больше нет"}},
        {"id": 2, "op": "rename", "entity": {"kind": "character", "name": "Никто"}, "name": "X"},
        {"id": 3, "op": "rename", "entity": {"kind": "location", "name": "Мира"}, "name": "X"},
    ])
    assert [s["status"] for s in status] == ["orphaned"] * 3
    assert all(s["problem"] for s in status)
    stored = conn.execute("SELECT id, status FROM corrections ORDER BY id").fetchall()
    assert stored == [(1, "orphaned"), (2, "orphaned"), (3, "orphaned")]


# ---------------- recording against a world.db on disk ----------------

def _built_db(result: Path) -> Path:
    db = result.parent / "world.db"
    conn = sqlite3.connect(db)
    build(conn, [(result, "canon")], corrections.load(corrections.path_for(db)))
    conn.close()
    return db


def test_a_recorded_correction_shows_at_once_and_survives_a_rebuild(result):
    db = _built_db(result)
    conn = sqlite3.connect(db)
    fact_id = conn.execute("SELECT id FROM facts WHERE quote = 'Мира служит в храме'").fetchone()[0]
    target = corrections.fact_target(conn, fact_id)
    conn.close()

    status = corrections.record(db, {"op": "delete_fact", "fact": target})
    assert status["status"] == "applied"
    assert (db.parent / corrections.FILE_NAME).is_file()
    conn = sqlite3.connect(db)
    assert "Мира служит в храме" not in _facts(conn, "Мира")
    conn.close()

    db.unlink()
    rebuilt = sqlite3.connect(_built_db(result))
    try:
        assert "Мира служит в храме" not in _facts(rebuilt, "Мира")
        assert corrections.statuses(rebuilt, db)[0]["status"] == "applied"
    finally:
        rebuilt.close()


def test_a_correction_that_matches_nothing_is_not_saved(result):
    db = _built_db(result)
    with pytest.raises(ValueError, match="no character"):
        corrections.record(db, {"op": "rename", "entity": {"kind": "character", "name": "Никто"}, "name": "X"})
    with pytest.raises(ValueError, match="unknown correction"):
        corrections.record(db, {"op": "merge", "entity": MIRA})
    assert corrections.load(corrections.path_for(db)) == []


def test_undo_removes_it_from_the_file(result):
    db = _built_db(result)
    first = corrections.record(db, {"op": "rename", "entity": MIRA, "name": "Мира Светлая"})
    corrections.record(db, {"op": "set_field", "entity": MIRA, "field": "role", "value": "торговка"})

    corrections.remove(db, first["id"])
    assert [c["op"] for c in corrections.load(corrections.path_for(db))] == ["set_field"]
    with pytest.raises(ValueError):
        corrections.remove(db, first["id"])


# ---------------- through the MCP tools ----------------

def test_mcp_tools_record_list_and_undo(result, monkeypatch, tmp_path):
    s = pytest.importorskip("world_index.mcp_server")
    db = _built_db(result)
    monkeypatch.setenv("WORLD_REGISTRY", str(tmp_path / "worlds.json"))
    monkeypatch.setenv("WORLD_DB", str(db))
    monkeypatch.setattr(s, "_conns", {})
    monkeypatch.setattr(s, "_generations", {})
    monkeypatch.setattr(s, "_active_world", None)
    try:
        fact_id = s._connect().execute("SELECT id FROM facts WHERE quote = 'Мира служит в храме'").fetchone()[0]
        assert s.delete_fact(fact_id).startswith("saved correction #1")
        assert "Мира служит в храме" not in s.facts("Мира")  # the snapshot reloads from the changed file

        assert s.set_field("role", "торговка", name="Мира").startswith("saved correction #2")
        assert "торговка" in s.who("Мира")
        assert s.rename_entity("X", name="Никто").startswith("no entity")
        assert s.set_field("role", "x", name="Мира", kind="dragon").startswith("invalid kind")

        listing = s.list_corrections()
        assert "#1 [applied] delete fact of Мира" in listing and "#2 [applied]" in listing

        assert "takes effect at the next rebuild" in s.undo_correction(1)
        assert "#1" not in s.list_corrections()
    finally:
        for c in s._conns.values():
            c.close()
