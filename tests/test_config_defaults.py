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


def test_public_defaults_have_no_machine_specific_paths():
    settings = load_settings(CONFIG)
    assert not settings.vault_path.is_absolute()
    assert not settings.output_path.is_absolute()
    assert settings.provider == "openai" and settings.concurrency == 1


def test_dashboard_choices_use_an_ignored_copy_of_the_defaults(tmp_path, monkeypatch):
    from extraction_pipeline import config
    from extraction_pipeline.control.model_setup import save_model_choice
    public = tmp_path / "config.yaml"
    public.write_bytes(CONFIG.read_bytes())
    original = public.read_bytes()
    monkeypatch.setattr(config, "__file__", str(tmp_path / "config.py"))
    assert config.default_config_path() == public
    local = config.ensure_local_config()
    save_model_choice(local, "chosen-model", "anthropic")
    saved = local.read_bytes()
    assert config.default_config_path() == local
    assert config.ensure_local_config().read_bytes() == saved
    assert public.read_bytes() == original
    assert load_settings(local).model == "chosen-model"
