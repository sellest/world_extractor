import json
import sqlite3
from pathlib import Path

import pytest

from world_index.db import create_schema
from extraction_pipeline import alias_merge as am
from extraction_pipeline.config import Settings
from extraction_pipeline.ollama_client import FakeOllamaClient

PROMPTS_DIR = Path(__file__).parent.parent / "prompts"


def make_settings(tmp_path: Path) -> Settings:
    return Settings.model_validate(dict(
        vault_path=tmp_path, output_path=tmp_path,
        model="qwen3:32b", num_predict=512, prompts_dir=PROMPTS_DIR,
    ))


def make_db(tmp_path: Path, entities: list[tuple[str, list[str]]]) -> Path:
    """entities: [(canonical_name, [alias, ...]), ...] — each entity's own
    canonical name is included in its aliases automatically, matching how
    build.py populates the real table."""
    db_path = tmp_path / "world.db"
    conn = sqlite3.connect(db_path)
    create_schema(conn)
    for entity_id, (canonical, aliases) in enumerate(entities, start=1):
        conn.execute("INSERT INTO entities (id, canonical_name, kind) VALUES (?, ?, 'character')", (entity_id, canonical))
        for alias in {canonical, *aliases}:
            conn.execute(
                "INSERT INTO aliases (entity_id, alias, normalized) VALUES (?, ?, ?)",
                (entity_id, alias, alias.strip().lower()),
            )
    conn.commit()
    conn.close()
    return db_path


# ---------------- load_known_entities / already_known ----------------

def test_load_known_entities_groups_aliases_by_entity(tmp_path):
    db_path = make_db(tmp_path, [("Baron Vex", ["Vex"]), ("Mira", [])])
    known = am.load_known_entities(db_path)
    by_name = {e.canonical_name: set(e.aliases) for e in known}
    assert by_name == {"Baron Vex": {"Baron Vex", "Vex"}, "Mira": {"Mira"}}


def test_already_known_matches_case_insensitively(tmp_path):
    db_path = make_db(tmp_path, [("Baron Vex", ["Vex"])])
    known = am.load_known_entities(db_path)
    assert am.already_known("vex", known).canonical_name == "Baron Vex"
    assert am.already_known("Someone New", known) is None


# ---------------- shortlist ----------------

def test_shortlist_ranks_by_similarity_and_respects_the_limit():
    known = [
        am.KnownEntity("Baron Vex", ["Baron Vex", "Vex"]),
        am.KnownEntity("Mira", ["Mira"]),
        am.KnownEntity("Waterdeep", ["Waterdeep"]),
    ]
    result = am.shortlist("Baron Veks", known, limit=1, min_ratio=0.5)
    assert result == [known[0]]


def test_shortlist_excludes_names_below_the_similarity_floor():
    known = [am.KnownEntity("Waterdeep", ["Waterdeep"])]
    assert am.shortlist("Baron Vex", known, min_ratio=0.5) == []


# ---------------- propose_match ----------------

def test_propose_match_returns_the_models_decision(tmp_path):
    candidates = [am.KnownEntity("Baron Vex", ["Baron Vex", "Vex"])]
    response = json.dumps({
        "matches_existing": True, "matched_canonical_name": "Baron Vex",
        "confidence": "high", "reasoning": "clear nickname",
    })
    client = FakeOllamaClient([response])

    result = am.propose_match("Baron Veks", candidates, make_settings(tmp_path), client)

    assert result.matches_existing is True
    assert result.matched_canonical_name == "Baron Vex"


def test_propose_match_rejects_a_hallucinated_match_name(tmp_path):
    candidates = [am.KnownEntity("Baron Vex", ["Baron Vex"])]
    response = json.dumps({
        "matches_existing": True, "matched_canonical_name": "Someone Else",
        "confidence": "high", "reasoning": "??",
    })
    client = FakeOllamaClient([response])

    with pytest.raises(RuntimeError, match="wasn't one of the candidates"):
        am.propose_match("Baron Veks", candidates, make_settings(tmp_path), client)


