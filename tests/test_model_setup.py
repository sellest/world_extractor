from pathlib import Path

import pytest

from extraction_pipeline.control import model_setup as ms


# ---------------- save_model_choice ----------------

def test_save_model_choice_rewrites_only_the_model_line(tmp_path: Path):
    config = tmp_path / "config.yaml"
    config.write_text(
        "# a helpful comment\n"
        "vault_path: \"D:/Somewhere\"\n"
        "provider: \"openai\"\n"
        "model: \"gpt-old\"\n"
        "concurrency: 8\n",
        encoding="utf-8",
    )
    ms.save_model_choice(config, "gpt-new", "openai")
    text = config.read_text(encoding="utf-8")
    assert '# a helpful comment' in text
    assert 'vault_path: "D:/Somewhere"' in text
    assert 'model: "gpt-new"' in text
    assert 'concurrency: 8' in text
    assert "gpt-old" not in text


def test_save_model_choice_inserts_a_provider_line_into_an_older_config(tmp_path: Path):
    # config.yaml predates providers: no `provider:` line to rewrite.
    config = tmp_path / "config.yaml"
    config.write_text('# keep me\nmodel: "old-model"\nconcurrency: 1\n', encoding="utf-8")

    ms.save_model_choice(config, "claude-opus-5", provider="anthropic")

    text = config.read_text(encoding="utf-8")
    assert "# keep me" in text
    assert 'provider: "anthropic"\nmodel: "claude-opus-5"' in text
    assert text.count("provider:") == 1


def test_save_model_choice_rewrites_an_existing_provider_line(tmp_path: Path):
    config = tmp_path / "config.yaml"
    config.write_text('provider: "anthropic"\nmodel: "claude-opus-5"\n', encoding="utf-8")

    ms.save_model_choice(config, "gpt-x", provider="openai")

    text = config.read_text(encoding="utf-8")
    assert 'provider: "openai"' in text and 'model: "gpt-x"' in text
    assert text.count("provider:") == 1


def test_a_saved_provider_round_trips_through_load_settings(tmp_path: Path):
    from extraction_pipeline.config import load_settings
    config = tmp_path / "config.yaml"
    config.write_text('vault_path: "."\noutput_path: "."\nmodel: "old-model"\n', encoding="utf-8")

    ms.save_model_choice(config, "gpt-x", provider="openai")

    settings = load_settings(config)
    assert (settings.provider, settings.model) == ("openai", "gpt-x")


def test_save_model_choice_raises_if_no_model_line(tmp_path: Path):
    config = tmp_path / "config.yaml"
    config.write_text("vault_path: \"x\"\n", encoding="utf-8")
    with pytest.raises(ValueError, match="no `model:` line"):
        ms.save_model_choice(config, "gpt-x", "openai")


# ---------------- save_concurrency ----------------

def test_save_concurrency_rewrites_only_that_line(tmp_path: Path):
    config = tmp_path / "config.yaml"
    config.write_text(
        "# why this number matters\n"
        "concurrency: 1\n"
        "min_note_chars: 200\n",
        encoding="utf-8",
    )
    ms.save_concurrency(config, 8)
    text = config.read_text(encoding="utf-8")
    assert "# why this number matters" in text
    assert "concurrency: 8" in text
    assert "min_note_chars: 200" in text


def test_save_concurrency_rejects_less_than_one(tmp_path: Path):
    config = tmp_path / "config.yaml"
    config.write_text("concurrency: 4\n", encoding="utf-8")
    with pytest.raises(ValueError, match="at least 1"):
        ms.save_concurrency(config, 0)
    assert "concurrency: 4" in config.read_text(encoding="utf-8")


def test_save_concurrency_needs_the_line_to_exist(tmp_path: Path):
    config = tmp_path / "config.yaml"
    config.write_text('model: "x"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="no `concurrency:` line"):
        ms.save_concurrency(config, 8)


def test_every_provider_has_a_default_concurrency():
    from extraction_pipeline.providers import PROVIDERS
    assert set(ms.DEFAULT_CONCURRENCY) == set(PROVIDERS)
