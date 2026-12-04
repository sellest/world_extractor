import json
import sqlite3
from pathlib import Path

import pytest

from world_index.db import create_schema
from world_index.build import (
    ambiguous_episode_order, build, episode_order_for, main, normalize_name, story_arc_for,
)


def _write(path: Path, entities: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"entities": entities}), encoding="utf-8")


def _quote(text: str, note_path: str, chunk_index: int = 0, verified: bool = True) -> dict:
    return {"quote": text, "verified": verified, "note_path": note_path, "chunk_index": chunk_index}


# ---- episode_order_for ----

def test_episode_order_parses_numbered_chapter_and_file():
    assert episode_order_for("chapters/01. Совет/05. Собрание.md") == "01.05"


def test_episode_order_handles_dotted_sub_number():
    assert episode_order_for("chapters/08. Глава/8.2. Людоящеры.md") == "08.08.02"


def test_episode_order_unnumbered_file_inherits_parent_folder():
    assert episode_order_for("chapters/01. Совет/02. Эпизод/побочная заметка.md") == "01.02"


def test_episode_order_none_outside_chapters():
    assert episode_order_for("loreNotes/Что-то.md") is None


def test_normalize_name_is_case_and_whitespace_insensitive():
    assert normalize_name("  Baron Vex  ") == normalize_name("baron vex")


# ---- build() ----

@pytest.fixture
def canon_dir(tmp_path: Path) -> Path:
    d = tmp_path / "canon"
    _write(d / "characters.json", [
        {
            "name": "Каладвен д'Аранетт", "aliases": ["Каладвен"], "source_names": ["Каладвен", "Каладвен д'Аранетт"],
            "role": ["капитан", "разведчица"],
            "facts": [_quote("Капитан 15-го отряда", "chapters/01. Совет/01. Собрание.md")],
        },
        {"name": "Мира", "aliases": [], "source_names": ["Мира"], "role": "торговка", "facts": []},
    ])
    _write(d / "locations.json", [
        {"name": "Невервинтер", "aliases": [], "source_names": ["Невервинтер"], "type": "settlement",
         "parent_location": None, "facts": [_quote("Город у моря", "chapters/01. Совет/01. Собрание.md")]},
    ])
    _write(d / "events.json", [
        {
            "summary": "Совет собирается", "participants": ["Каладвен", "Незнакомец"], "location": "Невервинтер",
            "time_marker": "на рассвете", "anchor": None, "absolute_date": None,
            "facts": [_quote("Все явились на рассвете", "chapters/01. Совет/01. Собрание.md")],
            "quote": _quote("Совет собрался на рассвете", "chapters/01. Совет/01. Собрание.md"),
        },
    ])
    _write(d / "threads.json", [
        {
            "description": "Кто такой Незнакомец?", "kind": "mystery", "raised_by": "Мира", "involves": ["Каладвен"],
            "status": "open", "quote": _quote("Никто не знает, откуда он", "chapters/01. Совет/01. Собрание.md"),
        },
    ])
    _write(d / "relationships.json", [
        {"from": "Каладвен", "to": "Мира", "nature": "знакомы",
         "quote": _quote("Они давно знакомы", "chapters/01. Совет/01. Собрание.md")},
    ])
    return d


@pytest.fixture
def account_dir(tmp_path: Path) -> Path:
    d = tmp_path / "account"
    _write(d / "characters.json", [
        {"name": "Каладвен", "aliases": [], "source_names": ["Каладвен"], "role": "капитан",
         "facts": [_quote("Она моя подруга", "full_document.md")]},
    ])
    for schema in ["locations", "events", "threads", "relationships"]:
        _write(d / f"{schema}.json", [])
    return d


def test_build_populates_all_tables(canon_dir: Path):
    conn = sqlite3.connect(":memory:")
    report = build(conn, [(canon_dir, "canon")])

    assert report["row_counts"]["notes"] == 1
    assert report["row_counts"]["entities"] == 6  # Каладвен, Мира, Невервинтер, event, thread, +1 singleton (Незнакомец)
    assert report["sources"][0]["counts"] == {
        "characters": 2, "locations": 1, "items": 0, "factions": 0,
        "events": 1, "threads": 1, "relationships": 1}


