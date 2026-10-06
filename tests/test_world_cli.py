import json
import sqlite3
import sys
from pathlib import Path

import pytest

from world_index import cli
from world_index.build import build


def _write(path: Path, entities: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"entities": entities}), encoding="utf-8")


def _quote(text: str, note_path: str) -> dict:
    return {"quote": text, "verified": True, "note_path": note_path, "chunk_index": 0}


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    d = tmp_path / "canon"
    _write(d / "characters.json", [
        {"name": "Каладвен", "aliases": [], "source_names": ["Каладвен"], "role": "капитан",
         "facts": [_quote("Капитан отряда", "chapters/01. Совет/01. Собрание.md")]},
    ])
    for schema in ["locations", "events", "threads", "relationships"]:
        _write(d / f"{schema}.json", [])

    out = tmp_path / "world.db"
    conn = sqlite3.connect(out)
    conn.row_factory = sqlite3.Row
    build(conn, [(d, "canon")])
    conn.close()
    return out


def _run(monkeypatch, capsys, argv):
    monkeypatch.setattr(sys, "argv", ["world", *argv])
    try:
        cli.main()
        code = 0
    except SystemExit as e:
        code = e.code or 0
    return code, capsys.readouterr().out


def test_without_db_the_cli_resolves_the_registered_world(monkeypatch, capsys, tmp_path, db_path):
    registry_path = tmp_path / "worlds.json"
    registry_path.write_text(
        json.dumps({"solo": {"vault": str(tmp_path), "out": str(db_path.parent)}}), encoding="utf-8",
    )
    monkeypatch.setenv("WORLD_REGISTRY", str(registry_path))

    code, out = _run(monkeypatch, capsys, ["who", "Каладвен"])

    assert code == 0
    assert "Каладвен" in out


def test_without_db_and_without_a_registry_it_says_so(monkeypatch, capsys, tmp_path):
    # There is no baked-in database path any more: on a machine with
    # nothing registered this has to explain that, not fail on a path from
    # someone else's computer.
    monkeypatch.setenv("WORLD_REGISTRY", str(tmp_path / "absent.json"))
    monkeypatch.delenv("WORLD_DB", raising=False)
    monkeypatch.setattr(sys, "argv", ["world", "who", "Каладвен"])

    with pytest.raises(SystemExit) as exit_info:
        cli.main()

    assert exit_info.value.code == 1
    assert "no worlds registered" in capsys.readouterr().err


def test_who_outputs_markdown_with_layer_tag(monkeypatch, capsys, db_path):
    code, out = _run(monkeypatch, capsys, ["--db", str(db_path), "who", "Каладвен"])
    assert code == 0
    assert "Каладвен" in out
    assert "Layer: canon" in out
    assert "капитан" in out


def test_facts_output_has_note_link_and_layer(monkeypatch, capsys, db_path):
    code, out = _run(monkeypatch, capsys, ["--db", str(db_path), "facts", "Каладвен"])
    assert code == 0
    assert "[[chapters/01. Совет/01. Собрание.md]]" in out
    assert "Layer: canon" in out


@pytest.mark.parametrize("before", [False, True])
def test_position_flag_works_before_and_after_subcommand(monkeypatch, capsys, db_path, before):
    with sqlite3.connect(db_path) as conn:
        conn.execute("UPDATE facts SET position = 1278")
    _, plain = _run(monkeypatch, capsys, ["--db", str(db_path), "facts", "Каладвен"])
    assert "0:1278" not in plain
    args = ["--db", str(db_path)] + (["--positions"] if before else []) + ["facts", "Каладвен"]
    if not before:
        args.append("--positions")
    code, out = _run(monkeypatch, capsys, args)
    assert code == 0
    assert "0:1278" in out


def test_flags_work_after_the_subcommand_too(monkeypatch, capsys, db_path):
    # the natural way to type it — argparse only sees a subparser's own
    # flags once the subcommand token is consumed, so this ordering is
    # easy to accidentally break
    code, out = _run(monkeypatch, capsys, ["facts", "Каладвен", "--db", str(db_path), "--limit", "5"])
    assert code == 0
    assert "[[chapters/01. Совет/01. Собрание.md]]" in out


