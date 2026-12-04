import json
from pathlib import Path

from extraction_pipeline.combine_entities import combine_all, combine_entities, main
from extraction_pipeline import entity_types


def _entity(name, **overrides):
    base = {"name": name, "aliases": [], "role": None, "facts": []}
    base.update(overrides)
    return base


def test_combine_entities_folds_grouped_names_into_one_record():
    entities = [
        _entity("Каладвен", role="капитан", facts=[
            {"quote": "она вела отряд", "verified": True, "note_path": "b.md", "chunk_index": 0},
        ]),
        _entity("Каладвен д’Аранетт", role="капитан", aliases=["полуэльф"], facts=[
            {"quote": "она получила приказ", "verified": True, "note_path": "a.md", "chunk_index": 0},
        ]),
    ]
    groups = [{"names": ["Каладвен", "Каладвен д’Аранетт"], "confidence": "high"}]
    name_to_group = {"Каладвен": 0, "Каладвен д’Аранетт": 0}

    combined = combine_entities(entities, groups, name_to_group)

    assert len(combined) == 1
    entity = combined[0]
    assert entity["name"] == "Каладвен д’Аранетт"  # longest variant wins as canonical
    assert entity["aliases"] == ["Каладвен", "полуэльф"]  # other name variant folded into aliases
    assert entity["role"] == "капитан"  # only one distinct value, no conflict
    assert entity["source_names"] == ["Каладвен", "Каладвен д’Аранетт"]
    assert entity["grouping_confidence"] == "high"
    assert len(entity["facts"]) == 2


def test_combine_entities_keeps_a_role_conflict_visible_as_a_list():
    entities = [
        _entity("A", role="tavern keeper"),
        _entity("B", role="secret cultist"),
    ]
    groups = [{"names": ["A", "B"], "confidence": "medium"}]
    name_to_group = {"A": 0, "B": 0}

    combined = combine_entities(entities, groups, name_to_group)

    assert combined[0]["role"] == ["tavern keeper", "secret cultist"]


def test_combine_entities_treats_an_unknown_name_as_its_own_singleton():
    entities = [_entity("Mystery Guest")]

    combined = combine_entities(entities, groups=[], name_to_group={})

    assert combined == [{
        "name": "Mystery Guest", "aliases": [], "role": None, "facts": [],
        "source_names": ["Mystery Guest"], "grouping_confidence": "single",
    }]


def test_combine_entities_leaves_ungrouped_singleton_names_alone():
    entities = [_entity("Solo")]
    groups = [{"names": ["Solo"], "confidence": "high"}]
    name_to_group = {"Solo": 0}

    combined = combine_entities(entities, groups, name_to_group)

    assert len(combined) == 1
    assert combined[0]["name"] == "Solo"
    assert combined[0]["source_names"] == ["Solo"]
    assert combined[0]["grouping_confidence"] == "high"


def test_main_writes_one_file_per_schema_grouping_named_and_flattening_nameless(tmp_path: Path):
    merged = tmp_path / "merged"
    (merged / "characters").mkdir(parents=True)
    (merged / "events").mkdir(parents=True)
    (merged / "characters" / "note.json").write_text(
        json.dumps({"entities": [_entity("Каладвен"), _entity("Каладвен д’Аранетт")]}), encoding="utf-8",
    )
    (merged / "events" / "note.json").write_text(
        json.dumps({"entities": [{"summary": "something happened"}]}), encoding="utf-8",
    )
    groups_path = tmp_path / "name_groups.json"
    groups_path.write_text(json.dumps({"groups": [
        {"names": ["Каладвен", "Каладвен д’Аранетт"], "confidence": "high"},
    ]}), encoding="utf-8")
    out_dir = tmp_path / "result"

    import sys
    old_argv = sys.argv
    sys.argv = ["combine_entities", "--merged", str(merged), "--groups", str(groups_path), "--out", str(out_dir)]
    try:
        main()
    finally:
        sys.argv = old_argv

    # characters: grouped by name_groups.json into one combined record
    data = json.loads((out_dir / "characters.json").read_text(encoding="utf-8"))
    assert data["entity_count"] == 1
    assert data["entities"][0]["name"] == "Каладвен д’Аранетт"

    # events: no `name` field to group by — just flattened as-is
    events = json.loads((out_dir / "events.json").read_text(encoding="utf-8"))
    assert events["entity_count"] == 1
    assert events["entities"][0]["summary"] == "something happened"