def test_events_and_threads_get_an_alias_row_for_their_own_name(canon_dir: Path):
    # Without it, an event/thread is findable by search() (which joins
    # entities straight off facts) but not by resolve_name's exact-alias
    # match — the exact "found it in search, but who/facts says no matches"
    # bug this guards against.
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    build(conn, [(canon_dir, "canon")])

    event_alias = conn.execute(
        "SELECT a.normalized FROM aliases a JOIN entities e ON e.id = a.entity_id "
        "WHERE e.kind = 'event' AND e.canonical_name = 'Совет собирается'"
    ).fetchone()
    assert event_alias is not None
    assert event_alias["normalized"] == normalize_name("Совет собирается")

    thread_alias = conn.execute(
        "SELECT a.normalized FROM aliases a JOIN entities e ON e.id = a.entity_id "
        "WHERE e.kind = 'thread' AND e.canonical_name = 'Кто такой Незнакомец?'"
    ).fetchone()
    assert thread_alias is not None


def test_unresolved_participant_becomes_singleton_and_is_reported(canon_dir: Path):
    conn = sqlite3.connect(":memory:")
    report = build(conn, [(canon_dir, "canon")])

    assert "Незнакомец" in report["created_singletons"]
    row = conn.execute("SELECT kind FROM entities WHERE canonical_name = 'Незнакомец'").fetchone()
    assert row == ("character",)


def test_alias_resolves_to_the_same_entity_relations_used(canon_dir: Path):
    conn = sqlite3.connect(":memory:")
    build(conn, [(canon_dir, "canon")])

    kaladven_id = conn.execute(
        "SELECT entity_id FROM aliases WHERE normalized = ?", (normalize_name("Каладвен д'Аранетт"),)
    ).fetchone()[0]
    rel = conn.execute("SELECT from_entity_id FROM relations WHERE nature = 'знакомы'").fetchone()
    assert rel[0] == kaladven_id


def test_conflicting_role_list_becomes_two_observation_rows(canon_dir: Path):
    conn = sqlite3.connect(":memory:")
    build(conn, [(canon_dir, "canon")])

    rows = conn.execute(
        "SELECT value FROM observations o JOIN entities e ON e.id = o.entity_id "
        "WHERE e.canonical_name = ? AND o.field = 'role'", ("Каладвен д'Аранетт",)
    ).fetchall()
    assert {r[0] for r in rows} == {"капитан", "разведчица"}
    assert all(r is None for r, in conn.execute(
        "SELECT note_path FROM observations o JOIN entities e ON e.id = o.entity_id WHERE e.canonical_name = ?",
        ("Каладвен д'Аранетт",)
    ))


def test_event_observation_has_note_path_since_events_are_never_merged(canon_dir: Path):
    conn = sqlite3.connect(":memory:")
    build(conn, [(canon_dir, "canon")])

    row = conn.execute(
        "SELECT note_path FROM observations o JOIN entities e ON e.id = o.entity_id "
        "WHERE e.kind = 'event' AND o.field = 'time_marker'"
    ).fetchone()
    assert row[0] == "chapters/01. Совет/01. Собрание.md"


def test_episode_order_is_denormalized_onto_facts(canon_dir: Path):
    conn = sqlite3.connect(":memory:")
    build(conn, [(canon_dir, "canon")])

    rows = conn.execute("SELECT DISTINCT episode_order FROM facts").fetchall()
    assert rows == [("01.01",)]


def test_two_sources_share_one_entity_and_keep_their_own_layers(canon_dir: Path, account_dir: Path):
    conn = sqlite3.connect(":memory:")
    build(conn, [(canon_dir, "canon"), (account_dir, "account")])

    kaladvens = conn.execute(
        "SELECT layer FROM entities e JOIN facts f ON f.entity_id = e.id "
        "WHERE e.canonical_name LIKE 'Каладвен%'"
    ).fetchall()
    assert {r[0] for r in kaladvens} == {"canon", "account"}
    # The same name in two result folders is ONE character carrying both
    # layers' facts — `--layer canon` is what narrows it to the truth.
    count = conn.execute("SELECT COUNT(*) FROM entities WHERE canonical_name LIKE 'Каладвен%'").fetchone()[0]
    assert count == 1


