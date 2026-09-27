import json
from pathlib import Path

from extraction_pipeline.list_names import collect_names


def test_collect_names_finds_names_across_files_and_counts_occurrences(tmp_path: Path):
    (tmp_path / "characters").mkdir()
    (tmp_path / "characters" / "a.chunk-0.json").write_text(
        json.dumps({"entities": [{"name": "Baron Vex"}, {"name": "Mira"}]}), encoding="utf-8",
    )
    (tmp_path / "characters" / "a.chunk-1.json").write_text(
        json.dumps({"entities": [{"name": "Baron Vex"}]}), encoding="utf-8",
    )

    names = collect_names(tmp_path)

    assert set(names) == {"Baron Vex", "Mira"}
    assert len(names["Baron Vex"]) == 2
    assert len(names["Mira"]) == 1


def test_collect_names_ignores_entities_without_a_name_field(tmp_path: Path):
    (tmp_path / "events").mkdir()
    (tmp_path / "events" / "a.chunk-0.json").write_text(
        json.dumps({"entities": [{"summary": "the ambush begins"}]}), encoding="utf-8",
    )

    assert collect_names(tmp_path) == {}


def test_collect_names_ignores_non_envelope_json_like_quarantine_files(tmp_path: Path):
    (tmp_path / "_quarantine").mkdir()
    (tmp_path / "_quarantine" / "a.chunk-0.json").write_text(
        json.dumps({"note_path": "a.md", "prompt": "...", "raw_response": "not json"}), encoding="utf-8",
    )

    assert collect_names(tmp_path) == {}


def test_names_that_only_a_reference_mentions_are_collected(tmp_path: Path):
    # world_index.build resolves these against the alias index and invents an
    # entity for anything it can't match, so they must be offered for grouping
    # — otherwise "Неронвейном" can never be grouped with "Неронвейн".
    (tmp_path / "events").mkdir()
    (tmp_path / "events" / "a.json").write_text(json.dumps({"entities": [
        {"summary": "Совет собрался", "participants": ["Неронвейном", "Барука Айронхайда"]},
    ]}, ensure_ascii=False), encoding="utf-8")
    (tmp_path / "threads").mkdir()
    (tmp_path / "threads" / "b.json").write_text(json.dumps({"entities": [
        {"description": "Кто предал совет?", "raised_by": "Каладвен", "involves": ["Неронвейном"]},
    ]}, ensure_ascii=False), encoding="utf-8")
    (tmp_path / "relationships").mkdir()
    (tmp_path / "relationships" / "c.json").write_text(json.dumps({"entities": [
        {"from": "Каладвен", "to": "Неронвейном", "nature": "враг"},
    ]}, ensure_ascii=False), encoding="utf-8")

    names = collect_names(tmp_path)
    assert "Неронвейном" in names
    assert "Барука Айронхайда" in names
    assert "Каладвен" in names
    # every file that mentioned it, so the report still says where it came from
    assert len(names["Неронвейном"]) == 3