def test_who_no_match_prints_plain_no_matches(monkeypatch, capsys, db_path):
    code, out = _run(monkeypatch, capsys, ["--db", str(db_path), "who", "Nobody"])
    assert code == 0
    assert out.strip() == "no matches"


def test_json_flag_outputs_valid_json(monkeypatch, capsys, db_path):
    code, out = _run(monkeypatch, capsys, ["--db", str(db_path), "--json", "who", "Каладвен"])
    assert code == 0
    data = json.loads(out)
    assert data["entity"]["canonical_name"] == "Каладвен"


def test_id_resolves_without_a_name(monkeypatch, capsys, db_path):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    entity_id = conn.execute("SELECT id FROM entities WHERE canonical_name = 'Каладвен'").fetchone()["id"]
    conn.close()

    code, out = _run(monkeypatch, capsys, ["--db", str(db_path), "who", "--id", str(entity_id)])
    assert code == 0
    assert "Каладвен" in out


def test_who_without_name_or_id_exits_1(monkeypatch, capsys, db_path):
    code, _ = _run(monkeypatch, capsys, ["--db", str(db_path), "who"])
    assert code == 1


def test_list_command_shows_id_for_use_with_other_commands(monkeypatch, capsys, db_path):
    code, out = _run(monkeypatch, capsys, ["--db", str(db_path), "list"])
    assert code == 0
    assert "Каладвен" in out
    assert "[id " in out


def test_list_command_filters_by_kind(monkeypatch, capsys, db_path):
    code, out = _run(monkeypatch, capsys, ["--db", str(db_path), "list", "--kind", "character"])
    assert code == 0
    assert "Каладвен" in out
    assert "(character)" in out


def test_timeline_entity_id_flag_filters_to_events_the_character_was_in(monkeypatch, capsys, tmp_path):
    d = tmp_path / "canon"
    _write(d / "characters.json", [
        {"name": "Стражник", "aliases": [], "source_names": ["Стражник"], "role": None, "facts": []},
    ])
    _write(d / "locations.json", [])
    _write(d / "events.json", [
        {"summary": "Битва у стен", "participants": ["Стражник"], "location": None,
         "time_marker": None, "anchor": None, "absolute_date": None,
         "facts": [], "quote": _quote("Стены пали", "chapters/01. X/01. Y.md")},
    ])
    _write(d / "threads.json", [])
    _write(d / "relationships.json", [])
    out_db = tmp_path / "events.db"
    conn = sqlite3.connect(out_db)
    conn.row_factory = sqlite3.Row
    build(conn, [(d, "canon")])
    entity_id = conn.execute("SELECT id FROM entities WHERE canonical_name = 'Стражник'").fetchone()["id"]
    conn.close()

    code, out = _run(monkeypatch, capsys, ["--db", str(out_db), "timeline", "--entity-id", str(entity_id)])
    assert code == 0
    assert "Битва у стен" in out


def test_missing_database_exits_2(monkeypatch, capsys, tmp_path):
    code, _ = _run(monkeypatch, capsys, ["--db", str(tmp_path / "nope.db"), "who", "X"])
    assert code == 2


def test_where_respects_limit_and_flags_truncation(monkeypatch, capsys, tmp_path):
    d = tmp_path / "canon"
    entity = {
        "name": "Многословный", "aliases": [], "source_names": ["Многословный"], "role": None,
        "facts": [_quote(f"факт {i}", f"chapters/01. X/{i:02d}. Y.md") for i in range(10)],
    }
    _write(d / "characters.json", [entity])
    for schema in ["locations", "events", "threads", "relationships"]:
        _write(d / f"{schema}.json", [])
    out = tmp_path / "big.db"
    conn = sqlite3.connect(out)
    conn.row_factory = sqlite3.Row
    build(conn, [(d, "canon")])
    conn.close()

    code, output = _run(monkeypatch, capsys, ["--db", str(out), "where", "Многословный", "--limit", "3"])
    assert code == 0
    assert output.count("mention(s)") == 3
    assert "next page: offset 3" in output


def test_invalid_layer_exits_1(monkeypatch, capsys, db_path):
    code, _ = _run(monkeypatch, capsys, ["--db", str(db_path), "facts", "Каладвен", "--layer", "bogus"])
    assert code == 1