def _ambiguous_sources(tmp_path: Path) -> list[tuple[Path, str]]:
    """Canon knows Альфа and Бета apart; the account folder describes Альфа
    but also lists Бета (and a re-cased Альфа) among its names."""
    canon, account = tmp_path / "canon", tmp_path / "account"
    _write(canon / "characters.json", [
        {"name": "Альфа", "aliases": [], "source_names": ["Альфа"], "role": None, "facts": []},
        {"name": "Бета", "aliases": [], "source_names": ["Бета"], "role": None, "facts": []},
    ])
    _write(account / "characters.json", [
        {"name": "Альфа", "aliases": ["Бета", "альфа"], "source_names": ["альфа", "Альфа"], "role": None,
         "facts": [_quote("Альфа пришла первой", "journals/diary.md")]},
    ])
    return [(canon, "canon"), (account, "account")]


def test_an_entity_whose_names_point_two_ways_joins_the_one_it_is_called_by(tmp_path: Path):
    conn = sqlite3.connect(":memory:")
    build(conn, _ambiguous_sources(tmp_path))

    owner = conn.execute(
        "SELECT e.canonical_name FROM facts f JOIN entities e ON e.id = f.entity_id").fetchone()[0]
    assert owner == "Альфа"


_BUILD_AND_DUMP = """
import sqlite3, sys
from pathlib import Path
from world_index.build import build
conn = sqlite3.connect(":memory:")
build(conn, [(Path(sys.argv[1]), "canon"), (Path(sys.argv[2]), "account")])
for row in conn.execute(
        "SELECT e.canonical_name, a.alias FROM aliases a JOIN entities e ON e.id = a.entity_id "
        "UNION ALL SELECT e.canonical_name, f.quote FROM facts f JOIN entities e ON e.id = f.entity_id "
        "ORDER BY 1, 2"):
    print(row)
"""


def test_the_build_does_not_depend_on_string_hashing(tmp_path: Path):
    # Python randomises str hashes per process, so iterating a set of names
    # used to pick a different entity, and a different spelling of a
    # repeated alias, from one build to the next.
    import os
    import subprocess
    import sys

    sources = _ambiguous_sources(tmp_path)
    root = Path(__file__).parent.parent
    dumps = set()
    for seed in range(6):
        env = {**os.environ, "PYTHONHASHSEED": str(seed), "PYTHONPATH": str(root), "PYTHONIOENCODING": "utf-8"}
        dumps.add(subprocess.run(
            [sys.executable, "-c", _BUILD_AND_DUMP, str(sources[0][0]), str(sources[1][0])],
            env=env, capture_output=True, text=True, encoding="utf-8", check=True,
        ).stdout)
    assert len(dumps) == 1


def test_a_folders_declared_layer_is_overridden_by_its_own_note_map(canon_dir: Path, tmp_path: Path):
    # One result/ can hold both: extraction records the layer per note and
    # combine_entities writes note_layers.json next to the schema files.
    import json
    note_path = json.loads((canon_dir / "characters.json").read_text(encoding="utf-8"))[
        "entities"][0]["facts"][0]["note_path"]
    (canon_dir / "note_layers.json").write_text(json.dumps({note_path: "account"}), encoding="utf-8")

    conn = sqlite3.connect(":memory:")
    build(conn, [(canon_dir, "canon")])

    layers = {r[0] for r in conn.execute("SELECT layer FROM facts WHERE note_path = ?", (note_path,))}
    assert layers == {"account"}


def test_cyrillic_full_text_search_finds_a_fact(canon_dir: Path):
    conn = sqlite3.connect(":memory:")
    build(conn, [(canon_dir, "canon")])

    rows = conn.execute("SELECT quote FROM facts_fts WHERE facts_fts MATCH 'Каладвен'").fetchall()
    assert any("отряда" in r[0] for r in rows) is False  # sanity: this fact doesn't mention Каладвен by name
    rows = conn.execute("SELECT quote FROM facts_fts WHERE facts_fts MATCH 'рассвете'").fetchall()
    assert len(rows) >= 1


def test_build_is_idempotent(canon_dir: Path, account_dir: Path):
    conn1 = sqlite3.connect(":memory:")
    report1 = build(conn1, [(canon_dir, "canon"), (account_dir, "account")])
    conn2 = sqlite3.connect(":memory:")
    report2 = build(conn2, [(canon_dir, "canon"), (account_dir, "account")])

    assert report1["row_counts"] == report2["row_counts"]