def test_propose_match_raises_after_exhausting_retries_on_bad_structure(tmp_path):
    client = FakeOllamaClient(["not json"] * 3)
    with pytest.raises(RuntimeError, match="failed after retries"):
        am.propose_match("Baron Veks", [am.KnownEntity("Baron Vex", ["Baron Vex"])], make_settings(tmp_path), client)


# ---------------- check_names ----------------

def test_check_names_covers_already_known_no_candidates_and_proposed(tmp_path):
    db_path = make_db(tmp_path, [("Baron Vex", ["Vex"])])
    response = json.dumps({
        "matches_existing": True, "matched_canonical_name": "Baron Vex",
        "confidence": "high", "reasoning": "nickname",
    })
    client = FakeOllamaClient([response])

    results = am.check_names(
        ["Vex", "Some Unrelated Place", "Baron Veks"], db_path, make_settings(tmp_path), client,
    )

    by_name = {r["name"]: r for r in results}
    assert by_name["Vex"]["status"] == "already_known"
    assert by_name["Some Unrelated Place"]["status"] == "no_candidates"
    assert by_name["Baron Veks"]["status"] == "proposed"
    assert by_name["Baron Veks"]["matched"] == "Baron Vex"
    assert by_name["Baron Veks"]["candidates"][0]["canonical_name"] == "Baron Vex"


def test_check_names_skips_blank_lines(tmp_path):
    db_path = make_db(tmp_path, [("Baron Vex", [])])
    progress = []
    results = am.check_names(
        ["", "  ", "Baron Vex"], db_path, make_settings(tmp_path), FakeOllamaClient([]),
        on_progress=lambda *tick: progress.append(tick),
    )
    assert len(results) == 1
    assert results[0]["name"] == "Baron Vex"
    assert progress == [(0, 1, "Baron Vex"), (1, 1, "complete")]


def test_check_names_surfaces_a_failed_proposal_as_an_error_row(tmp_path):
    db_path = make_db(tmp_path, [("Baron Vex", [])])
    client = FakeOllamaClient(["not json"] * 3)
    results = am.check_names(["Baron Veks"], db_path, make_settings(tmp_path), client)
    assert results[0]["status"] == "error"
    assert "failed after retries" in results[0]["error"]


# ---------------- apply_merge ----------------

def _write_groups(tmp_path: Path, groups: list[dict]) -> Path:
    path = tmp_path / "name_groups.json"
    path.write_text(json.dumps({"groups": groups}), encoding="utf-8")
    return path


def test_apply_merge_adds_the_new_name_to_an_existing_group(tmp_path):
    groups_path = _write_groups(tmp_path, [{"names": ["Baron Vex", "Vex"], "confidence": "high"}])
    report = am.apply_merge(groups_path, "Baron Vex", "Baron Veks")
    assert report["groups"] == [{"names": ["Baron Vex", "Vex", "Baron Veks"], "confidence": "high"}]
    assert json.loads(groups_path.read_text(encoding="utf-8")) == report


def test_apply_merge_creates_a_new_group_when_the_matched_name_has_none_yet(tmp_path):
    # e.g. a DB-only singleton: world.db knows "Mira" but name_groups.json
    # never mentioned her, since combine_entities treats ungrouped names as
    # their own singleton automatically.
    groups_path = _write_groups(tmp_path, [{"names": ["Baron Vex"], "confidence": "high"}])
    report = am.apply_merge(groups_path, "Mira", "Mira the Wise")
    assert {"names": ["Mira", "Mira the Wise"], "confidence": "high"} in report["groups"]
    assert len(report["groups"]) == 2


def test_apply_merge_does_not_duplicate_a_name_already_in_the_group(tmp_path):
    groups_path = _write_groups(tmp_path, [{"names": ["Baron Vex", "Vex"], "confidence": "high"}])
    report = am.apply_merge(groups_path, "Baron Vex", "Vex")
    assert report["groups"] == [{"names": ["Baron Vex", "Vex"], "confidence": "high"}]
