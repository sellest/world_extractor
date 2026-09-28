"""The layer registry — one dict every surface reads instead of its own list."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from extraction_pipeline import layers


def test_every_layer_has_a_label_and_a_description():
    for name, spec in layers.LAYERS.items():
        assert spec.label and spec.description, name


def test_extractable_is_a_subset_of_all():
    assert set(layers.EXTRACTABLE_LAYERS) <= set(layers.ALL_LAYERS)


def test_plan_is_queryable_but_not_extractable():
    """The database has always accepted it and nothing produces it — marking a
    note as a plan is a decision made when writing notes, not reading them."""
    assert layers.PLAN in layers.ALL_LAYERS
    assert layers.PLAN not in layers.EXTRACTABLE_LAYERS


def test_reference_is_extractable():
    assert layers.REFERENCE in layers.EXTRACTABLE_LAYERS


def test_select_options_are_ordered_and_labelled():
    options = layers.select_options(extractable_only=True)
    assert list(options) == list(layers.EXTRACTABLE_LAYERS)
    assert all(" — " in label for label in options.values())


def test_select_options_can_offer_any():
    options = layers.select_options(include_any=True)
    assert list(options)[0] is None
    assert options[None] == "(any)"


def test_select_options_can_include_non_extractable():
    assert layers.PLAN in layers.select_options()
    assert layers.PLAN not in layers.select_options(extractable_only=True)


# --- the consumers all read the registry ----------------------------------

def test_the_extraction_cli_offers_exactly_the_extractable_layers():
    from extraction_pipeline import cli

    assert cli.EXTRACTABLE_LAYERS == layers.EXTRACTABLE_LAYERS


def test_the_world_registry_re_exports_the_same_constants():
    from world_index import worlds

    assert (worlds.CANON, worlds.ACCOUNT, worlds.REFERENCE) == (
        layers.CANON, layers.ACCOUNT, layers.REFERENCE)
    assert worlds.ALL_LAYERS == layers.ALL_LAYERS


def test_the_query_cli_and_mcp_server_accept_every_layer():
    from world_index import mcp_server

    assert mcp_server.VALID_LAYERS == set(layers.ALL_LAYERS)


def test_the_database_check_constraint_lists_every_layer():
    """The CHECK is SQL text, so it cannot import the registry — this is what
    stops the two drifting apart."""
    from world_index import db

    for name in layers.ALL_LAYERS:
        assert f"'{name}'" in db.SCHEMA_SQL


def test_the_envelope_accepts_extractable_layers_and_rejects_others():
    from pydantic import ValidationError

    from extraction_pipeline.schemas.envelope import ExtractionEnvelope

    def envelope(layer: str) -> dict:
        return {
            "note_path": "n.md", "note_sha256": "x", "layer": layer, "frontmatter": {},
            "schema": "characters", "prompt_version": "1.0.0", "model": "m",
            "extracted_at": "now", "chunk_index": 0, "chunk_total": 1,
            "entities": [], "rejected": [], "flags": [],
            "stats": {"entity_count": 0, "quote_checks": 0, "quote_matches": 0,
                      "quote_match_rate": 0.0, "retries": 0, "duration_ms": 0},
        }

    for name in layers.EXTRACTABLE_LAYERS:
        assert ExtractionEnvelope.model_validate(envelope(name)).layer == name
    with pytest.raises(ValidationError):
        ExtractionEnvelope.model_validate(envelope(layers.PLAN))
    with pytest.raises(ValidationError):
        ExtractionEnvelope.model_validate(envelope("nonsense"))