def test_relationship_with_no_note_path_is_skipped_not_guessed(tmp_path: Path):
    d = tmp_path / "canon"
    _write(d / "characters.json", [])
    _write(d / "locations.json", [])
    _write(d / "events.json", [])
    _write(d / "threads.json", [])
    _write(d / "relationships.json", [{"from": "A", "to": "B", "nature": "?", "quote": None}])

    conn = sqlite3.connect(":memory:")
    report = build(conn, [(d, "canon")])

    assert report["sources"][0]["counts"]["relationships"] == 0


def test_backup_existing_is_a_no_op_on_first_build(tmp_path: Path):
    from world_index.build import backup_existing

    assert backup_existing(tmp_path / "world.db") is None
    assert not (tmp_path / "backup").exists()


def test_backup_existing_copies_the_current_db_aside(tmp_path: Path):
    from world_index.build import backup_existing

    db = tmp_path / "world.db"
    db.write_bytes(b"old database")

    dest = backup_existing(db)

    assert dest is not None
    assert dest.parent == tmp_path / "backup"
    assert dest.read_bytes() == b"old database"
    assert db.read_bytes() == b"old database"  # original untouched — it's a copy, not a move


def test_backup_existing_keeps_only_the_newest_few(tmp_path: Path):
    from world_index.build import BACKUP_KEEP, backup_existing

    db = tmp_path / "world.db"
    backup_dir = tmp_path / "backup"
    backup_dir.mkdir()
    # pre-seed more stale backups than the cap, oldest first by timestamp
    for i in range(BACKUP_KEEP + 3):
        (backup_dir / f"world.db.2020010{i}-000000").write_bytes(b"stale")
    db.write_bytes(b"current")

    dest = backup_existing(db)

    kept = sorted(backup_dir.glob("world.db.*"))
    assert len(kept) == BACKUP_KEEP
    assert dest in kept  # the one just written survives the prune
    assert not (backup_dir / "world.db.20200100-000000").exists()  # oldest pruned


def test_rebuild_backs_up_the_previous_database(canon_dir: Path, tmp_path: Path, monkeypatch, capsys):
    out = tmp_path / "world.db"
    out.write_bytes(b"previous build")

    monkeypatch.setattr("sys.argv", ["build", "--result", str(canon_dir), "--out", str(out)])
    main()

    backups = list((tmp_path / "backup").glob("world.db.*"))
    assert len(backups) == 1
    assert backups[0].read_bytes() == b"previous build"
    assert out.read_bytes() != b"previous build"  # replaced by the real rebuild
    assert "backed up to" in capsys.readouterr().out


def test_rebuild_from_an_empty_result_dir_leaves_the_old_db_recoverable(tmp_path: Path, monkeypatch):
    # The real scenario this protects: pointing a rebuild at a result/ folder
    # that was never populated silently produces a 0-row database, wiping a
    # good one. The build still "succeeds" — the backup is what saves you.
    out = tmp_path / "world.db"
    out.write_bytes(b"precious")

    monkeypatch.setattr("sys.argv", ["build", "--result", str(tmp_path / "nonexistent-result-dir"), "--out", str(out)])
    main()

    backups = list((tmp_path / "backup").glob("world.db.*"))
    assert backups and backups[0].read_bytes() == b"precious"


def test_cli_rejects_an_out_path_that_is_a_directory(tmp_path: Path, monkeypatch, capsys):
    out_dir = tmp_path / "world.db"
    out_dir.mkdir()  # deliberately a directory, not a file — the real mistake this guards against

    monkeypatch.setattr("sys.argv", ["build", "--result", str(tmp_path / "nonexistent"), "--out", str(out_dir)])
    with pytest.raises(SystemExit):
        main()

    assert "is a directory" in capsys.readouterr().err
    assert not list(tmp_path.glob(".tmp-*.db"))  # never got as far as creating a temp file


def test_result_argument_carries_the_folders_layer(canon_dir: Path, tmp_path: Path, monkeypatch):
    out = tmp_path / "world.db"
    monkeypatch.setattr("sys.argv", ["build", "--result", f"{canon_dir}=account", "--out", str(out)])
    main()

    conn = sqlite3.connect(out)
    assert {r[0] for r in conn.execute("SELECT DISTINCT layer FROM facts")} == {"account"}
    conn.close()


