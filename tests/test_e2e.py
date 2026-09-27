"""
End-to-end test over a small fixture vault, using a FakeOllamaClient so
the suite runs without a GPU or an Ollama server.

Fixture vault covers: a normal note, an oversized note requiring
chunking, an empty (too-short) note, a note with malformed frontmatter,
and a note in the `account` layer.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from extraction_pipeline.config import Settings
from extraction_pipeline.ollama_client import FakeOllamaClient
from extraction_pipeline.runner import RunReport, UnitStats, _eta_seconds, run

FIXTURES = Path(__file__).parent / "fixtures" / "vault"

CHARACTER_RESPONSE = json.dumps({
    "entities": [{
        "name": "Baron Vex",
        "aliases": [],
        "role": None,
        "facts": ["Baron Vex smiled warmly"],
    }]
})

TWO_CHARACTER_RESPONSE = json.dumps({
    "entities": [
        {"name": "Baron Vex", "aliases": [], "role": None, "facts": ["Baron Vex smiled warmly"]},
        {"name": "Mira", "aliases": [], "role": None, "facts": []},
    ]
})

RELATIONSHIP_RESPONSE = json.dumps({
    "entities": [{"from": "Baron Vex", "to": "Mira", "nature": "ally", "quote": "Baron Vex smiled warmly"}]
})


def make_settings(tmp_path: Path, **overrides) -> Settings:
    defaults = dict(
        vault_path=FIXTURES,
        output_path=tmp_path,
        exclude_dirs=[".git", ".obsidian"],
        layer="canon",
        model="qwen3:32b",
        num_ctx=400,
        context_reserve_tokens=0,
        chars_per_token_estimate=1.0,  # budget == 400 chars, deliberately small
        # so the ~900-char oversized.md fixture is forced to actually chunk
        num_predict=512,
        min_note_chars=50,
        prompts_dir=Path(__file__).parent.parent / "prompts",
    )
    defaults.update(overrides)
    return Settings.model_validate(defaults)


def test_full_pipeline_produces_expected_layers_and_files(tmp_path):
    settings = make_settings(tmp_path)
    client = FakeOllamaClient([CHARACTER_RESPONSE] * 20)

    run(settings, client, schemas=["characters"])

    normal_out = tmp_path / "process" / "characters" / "normal.chunk-0.json"
    assert normal_out.exists()
    data = json.loads(normal_out.read_text())
    assert data["layer"] == "canon"
    assert data["schema"] == "characters"
    assert data["entities"][0]["name"] == "Baron Vex"

    # One run, one layer: every note it touched is stamped with the run's
    # own layer, wherever in the vault it sits.
    account_out = tmp_path / "process" / "characters" / "player" / "journal.chunk-0.json"
    assert account_out.exists()
    assert json.loads(account_out.read_text())["layer"] == "canon"

    # empty.md is under min_note_chars and must be skipped, not produce output
    assert not (tmp_path / "process" / "characters" / "empty.chunk-0.json").exists()

    # oversized.md must actually chunk given the tiny test budget
    oversized_outs = sorted((tmp_path / "process" / "characters").glob("oversized.chunk-*.json"))
    assert len(oversized_outs) >= 2


def test_resumability_skips_cached_units_on_rerun(tmp_path):
    settings = make_settings(tmp_path)
    client = FakeOllamaClient([CHARACTER_RESPONSE] * 20)

    run(settings, client, schemas=["characters"], only_glob="normal.md")
    calls_after_first = len(client.calls)
    assert calls_after_first > 0

    run(settings, client, schemas=["characters"], only_glob="normal.md")
    assert len(client.calls) == calls_after_first  # no new calls: cache hit


def test_force_recomputes_despite_cache(tmp_path):
    settings = make_settings(tmp_path)
    client = FakeOllamaClient([CHARACTER_RESPONSE] * 20)

    run(settings, client, schemas=["characters"], only_glob="normal.md")
    calls_after_first = len(client.calls)

    run(settings, client, schemas=["characters"], only_glob="normal.md", force=True)
    assert len(client.calls) > calls_after_first


def test_malformed_frontmatter_does_not_crash_and_still_extracts(tmp_path):
    settings = make_settings(tmp_path)
    client = FakeOllamaClient([CHARACTER_RESPONSE] * 20)

    run(settings, client, schemas=["characters"], only_glob="malformed_frontmatter.md")

    out = tmp_path / "process" / "characters" / "malformed_frontmatter.chunk-0.json"
    assert out.exists()
    assert json.loads(out.read_text())["frontmatter"] == {}


def test_bad_structure_is_quarantined_and_run_continues(tmp_path):
    settings = make_settings(tmp_path)
    client = FakeOllamaClient(["not json"] * 3 + [CHARACTER_RESPONSE] * 10)

    run(settings, client, schemas=["characters"], only_glob="normal.md")  # must not raise

    quarantine_files = list((tmp_path / "process" / "_quarantine").rglob("*.json"))
    assert quarantine_files, "expected a quarantined record after exhausting retries"
    assert not (tmp_path / "process" / "characters" / "normal.chunk-0.json").exists()


def test_relationships_pass_uses_characters_from_prior_pass(tmp_path):
    settings = make_settings(tmp_path)
    client = FakeOllamaClient([TWO_CHARACTER_RESPONSE, RELATIONSHIP_RESPONSE])

    # Requested out of order on purpose — runner must still process
    # characters first regardless of the order given.
    run(settings, client, schemas=["relationships", "characters"], only_glob="normal.md")

    rel_out = tmp_path / "process" / "relationships" / "normal.chunk-0.json"
    assert rel_out.exists()
    data = json.loads(rel_out.read_text())
    assert data["entities"][0]["from"] == "Baron Vex"
    assert data["entities"][0]["to"] == "Mira"


def test_relationships_pass_blocked_without_a_prior_characters_pass(tmp_path):
    settings = make_settings(tmp_path)
    client = FakeOllamaClient([RELATIONSHIP_RESPONSE])  # must never be consumed

    run(settings, client, schemas=["relationships"], only_glob="normal.md")

    assert not (tmp_path / "process" / "relationships" / "normal.chunk-0.json").exists()
    assert len(client.calls) == 0  # blocked before ever calling the model


def test_relationships_pass_writes_empty_result_with_fewer_than_two_characters(tmp_path):
    settings = make_settings(tmp_path)
    client = FakeOllamaClient([CHARACTER_RESPONSE])  # only one character extracted

    run(settings, client, schemas=["characters", "relationships"], only_glob="normal.md")
    calls_after_characters = len(client.calls)

    rel_out = tmp_path / "process" / "relationships" / "normal.chunk-0.json"
    assert rel_out.exists()
    data = json.loads(rel_out.read_text())
    assert data["entities"] == []
    assert data["flags"] == ["no_characters"]
    assert len(client.calls) == calls_after_characters  # no model call for the empty case


def test_status_file_to_process_reflects_only_uncached_units(tmp_path):
    settings = make_settings(tmp_path)
    client = FakeOllamaClient([CHARACTER_RESPONSE] * 20)
    status_path = tmp_path / "status.json"

    run(settings, client, schemas=["characters"], only_glob="normal.md", status_path=status_path)
    first_status = json.loads(status_path.read_text())
    assert first_status["to_process"] == first_status["total"]  # nothing cached yet

    run(settings, client, schemas=["characters"], only_glob="normal.md", status_path=status_path)
    second_status = json.loads(status_path.read_text())
    assert second_status["to_process"] == 0  # fully cached on rerun
    assert second_status["eta_seconds"] == 0.0


def test_moved_note_reuses_cached_output_instead_of_reprocessing(tmp_path):
    """A note renamed/moved in the vault has unchanged content (same
    note.sha256) but its output no longer lives where output_path_for
    expects — it must be relocated (copied, note_path patched), not
    treated as needing a real model call."""
    vault = tmp_path / "vault"
    vault.mkdir()
    old_path = vault / "normal.md"
    old_path.write_text((FIXTURES / "normal.md").read_text(encoding="utf-8"), encoding="utf-8")

    out = tmp_path / "out"
    settings = make_settings(tmp_path, vault_path=vault, output_path=out)

    run(settings, FakeOllamaClient([CHARACTER_RESPONSE]), schemas=["characters"])
    assert (out / "process" / "characters" / "normal.chunk-0.json").exists()

    new_dir = vault / "chapters"
    new_dir.mkdir()
    old_path.rename(new_dir / "normal.md")

    empty_client = FakeOllamaClient([])  # must never be called
    report = run(settings, empty_client, schemas=["characters"])

    assert len(empty_client.calls) == 0
    relocated_out = out / "process" / "characters" / "chapters" / "normal.chunk-0.json"
    assert relocated_out.exists()
    assert json.loads(relocated_out.read_text())["note_path"] == "chapters/normal.md"

    unit = next(u for u in report.units if u.note_path == "chapters/normal.md")
    assert unit.skipped_cached


def test_moved_note_status_file_reports_relocated_count(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    old_path = vault / "normal.md"
    old_path.write_text((FIXTURES / "normal.md").read_text(encoding="utf-8"), encoding="utf-8")

    out = tmp_path / "out"
    settings = make_settings(tmp_path, vault_path=vault, output_path=out)
    status_path = tmp_path / "status.json"

    run(settings, FakeOllamaClient([CHARACTER_RESPONSE]), schemas=["characters"], status_path=status_path)

    old_path.rename(vault / "renamed.md")
    run(settings, FakeOllamaClient([]), schemas=["characters"], status_path=status_path)

    status = json.loads(status_path.read_text())
    assert status["relocated"] == 1
    assert status["to_process"] == 0


def test_eta_seconds_ignores_cache_hits_when_projecting_remaining_time():
    # 1 real unit consumed all 10 elapsed seconds; 2 cache hits took ~0s
    # each — a naive elapsed/done average would badly understate the pace
    # of the real work still ahead by blending in the cache hits.
    report = RunReport(units=[
        UnitStats(note_path="a", schema="characters", chunk_index=0, skipped_cached=False),
        UnitStats(note_path="b", schema="characters", chunk_index=0, skipped_cached=True),
        UnitStats(note_path="c", schema="characters", chunk_index=0, skipped_cached=True),
    ])
    # to_process=5: 1 real unit done, 4 more real units expected among what's left.
    assert _eta_seconds(report, elapsed=10.0, to_process=5) == 40.0


def test_eta_seconds_is_zero_before_any_real_unit_has_finished():
    report = RunReport(units=[UnitStats(note_path="a", schema="characters", chunk_index=0, skipped_cached=True)])
    assert _eta_seconds(report, elapsed=5.0, to_process=3) == 0.0


def test_atomic_write_leaves_no_partial_file_on_failure(tmp_path):
    from extraction_pipeline.cache import atomic_write_json

    target = tmp_path / "out" / "record.json"

    class Unserializable:
        pass

    try:
        atomic_write_json(target, {"bad": Unserializable()})
    except TypeError:
        pass

    assert not target.exists()
    assert list(target.parent.glob(".tmp-*")) == []


def test_build_cache_index_maps_cache_key_to_path(tmp_path):
    from extraction_pipeline.cache import atomic_write_json, build_cache_index, compute_cache_key

    out_path = tmp_path / "characters" / "chapters" / "normal.chunk-0.json"
    key = compute_cache_key("deadbeef", "characters", "v1", "qwen3:32b", 0)
    atomic_write_json(out_path, {
        "note_path": "chapters/normal.md", "note_sha256": "deadbeef", "schema": "characters",
        "prompt_version": "v1", "model": "qwen3:32b", "chunk_index": 0,
    })

    index = build_cache_index(tmp_path, "characters")
    assert index == {key: out_path}


def test_build_cache_index_on_missing_schema_dir_is_empty(tmp_path):
    from extraction_pipeline.cache import build_cache_index

    assert build_cache_index(tmp_path, "characters") == {}


def test_the_runs_layer_is_what_lands_on_every_note(tmp_path):
    """The layer is chosen per run (--layer), so extracting the same vault
    as `account` stamps account on everything it produces."""
    settings = make_settings(tmp_path, layer="account")
    run(settings, FakeOllamaClient([CHARACTER_RESPONSE] * 20), schemas=["characters"])

    out = tmp_path / "process" / "characters" / "normal.chunk-0.json"
    assert json.loads(out.read_text())["layer"] == "account"


# ---------------- the chunk budget is part of the cache key ----------------

def test_changing_the_chunk_budget_invalidates_the_cache():
    from extraction_pipeline.cache import compute_cache_key
    wide = compute_cache_key("sha", "characters", "1.7.0", "gpt-6-luna", 0, 83188)
    narrow = compute_cache_key("sha", "characters", "1.7.0", "gpt-6-luna", 0, 2500)
    # "chunk 0" covers different text at each budget, so reusing the stored
    # answer would mix facts from two different splits of the same note.
    assert wide != narrow


def test_output_written_before_the_budget_was_recorded_is_a_miss(tmp_path):
    from extraction_pipeline.cache import existing_cache_key, compute_cache_key
    old = tmp_path / "old.json"
    old.write_text(json.dumps({
        "note_sha256": "sha", "schema": "characters", "prompt_version": "1.7.0",
        "model": "gpt-6-luna", "chunk_index": 0, "entities": [],
    }), encoding="utf-8")
    # No chunk_budget_chars in the file: it cannot match any real budget,
    # because there is no way to tell what it was cut at.
    assert existing_cache_key(old) != compute_cache_key(
        "sha", "characters", "1.7.0", "gpt-6-luna", 0, 2500)


# ---------------- atomic writes under Windows file sharing ----------------

def test_a_locked_destination_is_retried_not_fatal(tmp_path, monkeypatch):
    # Windows refuses os.replace onto a file another process has open, even
    # for reading — the dashboard polls the status file while the run
    # rewrites it. It clears in milliseconds, so retry rather than die.
    from extraction_pipeline import cache
    calls = {"n": 0}
    real_replace = os.replace

    def flaky(src, dst):
        calls["n"] += 1
        if calls["n"] < 3:
            raise PermissionError(5, "Access is denied")
        return real_replace(src, dst)

    monkeypatch.setattr(cache.os, "replace", flaky)
    monkeypatch.setattr(cache.time, "sleep", lambda _: None)
    target = tmp_path / "current_status.json"
    cache.atomic_write_json(target, {"state": "running"})
    assert json.loads(target.read_text(encoding="utf-8")) == {"state": "running"}
    assert calls["n"] == 3


def test_a_permanently_locked_destination_leaves_no_temp_files(tmp_path, monkeypatch):
    from extraction_pipeline import cache
    monkeypatch.setattr(cache.os, "replace",
                        lambda s, d: (_ for _ in ()).throw(PermissionError(5, "denied")))
    monkeypatch.setattr(cache.time, "sleep", lambda _: None)
    with pytest.raises(PermissionError):
        cache.atomic_write_json(tmp_path / "x.json", {"a": 1})
    assert list(tmp_path.glob(".tmp-*")) == []


def test_a_failed_status_write_does_not_end_the_run(tmp_path, monkeypatch):
    # The run's real output is already on disk; a progress tick is a courtesy.
    from extraction_pipeline import runner
    from extraction_pipeline.runner import RunReport, _write_status
    monkeypatch.setattr(runner, "atomic_write_json",
                        lambda p, d: (_ for _ in ()).throw(PermissionError(5, "denied")))
    report = RunReport(started_at=0.0)
    _write_status(tmp_path / "status.json", report, 5, 10, "running", 10)  # must not raise
