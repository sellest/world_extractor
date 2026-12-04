"""`world update` and the management CLI: the whole pipeline without the
dashboard, resumable, and the same commands an agent runs."""
import json
import shutil
import sqlite3
import sys
from pathlib import Path

import pytest

from extraction_pipeline.config import Settings
from extraction_pipeline.providers import FakeClient
from world_index import update as wu
from world_index import worlds

FIXTURES = Path(__file__).parent / "fixtures" / "vault"
CHARACTER_RESPONSE = json.dumps({"entities": [
    {"name": "Baron Vex", "aliases": [], "role": "baron", "facts": ["Baron Vex smiled warmly"]}]})


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A registered world over a copy of the fixture vault, with name
    grouping (a paid frontier-model call) replaced by an empty grouping."""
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
        prompts_dir=Path(__file__).parent.parent / "prompts"))


def _update(client, **kwargs) -> dict:
    return wu.update("Test", _settings(), schemas=["characters"], client=client, **kwargs)


def test_update_runs_every_step_and_builds_the_world(world):
    client = FakeClient([CHARACTER_RESPONSE] * 20)
    state = _update(client)

    assert state["status"] == "completed" and state["next_step"] == len(wu.STEPS)
    assert list(state["summary"]) == list(wu.STEPS)
    conn = sqlite3.connect(world.db)
    assert conn.execute("SELECT kind FROM entities WHERE canonical_name = 'Baron Vex'").fetchone() == ("character",)
    conn.close()
    assert wu.load_state(world)["last_completed"]


def test_estimate_counts_what_is_left_without_calling_a_model(world):
    before = wu.estimate("Test", _settings(), schemas=["characters"])
    assert before["to_extract"] == before["units"] > 0 and before["characters"] > 0
    _update(FakeClient([CHARACTER_RESPONSE] * 20))
    after = wu.estimate("Test", _settings(), schemas=["characters"])
    assert after["to_extract"] == 0


def test_a_failed_step_is_resumed_without_redoing_the_ones_before(world, monkeypatch):
    def broken(*_args, **_kwargs):
        raise RuntimeError("disk full")

    combine_all = wu.combine_entities.combine_all
    monkeypatch.setattr(wu.combine_entities, "combine_all", broken)
    with pytest.raises(RuntimeError, match="disk full"):
        _update(FakeClient([CHARACTER_RESPONSE] * 20))
    state = wu.load_state(world)
    assert state["status"] == "failed" and state["next_step"] == 3 and state["error"] == "disk full"

    # only this patch: undo() would also drop WORLD_REGISTRY and reach the real registry
    monkeypatch.setattr(wu.combine_entities, "combine_all", combine_all)
    # a client that would fail if extraction ran again
    resumed = wu.update("Test", _settings(), schemas=["characters"], client=FakeClient([]))
    assert resumed["status"] == "completed"
    assert world.db.is_file()


def test_a_stop_file_stops_before_the_next_step(world, tmp_path):
    stop = tmp_path / "stop"

    def on_step(index, _label):
        if index == 1:
            stop.write_bytes(b"")

    with pytest.raises(wu.UpdateStopped):
        _update(FakeClient([CHARACTER_RESPONSE] * 20), stop_path=stop, on_step=on_step)
    state = wu.load_state(world)
    assert state["status"] == "stopped" and state["next_step"] == 2


def test_changed_options_start_over(world):
    _update(FakeClient([CHARACTER_RESPONSE] * 20))
    state = wu.load_state(world)
    state.update(status="failed", next_step=4)
    wu.state_path(world).write_text(json.dumps(state), encoding="utf-8")

    calls = FakeClient([CHARACTER_RESPONSE] * 20)
    wu.update("Test", _settings(), schemas=["characters"], layer="account", client=calls)
    assert calls.calls  # a different layer is a different extraction


def test_source_changes_and_scope_change_the_signature(tmp_path):
    folder = tmp_path / "Journal"
    folder.mkdir()
    note = folder / "note.md"
    note.write_text("original", encoding="utf-8")
    original = wu.source_signature(tmp_path, ["Journal"], {"model": "one"})
    assert original != wu.source_signature(tmp_path, ["Journal"], {"model": "two"})
    (tmp_path / "other.md").write_text("not selected", encoding="utf-8")
    assert original == wu.source_signature(tmp_path, ["Journal"], {"model": "one"})
    note.write_text("changed contents", encoding="utf-8")
    assert original != wu.source_signature(tmp_path, ["Journal"], {"model": "one"})


def test_running_a_step_by_hand_discards_a_partial_checkpoint_but_keeps_the_last_success(world):
    world.process.mkdir(parents=True)
    wu.state_path(world).write_text(json.dumps(
        {"status": "failed", "next_step": 4, "last_completed": "yesterday"}), encoding="utf-8")
    wu.invalidate(world)
    assert wu.load_state(world) == {"status": "idle", "next_step": 0, "summary": {}, "last_completed": "yesterday"}


def test_an_unknown_world_is_named_in_the_error(world):
    with pytest.raises(ValueError, match="unknown world 'Nope'; registered: Test"):
        wu.update("Nope", _settings())


# ---------------- the CLI ----------------

def _cli(monkeypatch, capsys, *argv) -> tuple[int, str, str]:
    from world_index import cli

    monkeypatch.setattr(sys, "argv", ["world", *argv])
    with pytest.raises(SystemExit) as exit_info:
        cli.main()
    out = capsys.readouterr()
    return exit_info.value.code, out.out, out.err


def test_cli_creates_lists_and_refuses_to_overwrite_a_world(world, monkeypatch, capsys, tmp_path):
    notes = tmp_path / "other-notes"
    notes.mkdir()
    code, out, _ = _cli(monkeypatch, capsys, "create", "Other", "--notes", str(notes), "--out", str(tmp_path / "o"))
    assert code == 0 and "registered 'Other'" in out
    code, _, err = _cli(monkeypatch, capsys, "create", "Other", "--notes", str(notes), "--out", str(tmp_path / "o"))
    assert code == 1 and "--replace" in err

    code, out, _ = _cli(monkeypatch, capsys, "worlds")
    assert "- Other:" in out and "- Test:" in out and "not built yet" in out


def test_cli_types_lists_and_copies_the_defaults(world, monkeypatch, capsys):
    code, out, _ = _cli(monkeypatch, capsys, "types", "--world", "Test")
    assert code == 0 and "- characters (kind character, named)" in out and "the defaults" in out
    _cli(monkeypatch, capsys, "types", "--world", "Test", "--init")
    assert (world.out / "entity_types.yaml").is_file()


def test_cli_estimate_needs_no_model(world, monkeypatch, capsys):
    code, out, _ = _cli(monkeypatch, capsys, "update", "--world", "Test", "--schema", "characters", "--estimate")
    assert code == 0 and "units to extract" in out


def test_cli_fix_and_query_a_built_world(world, monkeypatch, capsys):
    _update(FakeClient([CHARACTER_RESPONSE] * 20))

    code, out, _ = _cli(monkeypatch, capsys, "fix", "set-field", "role", "tyrant", "--name", "Baron Vex",
                        "--world", "Test")
    assert code == 0 and "saved correction #1" in out
    code, out, _ = _cli(monkeypatch, capsys, "who", "Baron Vex", "--world", "Test")
    assert "tyrant" in out
    code, out, _ = _cli(monkeypatch, capsys, "fix", "list", "--world", "Test")
    assert "#1 [applied] set role of Baron Vex" in out
    code, _, err = _cli(monkeypatch, capsys, "fix", "rename", "X", "--name", "Nobody", "--world", "Test")
    assert code == 1 and "no entity" in err

    # kinds are whatever the world was built with
    code, _, err = _cli(monkeypatch, capsys, "list", "--kind", "dragon", "--world", "Test")
    assert code == 1 and "this world has ['character']" in err