def test_a_result_argument_without_a_layer_is_canon(canon_dir: Path, tmp_path: Path, monkeypatch):
    out = tmp_path / "world.db"
    monkeypatch.setattr("sys.argv", ["build", "--result", str(canon_dir), "--out", str(out)])
    main()

    conn = sqlite3.connect(out)
    assert {r[0] for r in conn.execute("SELECT DISTINCT layer FROM facts")} == {"canon"}
    conn.close()


# ---------------- items are a kind, not a table ----------------

def _items_dir(tmp_path: Path) -> Path:
    d = tmp_path / "with-items"
    _write(d / "items.json", [
        {
            "name": "Лунный Клинок", "aliases": ["Клинок"], "source_names": ["Лунный Клинок"],
            "kind": "weapon", "held_by": "Каладвен", "located_at": "Невервинтер",
            "facts": [_quote("призрачное оружие с характером", "chapters/01. Совет/01. Собрание.md")],
        },
    ])
    _write(d / "characters.json", [
        {"name": "Каладвен", "aliases": [], "source_names": ["Каладвен"], "role": None,
         "facts": [_quote("Капитан 15-го отряда", "chapters/01. Совет/01. Собрание.md")]},
    ])
    _write(d / "locations.json", [
        {"name": "Невервинтер", "aliases": [], "source_names": ["Невервинтер"], "type": "settlement",
         "parent_location": None, "facts": [_quote("Город у моря", "chapters/01. Совет/01. Собрание.md")]},
    ])
    for schema in ["events", "threads", "relationships"]:
        _write(d / f"{schema}.json", [])
    return d


def test_an_item_becomes_an_entity_of_kind_item(tmp_path: Path):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    build(conn, [(_items_dir(tmp_path), "canon")])

    row = conn.execute("SELECT id, kind FROM entities WHERE canonical_name = 'Лунный Клинок'").fetchone()
    assert row["kind"] == "item"
    # findable by the name the note used for it, like any other entity
    assert conn.execute(
        "SELECT COUNT(*) FROM aliases WHERE entity_id = ? AND normalized = 'клинок'", (row["id"],)
    ).fetchone()[0] == 1


def test_held_by_and_located_at_become_relation_edges(tmp_path: Path):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    build(conn, [(_items_dir(tmp_path), "canon")])

    edges = conn.execute(
        "SELECT r.nature, e.canonical_name, e.kind FROM relations r "
        "JOIN entities e ON e.id = r.to_entity_id "
        "JOIN entities i ON i.id = r.from_entity_id WHERE i.canonical_name = 'Лунный Клинок'"
    ).fetchall()
    assert {(r["nature"], r["canonical_name"], r["kind"]) for r in edges} == {
        ("held_by", "Каладвен", "character"),
        ("located_at", "Невервинтер", "location"),
    }


def test_an_items_holder_resolves_to_the_existing_character(tmp_path: Path):
    # The edge must point at the character the rest of the world knows,
    # not a second entity invented for the same name.
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    build(conn, [(_items_dir(tmp_path), "canon")])

    assert conn.execute("SELECT COUNT(*) FROM entities WHERE canonical_name = 'Каладвен'").fetchone()[0] == 1


# ---------------- factions ----------------

def _factions_dir(tmp_path: Path) -> Path:
    d = tmp_path / "with-factions"
    _write(d / "factions.json", [
        {
            "name": "Культ Дракона", "aliases": ["культ"], "source_names": ["Культ Дракона"],
            "kind": "religious", "leader": "Северин", "members": ["Резмир", "Неронвейн"],
            "based_at": "Колодец Дракона",
            "facts": [_quote("культ готовит призыв Тиамат", "chapters/01. Совет/01. Собрание.md")],
        },
    ])
    _write(d / "characters.json", [
        {"name": "Северин", "aliases": [], "source_names": ["Северин"], "role": None,
         "facts": [_quote("Северин ведёт культ", "chapters/01. Совет/01. Собрание.md")]},
    ])
    _write(d / "locations.json", [
        {"name": "Колодец Дракона", "aliases": [], "source_names": ["Колодец Дракона"],
         "type": "building", "parent_location": None,
         "facts": [_quote("Колодец Дракона в горах", "chapters/01. Совет/01. Собрание.md")]},
    ])
    for schema in ["items", "events", "threads", "relationships"]:
        _write(d / f"{schema}.json", [])
    return d


