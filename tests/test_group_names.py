import json
from pathlib import Path

import pytest

from extraction_pipeline.config import Settings
from extraction_pipeline.group_names import group_names
from extraction_pipeline.ollama_client import FakeOllamaClient

PROMPTS_DIR = Path(__file__).parent.parent / "prompts"


def make_settings(tmp_path: Path) -> Settings:
    return Settings.model_validate(dict(
        vault_path=tmp_path, output_path=tmp_path,
        model="qwen3:32b", num_predict=512, prompts_dir=PROMPTS_DIR,
    ))


def test_group_names_happy_path(tmp_path):
    names = ["Каладвен", "Каладвен д’Аранетт", "Мишень"]
    response = json.dumps({"groups": [
        {"names": ["Каладвен", "Каладвен д’Аранетт"], "confidence": "high"},
        {"names": ["Мишень"], "confidence": "high"},
    ]})
    client = FakeOllamaClient([response])

    report = group_names(names, make_settings(tmp_path), client)

    assert report["input_name_count"] == 3
    assert report["issues"] == {
        "missing_from_model_output": [], "invented_by_model": [], "duplicated_across_groups": [],
    }
    assert report["groups"] == [
        {"names": ["Каладвен", "Каладвен д’Аранетт"], "confidence": "high"},
        {"names": ["Мишень"], "confidence": "high"},
    ]


def test_group_names_raises_before_calling_the_model_if_output_would_be_truncated(tmp_path):
    # num_ctx way too small for even a short prompt + num_predict — this
    # must be caught up front, not discovered as a truncated/invalid
    # response after spending a real call on it.
    settings = Settings.model_validate(dict(
        vault_path=tmp_path, output_path=tmp_path,
        model="qwen3:32b", num_ctx=100, num_predict=512, prompts_dir=PROMPTS_DIR,
    ))
    client = FakeOllamaClient([])  # must never be consumed

    with pytest.raises(ValueError, match="exceed num_ctx"):
        group_names(["Baron Vex", "Mira"], settings, client)


def test_group_names_recovers_a_name_the_model_omitted(tmp_path):
    names = ["Baron Vex", "Mira"]
    response = json.dumps({"groups": [{"names": ["Baron Vex"], "confidence": "high"}]})  # Mira dropped
    client = FakeOllamaClient([response])

    report = group_names(names, make_settings(tmp_path), client)

    assert report["issues"]["missing_from_model_output"] == ["Mira"]
    assert {"names": ["Mira"], "confidence": "high", "note": "ungrouped: model omitted this name"} in report["groups"]


def test_group_names_drops_a_name_the_model_invented(tmp_path):
    names = ["Baron Vex"]
    response = json.dumps({"groups": [{"names": ["Baron Vex", "Someone Else"], "confidence": "high"}]})
    client = FakeOllamaClient([response])

    report = group_names(names, make_settings(tmp_path), client)

    assert report["issues"]["invented_by_model"] == ["Someone Else"]
    assert report["groups"] == [{"names": ["Baron Vex"], "confidence": "high"}]


def test_group_names_drops_a_group_that_becomes_empty_after_removing_invented_names(tmp_path):
    names = ["Baron Vex"]
    response = json.dumps({"groups": [
        {"names": ["Baron Vex"], "confidence": "high"},
        {"names": ["Someone Else"], "confidence": "low"},  # entirely invented -> whole group dropped
    ]})
    client = FakeOllamaClient([response])

    report = group_names(names, make_settings(tmp_path), client)

    assert report["groups"] == [{"names": ["Baron Vex"], "confidence": "high"}]


def test_group_names_keeps_first_group_when_model_places_a_name_in_two(tmp_path):
    # Observed in real output: the model put "Каладвен" in two different
    # groups despite the prompt saying never to. First group wins.
    names = ["Каладвен", "Каладвен д’Аранетт", "Мишень"]
    response = json.dumps({"groups": [
        {"names": ["Каладвен", "Каладвен д’Аранетт"], "confidence": "high"},
        {"names": ["Мишень"], "confidence": "high"},
        {"names": ["Каладвен"], "confidence": "medium"},  # duplicate placement
    ]})
    client = FakeOllamaClient([response])

    report = group_names(names, make_settings(tmp_path), client)

    assert report["issues"]["duplicated_across_groups"] == ["Каладвен"]
    assert report["groups"] == [
        {"names": ["Каладвен", "Каладвен д’Аранетт"], "confidence": "high"},
        {"names": ["Мишень"], "confidence": "high"},
    ]  # the third group's only name was already claimed, so it disappears entirely


def test_group_names_raises_after_exhausting_retries_on_bad_structure(tmp_path):
    client = FakeOllamaClient(["not json"] * 3)

    try:
        group_names(["Baron Vex"], make_settings(tmp_path), client)
        assert False, "expected RuntimeError"
    except RuntimeError:
        pass
