from pathlib import Path

import pytest

from world_index import worlds as registry


def test_registry_path_uses_env_override(monkeypatch, tmp_path):
    monkeypatch.setenv("WORLD_REGISTRY", str(tmp_path / "custom.json"))
    assert registry.registry_path() == tmp_path / "custom.json"


def test_registry_path_defaults_to_home_dir(monkeypatch):
    monkeypatch.delenv("WORLD_REGISTRY", raising=False)
    assert registry.registry_path() == registry.DEFAULT_REGISTRY_PATH


def test_load_registry_missing_file_is_empty(tmp_path):
    assert registry.load_registry(tmp_path / "nope.json") == {}


def test_save_then_load_round_trips(tmp_path):
    path = tmp_path / "worlds.json"
    entry = {"vault": "D:/a", "out": "D:/a/Context"}
    registry.save_registry({"A": entry}, path)
    assert registry.load_registry(path) == {"A": entry}


def test_add_world_adds_and_preserves_existing(tmp_path):
    path = tmp_path / "worlds.json"
    registry.save_registry({"A": {"vault": "D:/a", "out": "D:/a/Context"}}, path)

    result = registry.add_world("B", Path("D:/b"), Path("D:/b/Context"), path=path)

    assert result["A"] == {"vault": "D:/a", "out": "D:/a/Context"}
    assert result["B"] == {"vault": str(Path("D:/b")), "out": str(Path("D:/b/Context"))}
    assert registry.load_registry(path) == result


def test_add_world_overwrites_same_name(tmp_path):
    path = tmp_path / "worlds.json"
    registry.save_registry({"A": {"vault": "D:/old", "out": "D:/old/Context"}}, path)

    result = registry.add_world("A", Path("D:/new"), Path("D:/new/Context"), path=path)

    assert result == {"A": {"vault": str(Path("D:/new")), "out": str(Path("D:/new/Context"))}}


def test_remove_world(tmp_path):
    path = tmp_path / "worlds.json"
    a, b = {"vault": "D:/a", "out": "D:/a/C"}, {"vault": "D:/b", "out": "D:/b/C"}
    registry.save_registry({"A": a, "B": b}, path)

    result = registry.remove_world("A", path)

    assert result == {"B": b}
    assert registry.load_registry(path) == {"B": b}


def test_remove_world_not_present_is_a_no_op(tmp_path):
    path = tmp_path / "worlds.json"
    entry = {"vault": "D:/a", "out": "D:/a/C"}
    registry.save_registry({"A": entry}, path)

    assert registry.remove_world("Nonexistent", path) == {"A": entry}


# ---------------- WorldPaths ----------------

def test_world_paths_derives_every_path_from_the_output_root():
    p = registry.WorldPaths(Path("D:/vault"), Path("D:/vault/Context"))
    out = Path("D:/vault/Context")

    assert p.root == out
    assert p.process == out / "process"
    assert p.merged == out / "process" / "merged"
    assert p.name_groups == out / "process" / "name_groups.json"
    assert p.result == out / "result"
    assert p.db == out / "world.db"
    # build.py writes backups as a sibling of the database it replaces
    assert p.backup == p.db.parent / "backup"


def test_everything_hangs_off_the_output_root():
    p = registry.WorldPaths(Path("D:/v"), Path("D:/v/Context"))
    root = Path("D:/v/Context")

    assert p.root == root
    assert p.process == root / "process"
    assert p.merged == root / "process" / "merged"
    assert p.name_groups == root / "process" / "name_groups.json"
    assert p.result == root / "result"
    assert p.db == root / "world.db"


# ---------------- sources a rebuild reads ----------------

def test_a_plain_world_builds_from_its_own_result_folder():
    entry = {"vault": "D:/v", "out": "D:/v/Context"}
    assert registry.entry_sources(entry) == [(Path("D:/v/Context/result"), "canon")]


def test_extra_source_folders_are_remembered_with_their_layer():
    entry = {
        "vault": "D:/v", "out": "D:/v/Context",
        "sources": [{"path": "D:/v/Context/Player_Journal/result", "layer": "account"}],
    }
    assert registry.entry_sources(entry) == [
        (Path("D:/v/Context/result"), "canon"),
        (Path("D:/v/Context/Player_Journal/result"), "account"),
    ]