def test_a_faction_is_its_own_kind_not_a_character(tmp_path: Path):
    # Today "Культ Дракона" is a character whose role reads "фракция".
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    build(conn, [(_factions_dir(tmp_path), "canon")])

    row = conn.execute("SELECT kind FROM entities WHERE canonical_name = 'Культ Дракона'").fetchone()
    assert row["kind"] == "faction"


def test_leader_members_and_seat_become_edges(tmp_path: Path):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    build(conn, [(_factions_dir(tmp_path), "canon")])

    edges = conn.execute(
        "SELECT r.nature, e.canonical_name, e.kind FROM relations r "
        "JOIN entities e ON e.id = r.to_entity_id "
        "JOIN entities f ON f.id = r.from_entity_id WHERE f.canonical_name = 'Культ Дракона'"
    ).fetchall()
    assert {(r["nature"], r["canonical_name"], r["kind"]) for r in edges} == {
        ("led_by", "Северин", "character"),
        ("member_of", "Резмир", "character"),
        ("member_of", "Неронвейн", "character"),
        ("based_at", "Колодец Дракона", "location"),
    }


def test_a_members_list_resolves_to_existing_characters(tmp_path: Path):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    build(conn, [(_factions_dir(tmp_path), "canon")])
    # Северин was extracted as a character too — one entity, not two
    assert conn.execute("SELECT COUNT(*) FROM entities WHERE canonical_name = 'Северин'").fetchone()[0] == 1


def test_an_item_held_by_a_faction_links_to_that_faction(tmp_path: Path):
    # Regression: held_by resolved against the characters index only, so
    # "Дозорный орден" — already extracted as a faction — was re-created
    # as a factless character entity nobody ever wrote about.
    d = tmp_path / "held-by-faction"
    _write(d / "factions.json", [
        {"name": "Дозорный орден", "aliases": [], "source_names": ["Дозорный орден"],
         "kind": "arcane", "leader": None, "members": [], "based_at": None,
         "facts": [_quote("орден охраняет город", "chapters/03. Разлом/01. Суд.md")]},
    ])
    _write(d / "items.json", [
        {"name": "Драакхорн", "aliases": [], "source_names": ["Драакхорн"],
         "kind": "artifact", "held_by": "Дозорный орден", "located_at": None,
         "facts": [_quote("Драакхорн зовёт драконов", "chapters/03. Разлом/01. Суд.md")]},
    ])
    for schema in ["characters", "locations", "events", "threads", "relationships"]:
        _write(d / f"{schema}.json", [])

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    build(conn, [(d, "canon")])

    row = conn.execute(
        "SELECT e.kind FROM relations r JOIN entities e ON e.id = r.to_entity_id "
        "WHERE r.nature = 'held_by'"
    ).fetchone()
    assert row["kind"] == "faction"
    assert conn.execute(
        "SELECT COUNT(*) FROM entities WHERE canonical_name = 'Дозорный орден'"
    ).fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM entities WHERE kind = 'character'").fetchone()[0] == 0


# ---------------- chapter ordering across arcs ----------------

def test_a_numbered_arc_folder_separates_two_books_chapter_nines():
    # The bug: an unnumbered book folder contributes nothing, so both books'
    # chapter 9 land on the same key and the newer one sorts inside the older.
    hoard = "chapters/Сокровище королевы драконов/9. Замок в облаках/9. Замок в облаках.md"
    awakening = "chapters/09. Пробуждение/Статус мира.md"
    assert episode_order_for(hoard) == "09.09"
    assert episode_order_for(awakening) == "09"

    # Numbered, they no longer collide — and sort in book order.
    numbered_hoard = "chapters/1. Сокровище королевы драконов/9. Замок в облаках/9. Замок в облаках.md"
    numbered_awakening = "chapters/3. Пробуждение/Статус мира.md"
    assert episode_order_for(numbered_hoard) == "01.09.09"
    assert episode_order_for(numbered_awakening) == "03"
    assert episode_order_for(numbered_hoard) < episode_order_for(numbered_awakening)


