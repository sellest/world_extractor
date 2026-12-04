"""A run with no explicit --schema runs every pass the entity types define.

That list used to live in config.yaml as well, where it could drift from the
code: that is how `items` and `factions` sat unused through a 1010-unit run.
"""
from pathlib import Path

from extraction_pipeline import entity_types
from extraction_pipeline.config import load_settings
from extraction_pipeline.runner import _passes

CONFIG = Path(__file__).resolve().parents[1] / "extraction_pipeline" / "config.yaml"


def test_a_run_without_schema_runs_every_entity_type(tmp_path):
    settings = load_settings(CONFIG, output_path=tmp_path)
    schemas, _, _ = _passes(settings, None)
    assert schemas == entity_types.defaults().schemas
    assert schemas[-1] == "relationships"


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
