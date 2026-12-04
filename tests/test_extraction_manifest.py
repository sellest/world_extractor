"""Repeated world updates must never resurrect retired cache or result files."""
import json
from pathlib import Path

import pytest

from extraction_pipeline.combine_entities import combine_all
from extraction_pipeline.config import Settings
from extraction_pipeline.manifest import load_manifest
from extraction_pipeline.merge import merge_all
from extraction_pipeline.ollama_client import FakeOllamaClient
from extraction_pipeline.runner import run


def setup_world(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    return Settings(
        vault_path=vault, output_path=tmp_path / "out", min_note_chars=0,
        max_chunk_chars=100, prompts_dir=Path(__file__).resolve().parents[1] / "prompts",
    )


def extract(settings, name, **kwargs):
    response = json.dumps({"entities": [{"name": name, "aliases": [], "role": None, "facts": []}]})
    return run(settings, FakeOllamaClient([response] * 100), schemas=["characters"], **kwargs)


def combine(settings):
    root = settings.output_path / "process"
    merge_all(root)
    groups = root / "name_groups.json"
    groups.write_text('{"groups": []}', encoding="utf-8")
    combine_all(root / "merged", groups, settings.output_path / "result")
    data = json.loads((settings.output_path / "result" / "characters.json").read_text(encoding="utf-8"))
    return {entity["name"] for entity in data["entities"]}


def test_shortening_a_note_retires_surplus_chunks_but_preserves_raw_cache(tmp_path):
    settings = setup_world(tmp_path)
    note = settings.vault_path / "note.md"
    note.write_text("Old text.\n\n" * 100, encoding="utf-8")
    extract(settings, "Old character")
    assert combine(settings) == {"Old character"}
    note.write_text("New text.", encoding="utf-8")
    extract(settings, "New character")
    assert (settings.output_path / "process" / "characters" / "note.chunk-1.json").exists()
    assert combine(settings) == {"New character"}


def test_deleting_the_last_note_clears_merged_results_and_layers(tmp_path):
    settings = setup_world(tmp_path)
    note = settings.vault_path / "note.md"
    note.write_text("Old text.", encoding="utf-8")
    extract(settings, "Old character")
    assert combine(settings) == {"Old character"}
    note.unlink()
    extract(settings, "Unused")
    assert combine(settings) == set()
    result = settings.output_path / "result"
    assert json.loads((result / "note_layers.json").read_text(encoding="utf-8")) == {}
    assert not list((settings.output_path / "process" / "merged").rglob("*.json"))


def test_renamed_note_reuses_cache_and_has_only_the_new_source_path(tmp_path):
    settings = setup_world(tmp_path)
    note = settings.vault_path / "old.md"
    note.write_text("Same text.", encoding="utf-8")
    extract(settings, "Character")
    combine(settings)
    note.rename(settings.vault_path / "new.md")
    report = run(settings, FakeOllamaClient([]), schemas=["characters"])
    assert all(unit.skipped_cached for unit in report.units)
    assert combine(settings) == {"Character"}
    layers = json.loads((settings.output_path / "result" / "note_layers.json").read_text(encoding="utf-8"))
    assert layers == {"new.md": "canon"}


def test_scoped_update_keeps_unchanged_unselected_notes(tmp_path):
    settings = setup_world(tmp_path)
    for name in ("one", "two"):
        (settings.vault_path / f"{name}.md").write_text(f"Text {name}.", encoding="utf-8")
    extract(settings, "Existing")
    (settings.vault_path / "one.md").write_text("Changed text.", encoding="utf-8")
    extract(settings, "Updated", only_glob="one.md")
    assert combine(settings) == {"Existing", "Updated"}


def test_failed_new_extraction_cannot_fall_back_to_old_facts(tmp_path):
    settings = setup_world(tmp_path)
    note = settings.vault_path / "note.md"
    note.write_text("Old text.", encoding="utf-8")
    extract(settings, "Old character")
    combine(settings)
    note.write_text("Changed text.", encoding="utf-8")
    report = run(settings, FakeOllamaClient(["not JSON"] * 3), schemas=["characters"])
    assert report.units[0].quarantined
    assert combine(settings) == set()


def test_invalid_vault_does_not_discard_a_previous_manifest(tmp_path):
    settings = setup_world(tmp_path)
    (settings.vault_path / "note.md").write_text("Text.", encoding="utf-8")
    extract(settings, "Character")
    before = load_manifest(settings.output_path / "process")
    with pytest.raises(FileNotFoundError):
        extract(settings.model_copy(update={"vault_path": tmp_path / "missing"}), "Unused")
    assert load_manifest(settings.output_path / "process") == before


def test_changing_source_layer_does_not_reuse_the_old_layer(tmp_path):
    settings = setup_world(tmp_path)
    (settings.vault_path / "note.md").write_text("Same text.", encoding="utf-8")
    extract(settings, "Canon character")
    changed = settings.model_copy(update={"layer": "account"})
    report = extract(changed, "Account character")
    assert not report.units[0].skipped_cached
    assert combine(changed) == {"Account character"}
    layers = json.loads((settings.output_path / "result" / "note_layers.json").read_text(encoding="utf-8"))
    assert layers == {"note.md": "account"}


def test_scoped_update_omits_changed_unselected_notes(tmp_path):
    settings = setup_world(tmp_path)
    for name in ("one", "two"):
        (settings.vault_path / f"{name}.md").write_text(f"Text {name}.", encoding="utf-8")
    extract(settings, "Existing")
    combine(settings)
    for name in ("one", "two"):
        (settings.vault_path / f"{name}.md").write_text(f"Changed text {name}.", encoding="utf-8")
    extract(settings, "Updated", only_glob="one.md")
    assert combine(settings) == {"Updated"}
    assert not (settings.output_path / "process" / "merged" / "characters" / "two.json").exists()


def test_legacy_output_is_adopted_without_reextracting_unchanged_notes(tmp_path):
    settings = setup_world(tmp_path)
    (settings.vault_path / "note.md").write_text("Same text.", encoding="utf-8")
    extract(settings, "Character")
    manifest = settings.output_path / "process" / "extraction_manifest.json"
    manifest.unlink()
    # A corrupt old cache entry should not prevent the valid ones being adopted.
    (settings.output_path / "process" / "characters" / "broken.chunk-0.json").write_text("not JSON", encoding="utf-8")
    report = run(settings, FakeOllamaClient([]), schemas=["characters"])
    assert report.units[0].skipped_cached
    assert combine(settings) == {"Character"}