def test_story_arc_is_the_unnumbered_chapters_subfolder():
    assert story_arc_for("chapters/Возвращение Тиамат/03. Разлом/01. Суд.md") == "Возвращение Тиамат"
    # A numbered folder is a chapter, not an arc, and a loose note has neither.
    assert story_arc_for("chapters/09. Пробуждение/Статус мира.md") is None
    assert story_arc_for("chapters/Возмездие Шар.md") is None
    assert story_arc_for("locations/09. Замок.md") is None


def _note_row(conn, note_path):
    conn.execute(
        "INSERT INTO notes (note_path, layer, episode_order, title) VALUES (?, 'canon', ?, ?)",
        (note_path, episode_order_for(note_path), Path(note_path).stem),
    )


def test_two_books_sharing_a_chapter_number_are_reported(tmp_path: Path):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    create_schema(conn)
    _note_row(conn, "chapters/Сокровище королевы драконов/03. Кладка/03. Кладка.md")
    _note_row(conn, "chapters/Возвращение Тиамат/03. Разлом/03. Разлом.md")

    ambiguous = ambiguous_episode_order(conn)
    assert ambiguous == {"03.03": ["Возвращение Тиамат", "Сокровище королевы драконов"]}


def test_numbering_the_arcs_clears_the_report(tmp_path: Path):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    create_schema(conn)
    _note_row(conn, "chapters/1. Сокровище королевы драконов/03. Кладка/03. Кладка.md")
    _note_row(conn, "chapters/2. Возвращение Тиамат/03. Разлом/03. Разлом.md")

    assert ambiguous_episode_order(conn) == {}


# ---------------- entities nothing was extracted about ----------------

def _refs_dir(tmp_path: Path) -> Path:
    """One real character, and an event naming two people: the same character
    in an oblique case, and somebody no pass ever described."""
    d = tmp_path / "refs"
    _write(d / "characters.json", [
        {"name": "Неронвейн", "aliases": [], "source_names": ["Неронвейн"], "role": None,
         "facts": [_quote("Неронвейн правит Гнилым Лесом", "chapters/04. Неронвейн/04. Неронвейн.md")]},
    ])
    _write(d / "events.json", [
        {"summary": "Совет собрался", "participants": ["Неронвейн", "Астарион"],
         "location": None, "time_marker": None, "anchor": None, "absolute_date": None,
         "facts": [], "quote": {"quote": "Совет собрался", "note_path": "chapters/04. Неронвейн/04. Неронвейн.md",
                                "verified": True}},
    ])
    for schema in ["locations", "items", "factions", "threads", "relationships"]:
        _write(d / f"{schema}.json", [])
    return d


def test_a_name_only_a_reference_mentions_is_marked_inferred(tmp_path: Path):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    build(conn, [(_refs_dir(tmp_path), "canon")])

    rows = {r["canonical_name"]: r["inferred"] for r in conn.execute(
        "SELECT canonical_name, inferred FROM entities WHERE kind = 'character'")}
    assert rows == {"Неронвейн": 0, "Астарион": 1}


def test_an_inferred_entity_keeps_its_edge(tmp_path: Path):
    # The point of flagging rather than dropping: the relation is real evidence.
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    build(conn, [(_refs_dir(tmp_path), "canon")])
    assert conn.execute(
        "SELECT COUNT(*) FROM relations r JOIN entities e ON e.id = r.to_entity_id "
        "WHERE e.canonical_name = 'Астарион' AND r.nature = 'participant'"
    ).fetchone()[0] == 1


def test_extraction_outranks_a_bare_reference_across_folders(tmp_path: Path):
    # Folder A only references Астарион; folder B actually describes him.
    b = tmp_path / "describes-him"
    _write(b / "characters.json", [
        {"name": "Астарион", "aliases": [], "source_names": ["Астарион"], "role": "вампир",
         "facts": [_quote("Астарион был вампиром", "chapters/04. Неронвейн/04. Неронвейн.md")]},
    ])
    for schema in ["locations", "items", "factions", "events", "threads", "relationships"]:
        _write(b / f"{schema}.json", [])

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    build(conn, [(_refs_dir(tmp_path), "canon"), (b, "canon")])
    row = conn.execute(
        "SELECT inferred FROM entities WHERE canonical_name = 'Астарион'").fetchone()
    assert row["inferred"] == 0
    assert conn.execute("SELECT COUNT(*) FROM entities WHERE canonical_name = 'Астарион'").fetchone()[0] == 1
