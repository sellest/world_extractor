"""Pointing a world at other folders: `world edit` and the dashboard's Change
folders dialog. The results folder holds the extraction cache, so it moves
along by default."""
import json
import shutil
import sys
from pathlib import Path

import pytest

from extraction_pipeline.config import Settings
from extraction_pipeline.providers import FakeClient
from world_index import manage, worlds
from world_index import update as wu

FIXTURES = Path(__file__).parent / "fixtures" / "vault"
RESPONSE = json.dumps({"entities": [{"name": "Baron Vex", "aliases": [], "role": "baron",
                                     "facts": ["Baron Vex smiled warmly"]}]})


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("WORLD_REGISTRY", str(tmp_path / "worlds.json"))
    vault = tmp_path / "vault"
    shutil.copytree(FIXTURES, vault)
    (tmp_path / "journal").mkdir()  # an extra result folder the world remembers
    worlds.add_world("Test", vault, tmp_path / "out", [{"path": tmp_path / "journal", "layer": "account"}])

    def group(_merged, out, _settings, _fields=None):
        out.write_text(json.dumps({"groups": []}), encoding="utf-8")
        return {"groups": []}

    monkeypatch.setattr(wu.group_names, "ensure_frontier_groups", group)
    return worlds.entry_paths(worlds.load_registry()["Test"])


def _update(client) -> dict:
    settings = Settings.model_validate(dict(
        vault_path=".", output_path=".", model="test-model", max_chunk_chars=400, min_note_chars=50,
        prompts_dir=Path(__file__).parent.parent / "prompts"))
    return wu.update("Test", settings, schemas=["characters"], client=client)


def _entry():
    return worlds.load_registry()["Test"]


def test_moved_results_keep_the_cache_and_the_world_keeps_its_sources(world, tmp_path):
    _update(FakeClient([RESPONSE] * 20))
    new = tmp_path / "elsewhere" / "results"
    assert manage.edit_world("Test", out=new) == ["moved"]
    assert (new / "world.db").is_file() and not any(world.out.iterdir())
    assert worlds.entry_paths(_entry()).out == new.resolve()
    assert _entry()["sources"] == [{"path": str(tmp_path / "journal"), "layer": "account"}]

    client = FakeClient([])  # any model call would fail: everything must come from the moved cache
    assert _update(client)["status"] == "completed"


def test_a_folder_already_holding_results_is_used_as_it_is(world, tmp_path):
    _update(FakeClient([RESPONSE] * 20))
    moved_by_hand = tmp_path / "by-hand"
    shutil.copytree(world.out, moved_by_hand)
    assert manage.edit_world("Test", out=moved_by_hand) == ["reused"]
    assert (world.out / "world.db").is_file()  # nothing touched in the old folder


def test_not_moving_leaves_the_results_and_says_what_it_costs(world, tmp_path):
    _update(FakeClient([RESPONSE] * 20))
    assert manage.edit_world("Test", out=tmp_path / "fresh", move=False) == ["left"]
    assert (world.out / "world.db").is_file() and (tmp_path / "fresh").is_dir()


def test_refusals(world, tmp_path):
    _update(FakeClient([RESPONSE] * 20))
    busy = tmp_path / "busy"
    busy.mkdir()
    (busy / "something.txt").write_text("x", encoding="utf-8")
    with pytest.raises(ValueError, match="not empty"):
        manage.edit_world("Test", out=busy)
    with pytest.raises(ValueError, match="inside the old one"):
        manage.edit_world("Test", out=world.out / "sub")
    with pytest.raises(ValueError, match="no notes folder"):
        manage.edit_world("Test", notes=tmp_path / "missing")
    with pytest.raises(ValueError, match="unknown world"):
        manage.edit_world("Nope", out=busy)
    assert worlds.entry_paths(_entry()).out == world.out  # nothing changed


def test_new_notes_folder_alone(world, tmp_path):
    other = tmp_path / "other-notes"
    shutil.copytree(FIXTURES, other)
    assert manage.edit_world("Test", notes=other) == ["notes"]
    assert worlds.entry_paths(_entry()).vault == other.resolve()


def test_cli_edit(world, tmp_path, monkeypatch, capsys):
    from world_index import cli

    def run(*argv):
        monkeypatch.setattr(sys, "argv", ["world", *argv])
        with pytest.raises(SystemExit) as exit_info:
            cli.main()
        return exit_info.value.code, capsys.readouterr()

    code, out = run("edit", "Test")
    assert code == 1 and "--notes" in out.err
    _update(FakeClient([RESPONSE] * 20))
    code, out = run("edit", "Test", "--out", str(tmp_path / "new"))
    assert code == 0 and "moved the results" in out.out
