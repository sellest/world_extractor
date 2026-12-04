import asyncio

import pytest

from extraction_pipeline.control.world_pipeline import PipelineStopped, WorldPipeline, source_signature


def test_failure_saves_checkpoint_and_resume_skips_finished_steps(tmp_path):
    calls = []
    fail = True

    async def extract():
        calls.append("extract")
        return "2 notes"

    async def build():
        calls.append("build")
        if fail:
            raise RuntimeError("invalid result")
        return "ready"

    path = tmp_path / "state.json"
    pipeline = WorldPipeline(path)
    steps = [("Extract", extract), ("Build", build)]
    with pytest.raises(RuntimeError, match="invalid result"):
        asyncio.run(pipeline.execute("world", "signature", steps, on_stage=lambda *_: None, stopped=lambda: False))
    assert pipeline.get("world")["next_step"] == 1
    fail = False
    reloaded = WorldPipeline(path)
    result = asyncio.run(reloaded.execute("world", "signature", steps, on_stage=lambda *_: None, stopped=lambda: False))
    assert calls == ["extract", "build", "build"]
    assert result["status"] == "completed"
    assert result["summary"] == {"Extract": "2 notes", "Build": "ready"}
    assert result["last_completed"]


def test_stop_finishes_current_stage_but_does_not_start_next(tmp_path):
    stopped = False
    calls = []

    async def first():
        nonlocal stopped
        calls.append("first")
        stopped = True
        return "done"

    async def second():
        calls.append("second")

    pipeline = WorldPipeline(tmp_path / "state.json")
    with pytest.raises(PipelineStopped):
        asyncio.run(pipeline.execute("world", "sig", [("First", first), ("Second", second)],
                                     on_stage=lambda *_: None, stopped=lambda: stopped))
    assert calls == ["first"]
    assert pipeline.get("world")["next_step"] == 1
    assert pipeline.get("world")["status"] == "stopped"


def test_changed_signature_restarts_extraction_and_completed_runs_start_fresh(tmp_path):
    calls = []

    async def extract():
        calls.append("extract")
        return "done"

    pipeline = WorldPipeline(tmp_path / "state.json")
    pipeline.records["world"] = {"signature": "old", "status": "failed", "next_step": 1}
    for _ in range(2):
        asyncio.run(pipeline.execute("world", "new", [("Extract", extract)],
                                     on_stage=lambda *_: None, stopped=lambda: False))
    assert calls == ["extract", "extract"]


def test_source_changes_and_scope_invalidate_resume(tmp_path):
    folder = tmp_path / "Journal"
    folder.mkdir()
    note = folder / "note.md"
    note.write_text("original", encoding="utf-8")
    original = source_signature(tmp_path, ["Journal"], {"model": "one"})
    assert original != source_signature(tmp_path, ["Journal"], {"model": "two"})
    (tmp_path / "other.md").write_text("not selected", encoding="utf-8")
    assert original == source_signature(tmp_path, ["Journal"], {"model": "one"})
    note.write_text("changed contents", encoding="utf-8")
    assert original != source_signature(tmp_path, ["Journal"], {"model": "one"})


def test_advanced_changes_discard_partial_checkpoint_but_keep_last_success(tmp_path):
    pipeline = WorldPipeline(tmp_path / "state.json")
    pipeline.records["world"] = {"status": "failed", "next_step": 4, "last_completed": "yesterday"}
    pipeline.invalidate("world")
    reloaded = WorldPipeline(pipeline.state_path)
    assert reloaded.get("world") == {"status": "idle", "next_step": 0, "summary": {}, "last_completed": "yesterday"}
