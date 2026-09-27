import json
from pathlib import Path

from extraction_pipeline.reorganize_output import reorganize


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def test_reorganize_moves_old_layout_into_process_and_result(tmp_path: Path):
    out = tmp_path
    _write(out / "characters" / "note.chunk-0.json", {"entities": [{"name": "Baron Vex"}]})
    _write(out / "events" / "note.chunk-0.json", {"entities": [{"summary": "something happened"}]})
    _write(out / "merged" / "characters" / "note.json", {"entities": [{"name": "Baron Vex"}]})
    _write(out / "merged" / "events" / "note.json", {"entities": [{"summary": "something happened"}]})
    _write(out / "name_groups.json", {"groups": [{"names": ["Baron Vex"], "confidence": "high"}]})
    (out / "entity_names.txt").write_text("Baron Vex\n", encoding="utf-8")
    (out / "RUN_SUMMARY.md").write_text("# summary\n", encoding="utf-8")
    _write(out / "combined" / "characters.json", {"entities": [{"name": "Baron Vex"}]})

    reorganize(out)

    assert (out / "process" / "characters" / "note.chunk-0.json").exists()
    assert (out / "process" / "events" / "note.chunk-0.json").exists()
    assert (out / "process" / "merged" / "characters" / "note.json").exists()
    assert (out / "process" / "name_groups.json").exists()
    assert (out / "process" / "entity_names.txt").exists()
    assert (out / "result" / "RUN_SUMMARY.md").exists()
    assert not (out / "characters").exists()
    assert not (out / "combined").exists()

    # result/ regenerated from the moved files, now including events too
    chars = json.loads((out / "result" / "characters.json").read_text(encoding="utf-8"))
    assert chars["entities"][0]["name"] == "Baron Vex"
    events = json.loads((out / "result" / "events.json").read_text(encoding="utf-8"))
    assert events["entities"][0]["summary"] == "something happened"


def test_reorganize_is_a_noop_on_an_already_migrated_folder(tmp_path: Path):
    out = tmp_path
    _write(out / "process" / "merged" / "characters" / "note.json", {"entities": [{"name": "Baron Vex"}]})
    _write(out / "process" / "name_groups.json", {"groups": [{"names": ["Baron Vex"], "confidence": "high"}]})

    reorganize(out)  # must not raise on a folder with nothing old-layout to move

    assert (out / "result" / "characters.json").exists()


def test_reorganize_skips_result_regeneration_when_prerequisites_missing(tmp_path: Path):
    out = tmp_path
    _write(out / "characters" / "note.chunk-0.json", {"entities": [{"name": "Baron Vex"}]})

    reorganize(out)  # no merged/ or name_groups.json yet — must not raise

    assert (out / "process" / "characters" / "note.chunk-0.json").exists()
    assert not (out / "result" / "characters.json").exists()


def test_reorganize_merges_old_layout_into_an_already_populated_process_dir(tmp_path: Path):
    """A newer run (already in the current layout) shares this output
    folder with an older run still sitting flat — e.g. loreNotes already
    wrote process/characters/, and chapters/ is still old-layout
    characters/. Moving the old folder in must merge with, not nest
    inside, the folder that's already there."""
    out = tmp_path
    _write(out / "process" / "characters" / "new_note.chunk-0.json", {"entities": [{"name": "Newer Note"}]})
    _write(out / "characters" / "old_note.chunk-0.json", {"entities": [{"name": "Older Note"}]})

    reorganize(out)

    assert (out / "process" / "characters" / "new_note.chunk-0.json").exists()
    assert (out / "process" / "characters" / "old_note.chunk-0.json").exists()
    assert not (out / "process" / "characters" / "characters").exists()  # would mean it nested instead of merging
    assert not (out / "characters").exists()


def test_reorganize_never_overwrites_a_newer_result_run_summary(tmp_path: Path):
    out = tmp_path
    (out / "result").mkdir(parents=True)
    (out / "result" / "RUN_SUMMARY.md").write_text("# newer run\n", encoding="utf-8")
    (out / "RUN_SUMMARY.md").write_text("# older run\n", encoding="utf-8")

    reorganize(out)

    assert (out / "result" / "RUN_SUMMARY.md").read_text(encoding="utf-8") == "# newer run\n"
    assert (out / "RUN_SUMMARY.md").exists()  # left in place, not silently discarded
