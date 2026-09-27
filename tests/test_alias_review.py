import json
from pathlib import Path

import pytest

from extraction_pipeline import alias_review as ar
from extraction_pipeline.combine_entities import _load_groups

PROMPTS_DIR = Path(__file__).parent.parent / "prompts"


def _write_entities(path: Path, names: list[str]):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"entities": [{"name": n} for n in names]}), encoding="utf-8")


# ---------------- build_handoff ----------------

def test_build_handoff_collects_sorted_unique_names_and_embeds_them_in_the_prompt(tmp_path):
    _write_entities(tmp_path / "characters" / "a.json", ["Baron Vex", "Mira"])
    _write_entities(tmp_path / "locations" / "b.json", ["Mira", "Waterdeep"])  # "Mira" also appears here

    handoff = ar.build_handoff(tmp_path, PROMPTS_DIR)

    assert handoff["names"] == ["Baron Vex", "Mira", "Waterdeep"]
    assert "Baron Vex" in handoff["prompt"]
    assert "Waterdeep" in handoff["prompt"]
    assert handoff["prompt_version"]


def test_build_handoff_prompt_is_self_contained_with_the_json_schema(tmp_path):
    _write_entities(tmp_path / "characters" / "a.json", ["Mira"])
    handoff = ar.build_handoff(tmp_path, PROMPTS_DIR)
    assert "confidence" in handoff["prompt"]
    assert "\"groups\"" in handoff["prompt"]


# ---------------- parse_pasted_result ----------------

def test_parse_pasted_result_accepts_well_formed_json():
    raw = json.dumps({"groups": [{"names": ["Mira"], "confidence": "high"}]})
    result = ar.parse_pasted_result(raw)
    assert result.groups[0].names == ["Mira"]


def test_parse_pasted_result_accepts_the_same_object_pasted_twice():
    # Double Ctrl-V — json.loads reports this as "Extra data: line 1 column N",
    # where N is exactly the length of one copy.
    one = json.dumps({"groups": [{"names": ["Mira"], "confidence": "high"}]}, separators=(",", ":"))
    result = ar.parse_pasted_result(one + one)
    assert len(result.groups) == 1
    assert result.groups[0].names == ["Mira"]


def test_parse_pasted_result_survives_a_stray_trailing_brace():
    # Observed from a real GPT hand-off: the object closed correctly and
    # then one extra "}" followed, which json.loads reports as "Extra data".
    body = json.dumps({"groups": [{"names": ["Mira"], "confidence": "high"}]}, separators=(",", ":"))
    assert ar.parse_pasted_result(body + "}").groups[0].names == ["Mira"]


def test_parse_pasted_result_strips_markdown_fences_and_prose():
    body = json.dumps({"groups": [{"names": ["Mira"], "confidence": "high"}]})
    raw = f"Here's the grouping:\n\n```json\n{body}\n```\n\nLet me know if you'd like changes."
    assert ar.parse_pasted_result(raw).groups[0].names == ["Mira"]


def test_parse_pasted_result_is_not_fooled_by_braces_inside_names():
    body = json.dumps({"groups": [{"names": ['A {not a brace} B', 'C "quoted" D'], "confidence": "low"}]})
    result = ar.parse_pasted_result(body + "\ntrailing junk")
    assert result.groups[0].names == ['A {not a brace} B', 'C "quoted" D']


def test_parse_pasted_result_rejects_invalid_json():
    with pytest.raises(ValueError, match="not valid JSON"):
        ar.parse_pasted_result("not json at all")


def test_parse_pasted_result_rejects_wrong_shape():
    with pytest.raises(ValueError, match="doesn't match the expected shape"):
        ar.parse_pasted_result(json.dumps({"groups": [{"names": ["Mira"]}]}))  # missing confidence


def test_parse_pasted_result_rejects_extra_keys():
    # NameGroupingResult forbids extras — catches a frontier model that
    # added commentary fields alongside the requested shape.
    with pytest.raises(ValueError, match="doesn't match the expected shape"):
        ar.parse_pasted_result(json.dumps({
            "groups": [{"names": ["Mira"], "confidence": "high"}], "notes": "some commentary",
        }))


# ---------------- save_name_groups ----------------

def test_save_name_groups_happy_path(tmp_path):
    names = ["Baron Vex", "Mira"]
    result = ar.parse_pasted_result(json.dumps({
        "groups": [{"names": ["Baron Vex"], "confidence": "high"}, {"names": ["Mira"], "confidence": "high"}],
    }))
    out_path = tmp_path / "name_groups.json"

    report = ar.save_name_groups(out_path, names, result, source="Claude")

    assert report["model"] == "Claude"
    assert report["input_name_count"] == 2
    assert report["issues"] == {
        "missing_from_model_output": [], "invented_by_model": [], "duplicated_across_groups": [],
    }
    assert json.loads(out_path.read_text(encoding="utf-8")) == report


def test_save_name_groups_recovers_a_name_the_frontier_model_omitted(tmp_path):
    names = ["Baron Vex", "Mira"]
    result = ar.parse_pasted_result(json.dumps({"groups": [{"names": ["Baron Vex"], "confidence": "high"}]}))

    report = ar.save_name_groups(tmp_path / "name_groups.json", names, result, source="Claude")

    assert report["issues"]["missing_from_model_output"] == ["Mira"]
    assert {"names": ["Mira"], "confidence": "high", "note": "ungrouped: model omitted this name"} in report["groups"]


def test_save_name_groups_drops_an_invented_name(tmp_path):
    names = ["Baron Vex"]
    result = ar.parse_pasted_result(json.dumps({
        "groups": [{"names": ["Baron Vex", "Someone Else"], "confidence": "high"}],
    }))

    report = ar.save_name_groups(tmp_path / "name_groups.json", names, result, source="Claude")

    assert report["issues"]["invented_by_model"] == ["Someone Else"]
    assert report["groups"] == [{"names": ["Baron Vex"], "confidence": "high"}]


def test_save_name_groups_output_is_readable_by_combine_entities(tmp_path):
    names = ["Baron Vex", "Mira", "Waterdeep"]
    result = ar.parse_pasted_result(json.dumps({
        "groups": [
            {"names": ["Baron Vex"], "confidence": "high"},
            {"names": ["Mira", "Waterdeep"], "confidence": "medium"},
        ],
    }))
    out_path = tmp_path / "name_groups.json"
    ar.save_name_groups(out_path, names, result, source="Claude")

    groups, name_to_group = _load_groups(out_path)
    assert set(name_to_group) == set(names)  # every name resolvable, exactly once
