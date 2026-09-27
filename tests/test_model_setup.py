from pathlib import Path

import pytest

from extraction_pipeline.control import model_setup as ms


# ---------------- recommend_model ----------------

@pytest.mark.parametrize("vram_gb,expected_model", [
    (32.0, "qwen3:32b"),
    (23.0, "qwen3:32b"),   # exact tier boundary
    (22.9, "qwen3:14b"),   # just under it
    (13.0, "qwen3:14b"),
    (9.0, "qwen3:8b"),
    (6.0, "qwen3:4b"),
    (4.0, "qwen3:1.7b"),
    (0.0, "qwen3:0.6b"),
    (1.5, "qwen3:0.6b"),   # below every real tier still lands on the floor
])
def test_recommend_model_picks_the_largest_tier_that_fits(vram_gb, expected_model):
    assert ms.recommend_model(vram_gb)["model"] == expected_model


def test_recommend_model_result_shape():
    result = ms.recommend_model(24.0)
    assert set(result) == {"model", "approx_size_gb", "note"}
    assert result["approx_size_gb"] > 0


# ---------------- list_installed_models / find_installed ----------------

class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


def test_list_installed_models_returns_the_models_array(monkeypatch):
    payload = {"models": [{"name": "qwen3:32b", "size": 20201253829}]}
    monkeypatch.setattr(ms.requests, "get", lambda *a, **k: _FakeResponse(payload))
    assert ms.list_installed_models("http://x") == payload["models"]


def test_find_installed_matches_by_name(monkeypatch):
    payload = {"models": [{"name": "qwen3:32b", "size": 1}, {"name": "qwen3:14b", "size": 2}]}
    monkeypatch.setattr(ms.requests, "get", lambda *a, **k: _FakeResponse(payload))
    found = ms.find_installed("http://x", "qwen3:14b")
    assert found == {"name": "qwen3:14b", "size": 2}


def test_find_installed_returns_none_when_missing(monkeypatch):
    monkeypatch.setattr(ms.requests, "get", lambda *a, **k: _FakeResponse({"models": []}))
    assert ms.find_installed("http://x", "qwen3:32b") is None


# ---------------- pull_model_stream ----------------

class _FakeStreamResponse:
    def __init__(self, lines: list[bytes]):
        self._lines = lines

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def raise_for_status(self):
        pass

    def iter_lines(self):
        return iter(self._lines)


def test_pull_model_stream_yields_parsed_progress_dicts(monkeypatch):
    lines = [
        b'{"status": "pulling manifest"}',
        b'{"status": "downloading", "completed": 5, "total": 10}',
        b'{"status": "success"}',
    ]
    monkeypatch.setattr(ms.requests, "post", lambda *a, **k: _FakeStreamResponse(lines))
    events = list(ms.pull_model_stream("http://x", "qwen3:32b"))
    assert events == [
        {"status": "pulling manifest"},
        {"status": "downloading", "completed": 5, "total": 10},
        {"status": "success"},
    ]


def test_pull_model_stream_skips_blank_keepalive_lines(monkeypatch):
    lines = [b"", b'{"status": "success"}']
    monkeypatch.setattr(ms.requests, "post", lambda *a, **k: _FakeStreamResponse(lines))
    assert list(ms.pull_model_stream("http://x", "qwen3:32b")) == [{"status": "success"}]


# ---------------- save_model_choice ----------------

def test_save_model_choice_rewrites_only_the_model_line(tmp_path: Path):
    config = tmp_path / "config.yaml"
    config.write_text(
        "# a helpful comment\n"
        "vault_path: \"D:/Somewhere\"\n"
        "model: \"qwen3:32b\"\n"
        "ollama_base_url: \"http://localhost:11434\"\n",
        encoding="utf-8",
    )
    ms.save_model_choice(config, "qwen3:14b")
    text = config.read_text(encoding="utf-8")
    assert '# a helpful comment' in text
    assert 'vault_path: "D:/Somewhere"' in text
    assert 'model: "qwen3:14b"' in text
    assert 'ollama_base_url: "http://localhost:11434"' in text
    assert "qwen3:32b" not in text