def test_quiet_drops_quote_text_but_keeps_link(monkeypatch, capsys, db_path):
    code, out = _run(monkeypatch, capsys, ["--db", str(db_path), "--quiet", "facts", "Каладвен"])
    assert code == 0
    assert "Капитан отряда" not in out
    assert "[[chapters/01. Совет/01. Собрание.md]]" in out


def test_unexecuted_with_no_plan_data_prints_no_matches(monkeypatch, capsys, db_path):
    code, out = _run(monkeypatch, capsys, ["--db", str(db_path), "unexecuted"])
    assert code == 0
    assert out.strip() == "no matches"


def test_the_layer_flag_picks_which_side_of_a_shared_entity_to_show(monkeypatch, capsys, tmp_path):
    m, p = tmp_path / "m", tmp_path / "p"
    _write(m / "characters.json", [
        {"name": "Двойник", "aliases": [], "source_names": ["Двойник"], "role": "маг",
         "facts": [_quote("Мастерская запись", "chapters/01. X/01. Y.md")]},
    ])
    _write(p / "characters.json", [
        {"name": "Двойник", "aliases": [], "source_names": ["Двойник"], "role": "друг",
         "facts": [_quote("Игрокская запись", "full_document.md")]},
    ])
    for base in (m, p):
        for schema in ["locations", "events", "threads", "relationships"]:
            _write(base / f"{schema}.json", [])
    out_db = tmp_path / "twosource.db"
    conn = sqlite3.connect(out_db)
    conn.row_factory = sqlite3.Row
    build(conn, [(m, "canon"), (p, "account")])
    conn.close()

    # one entity now, so no disambiguation prompt — both roles, each tagged
    code, out = _run(monkeypatch, capsys, ["--db", str(out_db), "who", "Двойник"])
    assert code == 0
    assert "Multiple matches" not in out
    assert "маг" in out and "друг" in out

    code, out = _run(monkeypatch, capsys, ["--db", str(out_db), "facts", "Двойник", "--layer", "canon"])
    assert code == 0
    assert "Мастерская запись" in out and "Игрокская запись" not in out


def test_kind_flag_disambiguates_character_from_location(monkeypatch, capsys, tmp_path):
    d = tmp_path / "m"
    _write(d / "characters.json", [
        {"name": "Тень", "aliases": [], "source_names": ["Тень"], "role": "шпион",
         "facts": [_quote("Тень ускользнула", "chapters/01. X/01. Y.md")]},
    ])
    _write(d / "locations.json", [
        {"name": "Тень", "aliases": [], "source_names": ["Тень"], "type": "district",
         "parent_location": None, "facts": [_quote("В районе темно", "chapters/01. X/01. Y.md")]},
    ])
    for schema in ["events", "threads", "relationships"]:
        _write(d / f"{schema}.json", [])
    out_db = tmp_path / "collide.db"
    conn = sqlite3.connect(out_db)
    conn.row_factory = sqlite3.Row
    build(conn, [(d, "canon")])
    conn.close()

    code, out = _run(monkeypatch, capsys, ["--db", str(out_db), "who", "Тень"])
    assert code == 0 and "Multiple matches" in out

    code, out = _run(monkeypatch, capsys, ["--db", str(out_db), "who", "Тень", "--kind", "location"])
    assert code == 0
    assert "Multiple matches" not in out and "(location)" in out


def test_who_caps_observations_per_field_and_keeps_the_trailer(monkeypatch, capsys, tmp_path):
    d = tmp_path / "m"
    _write(d / "characters.json", [
        {"name": "Многоликий", "aliases": [], "source_names": ["Многоликий"],
         "role": [f"роль номер {i}" for i in range(200)],
         "facts": [_quote("Единственный факт", "chapters/01. X/01. Y.md")]},
    ])
    for schema in ["locations", "events", "threads", "relationships"]:
        _write(d / f"{schema}.json", [])
    out_db = tmp_path / "verbose.db"
    conn = sqlite3.connect(out_db)
    conn.row_factory = sqlite3.Row
    build(conn, [(d, "canon")])
    conn.close()

    code, out = _run(monkeypatch, capsys, ["--db", str(out_db), "who", "Многоликий"])
    assert code == 0
    assert out.count("- role:") == 5  # OBSERVATIONS_PER_FIELD
    assert "… 195 more role, use --json" in out
    assert "Facts: 1" in out  # trailer survives
