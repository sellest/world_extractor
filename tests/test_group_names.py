import json
from pathlib import Path

import pytest
from unittest.mock import Mock

from extraction_pipeline import group_names as gn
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


@pytest.mark.parametrize("provider, model", [("openai", "gpt-6-sol"), ("anthropic", "claude-opus-5")])
def test_frontier_grouping_uses_dedicated_model_and_api_context(tmp_path, monkeypatch, provider, model):
    settings = make_settings(tmp_path).model_copy(update={"provider": provider, "model": "cheap-extraction-model", "num_ctx": 100})
    client = FakeOllamaClient([json.dumps({"groups": [{"names": ["Vex", "Baron Vex"], "confidence": "high"}]})])
    factory = Mock(return_value=client)
    monkeypatch.setattr(gn, "make_client", factory)
    monkeypatch.setattr(gn, "collect_names", lambda _root: {"Vex": [], "Baron Vex": []})
    out = tmp_path / "name_groups.json"
    report = gn.ensure_frontier_groups(tmp_path, out, settings)
    chosen = factory.call_args.args[0]
    assert chosen.provider == provider and chosen.model == model
    assert chosen.num_ctx == 1000000 and chosen.num_predict >= 24000
    assert settings.model == "cheap-extraction-model" and settings.num_ctx == 100
    assert json.loads(out.read_text(encoding="utf-8"))["model"] == model
    assert report["input_name_count"] == 2 and not report["reused"]


def test_frontier_grouping_reuses_existing_manual_groups_without_a_call(tmp_path, monkeypatch):
    settings = make_settings(tmp_path).model_copy(update={"provider": "openai"})
    monkeypatch.setattr(gn, "collect_names", lambda _root: {"Vex": []})
    factory = Mock(side_effect=AssertionError("must not call the API"))
    monkeypatch.setattr(gn, "make_client", factory)
    out = tmp_path / "name_groups.json"
    previous = {"groups": [{"names": ["Vex"], "confidence": "high"}], "model": "manual"}
    out.write_text(json.dumps(previous), encoding="utf-8")
    assert gn.ensure_frontier_groups(tmp_path, out, settings)["reused"]
    assert json.loads(out.read_text(encoding="utf-8")) == previous


def test_new_names_regenerate_groups_and_keep_the_previous_report(tmp_path, monkeypatch):
    settings = make_settings(tmp_path).model_copy(update={"provider": "openai"})
    monkeypatch.setattr(gn, "collect_names", lambda _root: {"Vex": [], "Baron Vex": []})
    response = json.dumps({"groups": [{"names": ["Vex", "Baron Vex"], "confidence": "high"}]})
    monkeypatch.setattr(gn, "make_client", lambda *_a, **_kw: FakeOllamaClient([response]))
    out = tmp_path / "name_groups.json"
    previous = {"groups": [{"names": ["Vex"], "confidence": "high"}]}
    out.write_text(json.dumps(previous), encoding="utf-8")
    assert not gn.ensure_frontier_groups(tmp_path, out, settings)["reused"]
    assert json.loads(out.with_name("name_groups.previous.json").read_text(encoding="utf-8")) == previous
    assert json.loads(out.read_text(encoding="utf-8"))["groups"][0]["names"] == ["Vex", "Baron Vex"]


def test_failed_grouping_leaves_the_previous_report_untouched(tmp_path, monkeypatch):
    settings = make_settings(tmp_path).model_copy(update={"provider": "anthropic"})
    monkeypatch.setattr(gn, "collect_names", lambda _root: {"Vex": [], "Baron Vex": []})
    monkeypatch.setattr(gn, "make_client", Mock(side_effect=RuntimeError("provider unavailable")))
    out = tmp_path / "name_groups.json"
    out.write_text('{"groups": []}', encoding="utf-8")
    original = out.read_bytes()
    with pytest.raises(RuntimeError, match="provider unavailable"):
        gn.ensure_frontier_groups(tmp_path, out, settings)
    assert out.read_bytes() == original
    assert not out.with_name("name_groups.previous.json").exists()


def test_empty_name_list_saves_empty_groups_without_an_api_call(tmp_path, monkeypatch):
    settings = make_settings(tmp_path).model_copy(update={"provider": "openai"})
    monkeypatch.setattr(gn, "collect_names", lambda _root: {})
    factory = Mock(side_effect=AssertionError("must not call the API"))
    monkeypatch.setattr(gn, "make_client", factory)
    out = tmp_path / "name_groups.json"
    report = gn.ensure_frontier_groups(tmp_path, out, settings)
    assert report["groups"] == [] and report["input_name_count"] == 0
    assert out.is_file()


def test_removed_names_regenerate_groups_without_retired_aliases(tmp_path, monkeypatch):
    settings = make_settings(tmp_path).model_copy(update={"provider": "openai"})
    monkeypatch.setattr(gn, "collect_names", lambda _root: {"Vex": []})
    response = json.dumps({"groups": [{"names": ["Vex"], "confidence": "high"}]})
    monkeypatch.setattr(gn, "make_client", lambda *_a, **_kw: FakeOllamaClient([response]))
    out = tmp_path / "name_groups.json"
    out.write_text(json.dumps({"groups": [{"names": ["Vex", "Removed"], "confidence": "high"}]}), encoding="utf-8")
    report = gn.ensure_frontier_groups(tmp_path, out, settings)
    assert not report["reused"]
    assert report["groups"] == [{"names": ["Vex"], "confidence": "high"}]
