import json
import sqlite3
from pathlib import Path

import pytest

from world_index import query_dispatch as qd
from world_index.build import build


def _write(path: Path, entities: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"entities": entities}), encoding="utf-8")


def _quote(text: str, note_path: str, chunk_index: int = 0) -> dict:
    return {"quote": text, "verified": True, "note_path": note_path, "chunk_index": chunk_index}


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    d = tmp_path / "canon"
    _write(d / "characters.json", [
        {"name": "Baron Vex", "aliases": ["Vex"], "source_names": ["Baron Vex"], "role": "noble",
         "facts": [_quote("He rules the eastern keep", "chapters/01.md"),
                   _quote("He later betrayed the council", "chapters/02.md")]},
        {"name": "Mira", "aliases": [], "source_names": ["Mira"], "role": "merchant", "facts": []},
    ])
    _write(d / "locations.json", [])
    _write(d / "events.json", [])
    _write(d / "threads.json", [
        {"description": "Who is the Stranger?", "kind": "mystery", "raised_by": "Mira", "involves": [],
         "status": "open", "quote": _quote("No one knows where he came from", "chapters/01.md")},
    ])
    _write(d / "relationships.json", [
        {"from": "Baron Vex", "to": "Mira", "nature": "acquainted",
         "quote": _quote("They have known each other for years", "chapters/01.md")},
    ])

    path = tmp_path / "world.db"
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    build(conn, [(d, "canon")])
    conn.close()
    return path


def test_who_returns_rendered_markdown(db_path):
    text = qd.run_query_command(db_path, "who", {"name": "Vex"})
    assert "Baron Vex" in text


def test_who_json_mode_returns_valid_json(db_path):
    text = qd.run_query_command(db_path, "who", {"name": "Vex"}, as_json=True)
    data = json.loads(text)
    assert data["found"] is True
    assert data["entity"]["canonical_name"] == "Baron Vex"


def test_search_respects_limit_and_kind(db_path):
    text = qd.run_query_command(db_path, "search", {"text": "keep", "kind": "character", "limit": 5})
    assert "eastern keep" in text


def test_facts_quiet_flag_is_passed_through(db_path):
    text = qd.run_query_command(db_path, "facts", {"name": "Baron Vex", "quiet": True})
    assert "Baron Vex" in text


def test_threads_with_no_optional_fields(db_path):
    text = qd.run_query_command(db_path, "threads", {})
    assert "Stranger" in text


def test_unexecuted_with_no_entity_filter(db_path):
    # just confirms the whole call chain runs without error for a command
    # with no required fields
    text = qd.run_query_command(db_path, "unexecuted", {})
    assert isinstance(text, str)


def test_related_uses_depth_default(db_path):
    text = qd.run_query_command(db_path, "related", {"name": "Baron Vex"})
    assert "Mira" in text


def test_id_resolves_without_a_name(db_path):
    who_result = qd.run_query_command(db_path, "who", {"name": "Vex"}, as_json=True)
    entity_id = json.loads(who_result)["entity"]["id"]

    text = qd.run_query_command(db_path, "who", {"id": entity_id})
    assert "Baron Vex" in text


def test_who_with_neither_name_nor_id_surfaces_a_clear_error(db_path):
    with pytest.raises(ValueError, match="one of name or id"):
        qd.run_query_command(db_path, "who", {})


def test_list_command_returns_every_entity(db_path):
    text = qd.run_query_command(db_path, "list", {})
    assert "Baron Vex" in text
    assert "Mira" in text
    assert "[id " in text


def test_list_command_filters_by_kind(db_path):
    text = qd.run_query_command(db_path, "list", {"kind": "thread"})
    assert "Stranger" in text
    assert "Baron Vex" not in text


def test_command_fields_cover_every_command():
    assert set(qd.COMMAND_FIELDS) == {
        "who", "facts", "search", "related", "threads", "timeline", "where", "unexecuted", "list",
    }


def test_command_help_covers_every_command_with_description_and_example():
    assert set(qd.COMMAND_HELP) == set(qd.COMMAND_FIELDS)
    for info in qd.COMMAND_HELP.values():
        assert info["description"].strip()
        assert info["example"].strip()
