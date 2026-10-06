import json
from pathlib import Path

from extraction_pipeline.merge import _merge_scalar_or_list, merge_all, merge_group


def _envelope(chunk_index, entities, **overrides):
    base = {
        "note_path": "journal.md",
        "note_sha256": "abc123",
        "layer": "canon",
        "frontmatter": {},
        "schema": "characters",
        "prompt_version": "1.6.0",
        "model": "qwen3:32b",
        "extracted_at": f"2026-08-30T00:0{chunk_index}:00+00:00",
        "chunk_index": chunk_index,
        "chunk_total": 2,
        "entities": entities,
        "rejected": [],
        "flags": [],
        "stats": {
            "entity_count": len(entities), "quote_checks": 1, "quote_matches": 1,
            "quote_match_rate": 1.0, "retries": 0, "duration_ms": 1000,
        },
    }
    base.update(overrides)
    return base


def test_merge_combines_entities_with_matching_name():
    chunk0 = _envelope(0, [{
        "name": "Baron Vex", "aliases": [], "role": "tavern keeper",
        "facts": [{"quote": "Baron Vex smiled warmly", "verified": True}],
    }])
    chunk1 = _envelope(1, [{
        "name": "Baron Vex", "aliases": ["the Baron"], "role": "secret cultist",
        "facts": [
            {"quote": "Baron Vex smiled warmly", "verified": True},  # exact dup, dropped
            {"quote": "he vanished into the night", "verified": False},
        ],
    }])

    merged = merge_group([chunk0, chunk1])

    assert len(merged["entities"]) == 1
    entity = merged["entities"][0]
    assert entity["name"] == "Baron Vex"
    assert entity["aliases"] == ["the Baron"]  # union, empty list contributes nothing
    assert entity["role"] == ["tavern keeper", "secret cultist"]  # conflict -> list
    assert entity["facts"] == [
        {"quote": "Baron Vex smiled warmly", "verified": True, "note_path": "journal.md", "chunk_index": 0},
        {"quote": "he vanished into the night", "verified": False, "note_path": "journal.md", "chunk_index": 1},
    ]


def test_merge_keeps_entities_with_different_names_separate():
    chunk0 = _envelope(0, [{"name": "Baron Vex", "aliases": [], "role": None, "facts": []}])
    chunk1 = _envelope(1, [{"name": "Mira", "aliases": [], "role": None, "facts": []}])

    merged = merge_group([chunk0, chunk1])

    names = {e["name"] for e in merged["entities"]}
    assert names == {"Baron Vex", "Mira"}


def test_merge_concatenates_nameless_entities_and_tags_top_level_quote():
    chunk0 = _envelope(0, [{
        "summary": "the ambush begins", "participants": [], "location": None,
        "time_marker": None, "anchor": None, "absolute_date": None,
        "facts": [], "quote": {"quote": "the ambush begins", "verified": True},
    }], schema="events")
    chunk1 = _envelope(1, [{
        "summary": "the ambush ends", "participants": [], "location": None,
        "time_marker": None, "anchor": None, "absolute_date": None,
        "facts": [], "quote": {"quote": "the ambush ends", "verified": True},
    }], schema="events")

    merged = merge_group([chunk0, chunk1])

    assert len(merged["entities"]) == 2  # no "name" field -> no merge key, just concatenated
    assert merged["entities"][0]["quote"] == {
        "quote": "the ambush begins", "verified": True, "note_path": "journal.md", "chunk_index": 0,
    }
    assert merged["entities"][1]["quote"] == {
        "quote": "the ambush ends", "verified": True, "note_path": "journal.md", "chunk_index": 1,
    }


def test_merge_is_order_independent_and_deterministic():
    chunk0 = _envelope(0, [{"name": "Baron Vex", "aliases": [], "role": "tavern keeper", "facts": []}])
    chunk1 = _envelope(1, [{"name": "Baron Vex", "aliases": [], "role": "tavern keeper", "facts": []}])

    forward = merge_group([chunk0, chunk1])
    backward = merge_group([chunk1, chunk0])

    assert forward == backward
    assert forward["source_chunks"] == [0, 1]  # always chunk-index order, not input order