def test_save_model_choice_inserts_a_provider_line_into_an_older_config(tmp_path: Path):
    # config.yaml predates providers: no `provider:` line to rewrite.
    config = tmp_path / "config.yaml"
    config.write_text('# keep me\nmodel: "qwen3:32b"\nollama_base_url: "x"\n', encoding="utf-8")

    ms.save_model_choice(config, "claude-opus-5", provider="anthropic")

    text = config.read_text(encoding="utf-8")
    assert "# keep me" in text
    assert 'provider: "anthropic"\nmodel: "claude-opus-5"' in text
    assert text.count("provider:") == 1


def test_save_model_choice_rewrites_an_existing_provider_line(tmp_path: Path):
    config = tmp_path / "config.yaml"
    config.write_text('provider: "anthropic"\nmodel: "claude-opus-5"\n', encoding="utf-8")

    ms.save_model_choice(config, "qwen3:14b", provider="ollama")

    text = config.read_text(encoding="utf-8")
    assert 'provider: "ollama"' in text and 'model: "qwen3:14b"' in text
    assert text.count("provider:") == 1


def test_a_saved_provider_round_trips_through_load_settings(tmp_path: Path):
    from extraction_pipeline.config import load_settings
    config = tmp_path / "config.yaml"
    config.write_text('vault_path: "."\noutput_path: "."\nmodel: "qwen3:32b"\n', encoding="utf-8")

    ms.save_model_choice(config, "gpt-x", provider="openai")

    settings = load_settings(config)
    assert (settings.provider, settings.model) == ("openai", "gpt-x")


def test_save_model_choice_raises_if_no_model_line(tmp_path: Path):
    config = tmp_path / "config.yaml"
    config.write_text("vault_path: \"x\"\n", encoding="utf-8")
    with pytest.raises(ValueError, match="no `model:` line"):
        ms.save_model_choice(config, "qwen3:14b")


# ---------------- _drain_pull / Installer ----------------

def _fake_stream(events):
    def stream_fn(base_url, model):
        yield from events
    return stream_fn


def test_drain_pull_tracks_progress_and_clears_active_on_success():
    state = {}
    events = [
        {"status": "pulling manifest"},
        {"status": "downloading", "completed": 5, "total": 10},
        {"status": "downloading", "completed": 10, "total": 10},
        {"status": "success"},
    ]
    ms._drain_pull(state, "http://x", "qwen3:14b", stream_fn=_fake_stream(events))
    assert state["active"] is False
    assert state["status"] == "success"
    assert state["completed"] == 10 and state["total"] == 10
    assert state["error"] is None


def test_drain_pull_records_an_error_and_still_clears_active():
    def stream_fn(base_url, model):
        raise RuntimeError("connection refused")
        yield  # pragma: no cover - never reached, makes this a generator

    state = {}
    ms._drain_pull(state, "http://x", "qwen3:14b", stream_fn=stream_fn)
    assert state["active"] is False
    assert "connection refused" in state["error"]


def test_installer_will_not_start_a_second_pull_while_one_is_active():
    installer = ms.Installer()
    installer.state["active"] = True
    started = installer.start("http://x", "qwen3:14b")
    assert started is False


def test_installer_start_runs_the_pull_and_updates_state():
    import time
    installer = ms.Installer(stream_fn=_fake_stream([{"status": "success"}]))
    assert installer.start("http://x", "qwen3:14b") is True
    for _ in range(200):  # background thread; give it a moment to finish
        if not installer.state["active"]:
            break
        time.sleep(0.01)
    assert installer.state["status"] == "success"
    assert installer.state["active"] is False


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


def test_a_local_model_defaults_to_one_note_at_a_time():
    # The whole point: an API provider gets parallelism, Ollama does not.
    assert ms.DEFAULT_CONCURRENCY["ollama"] == 1
    assert {p: n for p, n in ms.DEFAULT_CONCURRENCY.items() if p != "ollama"} == {
        "anthropic": 8, "openai": 8, "gigachat": 8,
    }


def test_every_provider_has_a_default_concurrency():
    from extraction_pipeline.providers import PROVIDERS
    assert set(ms.DEFAULT_CONCURRENCY) == set(PROVIDERS)