def test_a_facts_position_survives_all_the_way_from_extraction(tmp_path):
    # Nothing between validation and the loader knows about `position` —
    # it rides along inside the fact dict. This is the test that catches
    # a stage that rebuilds fact records instead of passing them through.
    from extraction_pipeline.combine_entities import combine_all
    from extraction_pipeline.merge import merge_all

    process = tmp_path / "process"
    chunk = process / "characters"
    chunk.mkdir(parents=True)
    (chunk / "note.chunk-0.json").write_text(json.dumps({
        "note_path": "sessions/note.md", "note_sha256": "abc123", "schema": "characters",
        "chunk_index": 0, "chunk_total": 1, "model": "m", "prompt_version": "1.6.0",
        "layer": "canon", "generated_at": "2026-01-01T00:00:00Z", "rejected": [], "flags": [],
        "stats": {"entity_count": 1, "quote_checks": 2, "quote_matches": 2,
                  "quote_match_rate": 1.0, "retries": 0, "duration_ms": 1},
        "entities": [{"name": "Ганс", "aliases": [], "role": None, "facts": [
            {"quote": "позже", "verified": True, "position": 900},
            {"quote": "сначала", "verified": True, "position": 100},
        ]}],
    }), encoding="utf-8")

    merge_all(process)
    groups = tmp_path / "name_groups.json"
    groups.write_text(json.dumps({"groups": [{"names": ["Ганс"], "confidence": "high"}]}), encoding="utf-8")
    combine_all(process / "merged", groups, tmp_path / "result")

    facts = json.loads((tmp_path / "result" / "characters.json").read_text(encoding="utf-8"))
    positions = [f["position"] for f in facts["entities"][0]["facts"]]
    assert positions == [900, 100]  # preserved, not reordered — ordering is the query's job


# ---------------- the layer travels with the notes ----------------

def _merged_envelope(tmp_path: Path, note_path: str, layer: str, name: str) -> None:
    """One merge.py output file: an envelope carrying the layer the note
    was extracted under."""
    out = tmp_path / "merged" / "characters" / f"{Path(note_path).stem}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({
        "note_path": note_path, "layer": layer, "schema": "characters",
        "entities": [{"name": name, "aliases": [], "role": None, "facts": []}],
    }), encoding="utf-8")


def test_combine_writes_the_layer_of_every_note(tmp_path: Path):
    _merged_envelope(tmp_path, "chapters/01. X.md", "canon", "Мира")
    _merged_envelope(tmp_path, "journals/diary.md", "account", "Мира")
    groups = tmp_path / "name_groups.json"
    groups.write_text(json.dumps({"groups": []}), encoding="utf-8")

    progress = []
    combine_all(tmp_path / "merged", groups, tmp_path / "result", on_progress=lambda *tick: progress.append(tick))

    layers = json.loads((tmp_path / "result" / "note_layers.json").read_text(encoding="utf-8"))
    assert layers == {"chapters/01. X.md": "canon", "journals/diary.md": "account"}
    total = len(entity_types.defaults().schemas) + 1
    assert progress[-2:] == [(total - 1, total, "note layers"), (total, total, "complete")]


def test_layers_written_before_the_rename_are_read_as_canon_and_account(tmp_path: Path):
    # Extractions from before the layers were named still say master/player.
    _merged_envelope(tmp_path, "old.md", "master", "Мира")
    _merged_envelope(tmp_path, "journal.md", "player", "Мира")
    groups = tmp_path / "name_groups.json"
    groups.write_text(json.dumps({"groups": []}), encoding="utf-8")

    combine_all(tmp_path / "merged", groups, tmp_path / "result")

    layers = json.loads((tmp_path / "result" / "note_layers.json").read_text(encoding="utf-8"))
    assert layers == {"old.md": "canon", "journal.md": "account"}


def test_a_name_the_group_claims_becomes_an_alias_even_with_no_entity_of_its_own(tmp_path: Path):
    # "Неронвейном" only ever appeared as an event participant, so it has no
    # entity here — but the grouping says it's the same person. Without it in
    # aliases, world_index.build can't resolve that reference and invents a
    # duplicate entity for it.
    groups = [{"names": ["Неронвейн", "Неронвейном", "Неронвейна"], "confidence": "high"}]
    name_to_group = {n: 0 for n in groups[0]["names"]}
    entities = [{"name": "Неронвейн", "facts": [], "aliases": []}]

    combined = combine_entities(entities, groups, name_to_group)

    assert len(combined) == 1
    assert combined[0]["name"] == "Неронвейн"
    assert set(combined[0]["aliases"]) == {"Неронвейном", "Неронвейна"}
