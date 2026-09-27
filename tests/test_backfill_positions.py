"""Recovering fact positions without re-running the model."""
import hashlib
import json
from pathlib import Path

import pytest

from extraction_pipeline.backfill_positions import Report, backfill
from extraction_pipeline.config import Settings

NOTE = "sessions/session-1.md"
BODY = "# Session 1\n\nГанс пришёл первым и сел у огня.\n\nПозже Ганс вышел последним.\n"


@pytest.fixture
def settings() -> Settings:
    return Settings(
        vault_path=Path("."), output_path=Path("."), model="m", prompts_dir=Path("prompts"),
    )


def _world(tmp_path: Path, body: str = BODY, **envelope_overrides) -> tuple[Path, Path, Path]:
    vault = tmp_path / "vault"
    (vault / "sessions").mkdir(parents=True)
    (vault / NOTE).write_text(body, encoding="utf-8")

    process = tmp_path / "process"
    (process / "characters").mkdir(parents=True)
    envelope = {
        "note_path": NOTE,
        "note_sha256": hashlib.sha256(body.encode("utf-8")).hexdigest(),
        "schema": "characters", "chunk_index": 0, "chunk_total": 1,
        "model": "m", "prompt_version": "1.6.0", "layer": "canon",
        "generated_at": "2026-01-01T00:00:00Z", "rejected": [], "flags": [],
        "stats": {"entity_count": 1, "quote_checks": 2, "quote_matches": 2,
                  "quote_match_rate": 1.0, "retries": 0, "duration_ms": 1},
        "entities": [{"name": "Ганс", "facts": [
            {"quote": "Позже Ганс вышел последним", "verified": True},
            {"quote": "Ганс пришёл первым", "verified": True},
        ]}],
    }
    envelope.update(envelope_overrides)
    path = process / "characters" / "session-1.chunk-0.json"
    path.write_text(json.dumps(envelope, ensure_ascii=False), encoding="utf-8")
    return vault, process, path


def _facts(path: Path) -> list[dict]:
    return json.loads(path.read_text(encoding="utf-8"))["entities"][0]["facts"]


def test_backfill_positions_every_fact_it_can_find(tmp_path, settings):
    vault, process, path = _world(tmp_path)

    report = backfill(process, vault, settings)

    assert report.facts_positioned == 2
    assert report.files_updated == 1
    assert report.coverage == 1.0
    later, first = _facts(path)
    assert first["position"] < later["position"]  # written order, not the model's output order


def test_backfill_matches_what_extraction_would_have_recorded(tmp_path, settings):
    # The whole argument for backfilling instead of re-extracting: the
    # position is computed from the chunk, so both routes agree exactly.
    from extraction_pipeline.chunking import chunk_note
    from extraction_pipeline.discovery import _split_frontmatter
    from extraction_pipeline.validation import verify_quotes

    vault, process, path = _world(tmp_path)
    backfill(process, vault, settings)

    frontmatter, body = _split_frontmatter(BODY, NOTE)
    chunk = chunk_note("session-1", frontmatter, body, settings.chunk_budget_chars)[0]
    fresh, _, _, _ = verify_quotes(
        [{"name": "Ганс", "facts": ["Позже Ганс вышел последним", "Ганс пришёл первым"]}],
        chunk.text, keep_unverified=True,
    )

    assert [f["position"] for f in _facts(path)] == [f["position"] for f in fresh[0]["facts"]]


def test_a_quote_that_cannot_be_found_is_left_alone(tmp_path, settings):
    vault, process, path = _world(tmp_path)
    envelope = json.loads(path.read_text(encoding="utf-8"))
    envelope["entities"][0]["facts"].append({"quote": "этого нет в тексте", "verified": False})
    path.write_text(json.dumps(envelope, ensure_ascii=False), encoding="utf-8")

    report = backfill(process, vault, settings)

    assert report.facts_unlocatable == 1
    assert "position" not in _facts(path)[-1]
    assert report.coverage == pytest.approx(2 / 3)


def test_backfill_is_idempotent(tmp_path, settings):
    vault, process, path = _world(tmp_path)
    backfill(process, vault, settings)
    before = _facts(path)

    second = backfill(process, vault, settings)

    assert second.facts_positioned == 0
    assert second.facts_already_positioned == 2
    assert second.files_updated == 0
    assert _facts(path) == before


def test_an_edited_note_is_skipped_not_guessed_at(tmp_path, settings):
    # The note still contains both quotes, so positions could be computed
    # — they'd just be wrong relative to what the model actually read.
    vault, process, path = _world(tmp_path)
    (vault / NOTE).write_text("# Session 1\n\nВставка.\n\n" + BODY, encoding="utf-8")

    report = backfill(process, vault, settings)

    assert report.facts_positioned == 0
    assert len(report.files_skipped) == 1
    assert "edited since extraction" in report.files_skipped[0][1]
    assert all("position" not in f for f in _facts(path))


def test_a_missing_note_is_skipped(tmp_path, settings):
    vault, process, path = _world(tmp_path)
    (vault / NOTE).unlink()

    report = backfill(process, vault, settings)

    assert report.files_skipped and report.facts_positioned == 0


def test_a_top_level_quote_gets_a_position_too(tmp_path, settings):
    # threads and relationships carry `quote` instead of a `facts` list.
    vault, process, path = _world(tmp_path)
    envelope = json.loads(path.read_text(encoding="utf-8"))
    envelope["entities"] = [{"description": "t", "quote": {"quote": "Ганс пришёл первым", "verified": True}}]
    path.write_text(json.dumps(envelope, ensure_ascii=False), encoding="utf-8")

    backfill(process, vault, settings)

    entity = json.loads(path.read_text(encoding="utf-8"))["entities"][0]
    assert entity["quote"]["position"] > 0


def test_report_counts_nothing_for_an_empty_process_dir(tmp_path, settings):
    empty = tmp_path / "process"
    empty.mkdir()
    report = backfill(empty, tmp_path / "vault", settings)
    assert (report.facts_positioned, report.files_updated, report.coverage) == (0, 0, 0.0)
    assert isinstance(report, Report)


def test_backfill_reaches_notes_in_nested_vault_folders(tmp_path, settings):
    # A vault with folders keeps that structure under each schema dir, so
    # a one-level glob finds nothing at all for most real worlds.
    nested = "chapters/03. Разлом/Состояние.md"
    body = "# Состояние\n\nГанс пришёл первым.\n"
    vault = tmp_path / "vault"
    (vault / "chapters" / "03. Разлом").mkdir(parents=True)
    (vault / nested).write_text(body, encoding="utf-8")

    process = tmp_path / "process"
    deep = process / "characters" / "chapters" / "03. Разлом"
    deep.mkdir(parents=True)
    (deep / "Состояние.chunk-0.json").write_text(json.dumps({
        "note_path": nested,
        "note_sha256": hashlib.sha256(body.encode("utf-8")).hexdigest(),
        "schema": "characters", "chunk_index": 0, "chunk_total": 1,
        "model": "m", "prompt_version": "1.6.0", "layer": "canon",
        "generated_at": "2026-01-01T00:00:00Z", "rejected": [], "flags": [],
        "stats": {"entity_count": 1, "quote_checks": 1, "quote_matches": 1,
                  "quote_match_rate": 1.0, "retries": 0, "duration_ms": 1},
        "entities": [{"name": "Ганс", "facts": [{"quote": "Ганс пришёл первым", "verified": True}]}],
    }, ensure_ascii=False), encoding="utf-8")

    report = backfill(process, vault, settings)

    assert report.facts_positioned == 1
    assert report.files_updated == 1