def test_add_world_records_extra_sources(tmp_path):
    path = tmp_path / "worlds.json"
    result = registry.add_world(
        "T", Path("D:/v"), Path("D:/v/Context"),
        sources=[{"path": Path("D:/v/Context/Player_Journal/result"), "layer": "account"}], path=path,
    )
    assert result["T"]["sources"] == [
        {"path": str(Path("D:/v/Context/Player_Journal/result")), "layer": "account"}
    ]


def test_add_world_omits_empty_sources(tmp_path):
    path = tmp_path / "worlds.json"
    result = registry.add_world("S", Path("D:/v"), Path("D:/v/Context"), path=path)
    assert result["S"] == {"vault": str(Path("D:/v")), "out": str(Path("D:/v/Context"))}


def test_a_legacy_entry_has_no_sources_to_build_from():
    # A bare database path predates output folders entirely.
    assert registry.entry_sources("D:/old/world.db") == []


# ---------------- resolving which database to query ----------------

def _registry(tmp_path, worlds: dict) -> Path:
    path = tmp_path / "worlds.json"
    registry.save_registry(worlds, path)
    return path


def test_resolve_db_uses_the_only_registered_world(tmp_path):
    path = _registry(tmp_path, {"only": {"vault": "D:/v", "out": "D:/v/Context"}})
    assert registry.resolve_db(path=path) == Path("D:/v/Context/world.db")


def test_resolve_db_needs_a_name_when_several_are_registered(tmp_path):
    path = _registry(tmp_path, {
        "a": {"vault": "D:/a", "out": "D:/a/C"}, "b": {"vault": "D:/b", "out": "D:/b/C"},
    })
    with pytest.raises(registry.WorldLookupError, match="more than one"):
        registry.resolve_db(path=path)
    assert registry.resolve_db("b", path=path) == Path("D:/b/C/world.db")


def test_resolve_db_names_the_registered_worlds_when_asked_for_an_unknown_one(tmp_path):
    path = _registry(tmp_path, {"a": {"vault": "D:/a", "out": "D:/a/C"}})
    with pytest.raises(registry.WorldLookupError, match="unknown world 'nope'.*registered: a"):
        registry.resolve_db("nope", path=path)


def test_resolve_db_on_a_machine_with_nothing_registered(monkeypatch, tmp_path):
    # The point of removing the baked-in default: on a fresh machine this
    # has to say "nothing is registered", not hand back a path that only
    # ever existed on the author's computer.
    monkeypatch.delenv("WORLD_DB", raising=False)
    with pytest.raises(registry.WorldLookupError, match="no worlds registered"):
        registry.resolve_db(path=tmp_path / "absent.json")


def test_world_db_env_still_works_with_no_registry(monkeypatch, tmp_path):
    # How a single-world setup worked before the registry existed.
    monkeypatch.setenv("WORLD_DB", "D:/legacy/world.db")
    assert registry.available_dbs(tmp_path / "absent.json") == {"default": Path("D:/legacy/world.db")}
    assert registry.resolve_db(path=tmp_path / "absent.json") == Path("D:/legacy/world.db")


def test_the_registry_wins_over_the_env_var(monkeypatch, tmp_path):
    monkeypatch.setenv("WORLD_DB", "D:/legacy/world.db")
    path = _registry(tmp_path, {"real": {"vault": "D:/v", "out": "D:/v/Context"}})
    assert registry.resolve_db(path=path) == Path("D:/v/Context/world.db")


# ---------------- entry forms ----------------

def test_entry_paths_reads_the_two_path_form():
    paths = registry.entry_paths({"vault": "D:/v", "out": "D:/v/Context"})
    assert paths == registry.WorldPaths(Path("D:/v"), Path("D:/v/Context"))


def test_entry_paths_is_none_for_a_legacy_db_only_entry():
    # Nothing to derive from: these predate the registry knowing about
    # vault/out, so the dashboard has to ask for both before using them.
    assert registry.entry_paths("D:/old/world.db") is None


def test_entry_db_derives_from_the_output_root():
    assert registry.entry_db({"vault": "D:/v", "out": "D:/v/Context"}) == Path("D:/v/Context/world.db")


def test_entry_db_still_reads_a_legacy_db_only_entry():
    assert registry.entry_db("D:/old/world.db") == Path("D:/old/world.db")


def test_db_paths_mixes_both_forms(tmp_path):
    path = tmp_path / "worlds.json"
    registry.save_registry({"new": {"vault": "D:/v", "out": "D:/v/Context"}, "old": "D:/old/world.db"}, path)

    assert registry.db_paths(path) == {
        "new": Path("D:/v/Context/world.db"),
        "old": Path("D:/old/world.db"),
    }
