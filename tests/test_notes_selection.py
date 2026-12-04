"""The notes a world reads: chosen per folder or note, remembered with the
world, each folder with its layer, and followed by `world update`."""
import json
import shutil
import sqlite3
import sys
from pathlib import Path

import pytest

from extraction_pipeline.config import Settings
from extraction_pipeline.providers import FakeClient
from world_index import manage, notes_selection as ns
from world_index import update as wu
from world_index import worlds

FIXTURES = Path(__file__).parent / "fixtures" / "vault"
RESPONSE = json.dumps({"entities": [
    {"name": "Baron Vex", "aliases": [], "role": "baron", "facts": ["Baron Vex smiled warmly"]}]})
NOTES = ["a.md", "Templates/t.md", "lore/x.md", "lore/y.md", "lore/deep/z.md", "journal/1.md"]


def test_default_reads_everything_but_excluded_folders():
    state = ns.resolve({"include": {}, "layers": {}}, NOTES, ["Templates"])
    assert [n for n in NOTES if state[n]["selected"]] == ["a.md", "lore/x.md", "lore/y.md", "lore/deep/z.md",
                                                           "journal/1.md"]
    assert {s["layer"] for s in state.values()} == {"canon"}


def test_rules_stay_minimal_and_new_notes_follow_their_folder():
    data = {"include": {}, "layers": {}}
    data = ns.include(data, NOTES, "lore", False, ["Templates"])
    data = ns.include(data, NOTES, "lore/deep/z.md", True, ["Templates"])
    data = ns.include(data, NOTES, "Templates", True, ["Templates"])
    assert data["include"] == {"lore": False, "lore/deep": True, "Templates": True}
    data = ns.set_layer(data, NOTES, "journal", "account")
    assert data["layers"] == {"journal": "account"}

    state = ns.resolve(data, NOTES + ["lore/new.md", "journal/2.md"], ["Templates"])
    assert not state["lore/new.md"]["selected"] and state["journal/2.md"]["layer"] == "account"
    assert ns.by_layer(data, NOTES, ["Templates"]) == {
        "canon": ["a.md", "Templates/t.md", "lore/deep/z.md"], "account": ["journal/1.md"]}

    with pytest.raises(ValueError, match="no notes at 'nowhere'"):
        ns.include(data, NOTES, "nowhere", True, [])
    with pytest.raises(ValueError, match="unknown layer"):
        ns.set_layer(data, NOTES, "lore", "plan")


def test_the_tree_counts_each_folder():
    data = ns.set_layer({"include": {}, "layers": {}}, NOTES, "journal", "account")
    tree = ns.tree(data, NOTES, ["Templates"])
    assert (tree["selected"], tree["total"]) == (5, 6)
    folders = {f["name"]: f for f in tree["folders"]}
    assert list(folders) == ["journal", "lore", "Templates"]
    assert (folders["lore"]["selected"], folders["lore"]["total"]) == (3, 3)
    assert folders["Templates"]["selected"] == 0
    assert folders["journal"]["layer"] == "account" and folders["lore"]["layer"] == "canon"
    assert [n["name"] for n in folders["lore"]["notes"]] == ["x.md", "y.md"]


# ---------------- with a real world ----------------

@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("WORLD_REGISTRY", str(tmp_path / "worlds.json"))
    vault = tmp_path / "vault"
    shutil.copytree(FIXTURES, vault)
    worlds.add_world("Test", vault, tmp_path / "out")

    def group(_merged, out, _settings, _fields=None):
        out.write_text(json.dumps({"groups": []}), encoding="utf-8")
        return {"groups": []}

    monkeypatch.setattr(wu.group_names, "ensure_frontier_groups", group)
    return worlds.entry_paths(worlds.load_registry()["Test"])


def _settings() -> Settings:
    return Settings.model_validate(dict(
        vault_path=".", output_path=".", model="test-model", max_chunk_chars=400, min_note_chars=50,
        prompts_dir=Path(__file__).parent.parent / "prompts", exclude_dirs=["player"]))


def _update(client, **kwargs) -> dict:
    return wu.update("Test", _settings(), schemas=["characters"], client=client, **kwargs)


def _layers(db: Path) -> dict[str, str]:
    conn = sqlite3.connect(db)
    try:
        return dict(conn.execute("SELECT DISTINCT note_path, layer FROM facts"))
    finally:
        conn.close()


def test_update_follows_the_choice_and_unticking_is_free_to_undo(world):
    exclude = _settings().exclude_dirs
    manage.change_notes("Test", exclude, include=["player"], layers=[("player", "account")])
    _update(FakeClient([RESPONSE] * 20))
    layers = _layers(world.db)
    assert layers["player/journal.md"] == "account" and layers["normal.md"] == "canon"

    manage.change_notes("Test", exclude, exclude=["player"])
    state = _update(FakeClient([]))  # nothing new to extract
    assert "1 notes left out" in state["summary"]["Extract notes"]
    assert "player/journal.md" not in _layers(world.db)

    manage.change_notes("Test", exclude, include=["player"])
    _update(FakeClient([]))  # its extraction is still in the cache
    assert _layers(world.db)["player/journal.md"] == "account"


def test_estimate_follows_the_choice(world):
    every = wu.estimate("Test", _settings(), schemas=["characters"])
    manage.change_notes("Test", _settings().exclude_dirs, include=["player"])
    more = wu.estimate("Test", _settings(), schemas=["characters"])
    assert more["notes"] == every["notes"] + 1 and isinstance(more["model"], str)


def test_nothing_chosen_is_refused(world):
    manage.change_notes("Test", _settings().exclude_dirs, exclude=[""])
    with pytest.raises(ValueError, match="no notes are selected"):
        _update(FakeClient([]))


def test_a_world_extracted_before_keeps_its_notes_and_layers(world):
    _update(FakeClient([RESPONSE] * 20), folders=["player"], layer="account")
    data, notes = ns.current(world, _settings().exclude_dirs)
    assert ns.by_layer(data, notes, _settings().exclude_dirs) == {"account": ["player/journal.md"]}


def test_note_names_with_glob_characters_are_matched_exactly(world):
    (world.vault / "[draft] baron.md").write_text("Baron Vex smiled warmly at the guests. " * 3, encoding="utf-8")
    (world.vault / "d baron.md").write_text("Baron Vex smiled warmly at the guests. " * 3, encoding="utf-8")
    manage.change_notes("Test", _settings().exclude_dirs, exclude=[""])
    manage.change_notes("Test", _settings().exclude_dirs, include=["[draft] baron.md"])
    assert wu.estimate("Test", _settings(), schemas=["characters"])["notes"] == 1


def test_cli_notes(world, monkeypatch, capsys):
    from world_index import cli

    def run(*argv):
        monkeypatch.setattr(sys, "argv", ["world", *argv])
        with pytest.raises(SystemExit) as exit_info:
            cli.main()
        return exit_info.value.code, capsys.readouterr().out

    code, out = run("notes", "--world", "Test", "--include", "player", "--layer", "player=account", "--files")
    assert code == 0
    assert "player/  1 of 1  [account]" in out and "[x] journal.md" in out
    assert out.strip().endswith("5 of 5 notes selected")
    assert json.loads(ns.path_for(world).read_text(encoding="utf-8"))["layers"] == {"player": "account"}
