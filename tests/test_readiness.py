from pathlib import Path

from extraction_pipeline.control.readiness import action_readiness, world_form_issue, world_badge_state
from world_index.worlds import WorldPaths


def test_no_world_blocks_actions_even_with_a_model():
    reasons = action_readiness(None, selected=False, model_ready=True)
    assert all("Select a world" in reason for reason in reasons.values())


def test_unsaved_edits_block_pipeline_actions(tmp_path):
    reasons = action_readiness(WorldPaths(tmp_path, tmp_path / "out"), selected=True, model_ready=True, editing=True)
    assert all("Save or cancel" in reason for reason in reasons.values())


def test_saved_world_can_extract_but_must_extract_before_building(tmp_path):
    reasons = action_readiness(WorldPaths(tmp_path, tmp_path / "out"), selected=True, model_ready=True)
    assert reasons["extract"] is None
    assert "Run extraction" in reasons["run_all"]
    assert "Build the database" in reasons["query"]


def test_model_setup_is_required_for_extraction_but_not_mechanical_builds(tmp_path):
    paths = WorldPaths(tmp_path, tmp_path / "out")
    paths.process.mkdir(parents=True)
    reasons = action_readiness(paths, selected=True, model_ready=False)
    assert "System" in reasons["extract"]
    assert reasons["run_all"] is None


def test_pdf_conversion_blocks_extraction_until_the_selected_pdf_is_ready(tmp_path):
    paths = WorldPaths(tmp_path, tmp_path / "out")
    assert "Convert" in action_readiness(paths, selected=True, model_ready=True, pdf_ready=False)["extract"]
    assert action_readiness(paths, selected=True, model_ready=True, pdf_ready=True)["extract"] is None


def test_stage_actions_unlock_when_their_inputs_exist(tmp_path):
    paths = WorldPaths(tmp_path, tmp_path / "out")
    paths.merged.mkdir(parents=True)
    reasons = action_readiness(paths, selected=True, model_ready=True)
    assert reasons["merge"] is None and reasons["group"] is None
    assert "Group names" in reasons["combine"]
    paths.name_groups.write_text('{"groups": []}', encoding="utf-8")
    paths.result.mkdir()
    paths.db.touch()
    assert all(v is None for v in action_readiness(paths, selected=True, model_ready=True).values())


def test_a_missing_notes_folder_blocks_a_saved_world(tmp_path):
    reasons = action_readiness(WorldPaths(tmp_path / "missing", tmp_path / "out"), selected=True, model_ready=True)
    assert all("notes folder is missing" in v for v in reasons.values())


def test_form_requires_name_and_existing_notes_folder_but_can_create_output(tmp_path):
    assert "name" in world_form_issue("", tmp_path, tmp_path / "new-out")
    assert "existing notes" in world_form_issue("World", tmp_path / "missing", tmp_path / "new-out")
    assert "output" in world_form_issue("World", tmp_path, None)
    assert world_form_issue("World", tmp_path, tmp_path / "new-out") is None
    file = tmp_path / "file"
    file.touch()
    assert "not a file" in world_form_issue("World", tmp_path, file)


def test_world_badge_is_grey_without_a_selection(tmp_path):
    paths = WorldPaths(tmp_path, tmp_path / "out")
    paths.out.mkdir()
    paths.db.touch()
    text, color, _ = world_badge_state(None, paths)
    assert text == "Active World: none" and "grey" in color


def test_world_badge_remains_yellow_for_empty_output_or_metadata(tmp_path):
    paths = WorldPaths(tmp_path, tmp_path / "out")
    paths.process.mkdir(parents=True)
    paths.name_groups.write_text('{"groups": []}', encoding="utf-8")
    quarantine = paths.process / "_quarantine" / "characters"
    quarantine.mkdir(parents=True)
    (quarantine / "failed.chunk-0.json").touch()
    text, color, _ = world_badge_state("Demo", paths)
    assert text == "Active World: Demo" and "yellow" in color


def test_world_badge_turns_green_when_extraction_output_appears(tmp_path):
    paths = WorldPaths(tmp_path, tmp_path / "out")
    output = paths.process / "characters" / "Journal" / "note.chunk-0.json"
    output.parent.mkdir(parents=True)
    assert "yellow" in world_badge_state("Demo", paths)[1]
    output.touch()
    text, color, detail = world_badge_state("Demo", paths)
    assert text == "Active World: Demo" and "green" in color
    assert "Build the database" in detail


def test_database_only_world_is_green(tmp_path):
    db = tmp_path / "world.db"
    db.touch()
    assert "green" in world_badge_state("Legacy", None, db)[1]