def test_merge_scalar_or_list_flattens_a_value_that_is_already_list_shaped():
    # Observed for real: combine_entities.py re-merges merge.py's own
    # output, where a field can already be a conflict-list from the first
    # pass while another source still has a plain scalar. Without
    # flattening, this produced a nested [scalar, [list]] instead of one
    # flat union.
    assert _merge_scalar_or_list(["A", ["B", "C", None]]) == ["A", "B", "C", None]
    assert _merge_scalar_or_list(["A", ["A"]]) == "A"  # collapses back to a scalar when nothing actually conflicts


def test_merge_collapses_agreeing_envelope_fields_and_lists_disagreeing_ones():
    chunk0 = _envelope(0, [], extracted_at="2026-08-30T00:00:00+00:00")
    chunk1 = _envelope(1, [], extracted_at="2026-08-30T00:05:00+00:00")

    merged = merge_group([chunk0, chunk1])

    assert merged["note_path"] == "journal.md"  # agrees everywhere -> scalar
    assert merged["extracted_at"] == ["2026-08-30T00:00:00+00:00", "2026-08-30T00:05:00+00:00"]


def test_merge_aggregates_stats_across_chunks():
    chunk0 = _envelope(0, [{"name": "A", "aliases": [], "role": None, "facts": []}])
    chunk0["stats"] = {"entity_count": 1, "quote_checks": 3, "quote_matches": 2, "quote_match_rate": 0.667, "retries": 1, "duration_ms": 5000}
    chunk1 = _envelope(1, [{"name": "B", "aliases": [], "role": None, "facts": []}])
    chunk1["stats"] = {"entity_count": 1, "quote_checks": 2, "quote_matches": 2, "quote_match_rate": 1.0, "retries": 0, "duration_ms": 3000}

    merged = merge_group([chunk0, chunk1])

    assert merged["stats"] == {
        "entity_count": 2, "quote_checks": 5, "quote_matches": 4,
        "quote_match_rate": 0.8, "retries": 1, "duration_ms": 8000,
    }


def test_merge_all_writes_one_file_per_note_and_schema(tmp_path: Path):
    chunk0 = _envelope(0, [{"name": "Baron Vex", "aliases": [], "role": "tavern keeper", "facts": []}])
    chunk1 = _envelope(1, [{"name": "Baron Vex", "aliases": [], "role": "tavern keeper", "facts": []}])
    (tmp_path / "characters").mkdir()
    (tmp_path / "characters" / "journal.chunk-0.json").write_text(json.dumps(chunk0), encoding="utf-8")
    (tmp_path / "characters" / "journal.chunk-1.json").write_text(json.dumps(chunk1), encoding="utf-8")

    progress = []
    written = merge_all(tmp_path, schemas=["characters"], on_progress=lambda *tick: progress.append(tick))

    assert written == [tmp_path / "merged" / "characters" / "journal.json"]
    data = json.loads(written[0].read_text(encoding="utf-8"))
    assert data["entities"][0]["name"] == "Baron Vex"
    assert data["source_chunks"] == [0, 1]
    assert progress == [(0, 1, "characters/journal"), (1, 1, "complete")]


def test_merge_all_keeps_account_layer_subdirectory_in_output_path(tmp_path: Path):
    chunk0 = _envelope(0, [{"name": "Mira", "aliases": [], "role": None, "facts": []}], note_path="account/journal.md")
    (tmp_path / "characters" / "account").mkdir(parents=True)
    (tmp_path / "characters" / "account" / "journal.chunk-0.json").write_text(json.dumps(chunk0), encoding="utf-8")

    written = merge_all(tmp_path, schemas=["characters"])

    assert written == [tmp_path / "merged" / "characters" / "account" / "journal.json"]
