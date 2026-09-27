"""The shipped config.yaml IS the "default: all" the UI and CLI mean.

A pass that exists in code but is missing from this list is silently never
run: `--schema` defaults to None, which falls through to settings.schemas.
That is how `items` and `factions` sat unused through a 1010-unit run.
"""
from pathlib import Path

from extraction_pipeline.config import load_settings
from extraction_pipeline.schemas import ALL_SCHEMAS

CONFIG = Path(__file__).resolve().parents[1] / "extraction_pipeline" / "config.yaml"


def test_the_shipped_config_runs_every_schema_we_have():
    settings = load_settings(CONFIG)
    assert set(settings.schemas) == set(ALL_SCHEMAS), (
        "config.yaml's `schemas:` list has drifted from ALL_SCHEMAS — a run with no "
        f"explicit --schema would skip {sorted(set(ALL_SCHEMAS) - set(settings.schemas))}"
    )
