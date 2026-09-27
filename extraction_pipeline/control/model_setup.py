"""
Setup tab support: recommend an Ollama model for the detected GPU, check
what's installed, pull one with live progress, and persist the choice
into config.yaml — the one model the whole tool then uses everywhere
(no multi-model pipeline; see the WORLD_INDEX design discussion).
"""
from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from typing import Callable, Iterator

import requests

# Sizes are approximate (Q4_K_M, the Ollama default quant) — real size is
# whatever Ollama reports once a model is actually installed, shown
# separately by list_installed_models. `min_vram_gb` is the total VRAM a
# tier needs: weights plus headroom for KV cache and everything else
# sharing the GPU (nothing precise — this pipeline's own num_ctx pushes
# context usage up further than a short chat would).
MODEL_TIERS: list[tuple[float, str, float, str]] = [
    (23.0, "qwen3:32b", 19.0, "Best quality — the size this pipeline was built and tested against."),
    (13.0, "qwen3:14b", 9.3, "Solid mid-range choice."),
    (9.0, "qwen3:8b", 5.2, "Usable; expect a few more quarantined/retried chunks than 32b."),
    (6.0, "qwen3:4b", 2.6, "Quality for structured extraction gets inconsistent below here."),
    (4.0, "qwen3:1.7b", 1.2, "Quality for structured extraction gets inconsistent below here."),
    (0.0, "qwen3:0.6b", 0.5, "Quality for structured extraction gets inconsistent below here."),
]

_MODEL_LINE = re.compile(r'^model:\s*.*$', re.MULTILINE)
_PROVIDER_LINE = re.compile(r'^provider:\s*.*$', re.MULTILINE)
_CONCURRENCY_LINE = re.compile(r'^concurrency:\s*.*$', re.MULTILINE)

# How many notes to extract at once, per provider. A local model owns the
# GPU, so a second request only queues behind the first — 1 is the honest
# number. An API call spends nearly all its wall time waiting on the
# network, so running several at once is the difference between a
# full-vault scan taking hours and taking days.
DEFAULT_CONCURRENCY = {"ollama": 1, "anthropic": 8, "openai": 8, "gigachat": 8}


def recommend_model(vram_gb: float) -> dict:
    """The largest model tier the given VRAM comfortably fits — MODEL_TIERS
    is sorted by descending requirement and ends at 0, so this always
    matches."""
    for min_vram, tag, approx_size_gb, note in MODEL_TIERS:
        if vram_gb >= min_vram:
            return {"model": tag, "approx_size_gb": approx_size_gb, "note": note}
    raise AssertionError("unreachable: MODEL_TIERS must end with a 0.0 floor")


def list_installed_models(base_url: str) -> list[dict]:
    r = requests.get(f"{base_url}/api/tags", timeout=5)
    r.raise_for_status()
    return r.json().get("models", [])


def find_installed(base_url: str, model: str) -> dict | None:
    """The installed-model entry matching `model` by exact tag, or None.
    Ollama's own :latest-implying comparisons aren't replicated here —
    config.yaml is expected to name the exact tag that was pulled."""
    for m in list_installed_models(base_url):
        if m.get("name") == model or m.get("model") == model:
            return m
    return None


def pull_model_stream(base_url: str, model: str) -> Iterator[dict]:
    """Yields Ollama's pull progress, one dict per streamed line — e.g.
    {"status": "pulling manifest"}, {"status": "downloading",
    "completed": N, "total": M}, ..., {"status": "success"}."""
    with requests.post(
        f"{base_url}/api/pull", json={"name": model, "stream": True}, stream=True, timeout=None,
    ) as resp:
        resp.raise_for_status()
        for line in resp.iter_lines():
            if line:
                yield json.loads(line)


def _drain_pull(state: dict, base_url: str, model: str, stream_fn: Callable = pull_model_stream) -> None:
    """Consumes pull_model_stream into a plain dict a UI timer can poll
    without blocking — kept separate from Installer so it's testable
    synchronously, with no thread involved."""
    state.update(active=True, model=model, status="starting", completed=0, total=0, error=None)
    try:
        for event in stream_fn(base_url, model):
            state["status"] = event.get("status", state["status"])
            if "completed" in event:
                state["completed"] = event["completed"]
            if "total" in event:
                state["total"] = event["total"]
    except Exception as e:  # noqa: BLE001 — surfaced to the UI, not swallowed
        state["error"] = str(e)
    finally:
        state["active"] = False


class Installer:
    """One in-flight `ollama pull` at a time, progress readable from
    `.state` by a UI timer — the pull itself runs in a background thread
    so it never blocks the event loop (a full qwen3 download takes
    minutes). `stream_fn` is injectable so tests never touch the network,
    the same way QueueManager takes a `launch_fn`."""

    def __init__(self, stream_fn: Callable = pull_model_stream):
        self._stream_fn = stream_fn
        self.state: dict = {
            "active": False, "model": None, "status": "", "completed": 0, "total": 0, "error": None,
        }

    def start(self, base_url: str, model: str) -> bool:
        """Returns False without starting anything if a pull is already
        running — never launch two pulls at once."""
        if self.state.get("active"):
            return False
        threading.Thread(
            target=_drain_pull, args=(self.state, base_url, model, self._stream_fn), daemon=True,
        ).start()
        return True


def save_model_choice(config_path: Path, model: str, provider: str = "ollama") -> None:
    """Rewrites just the `model:` and `provider:` lines in config.yaml in
    place. Not a yaml.safe_load/dump round-trip on purpose — that would
    silently strip every comment in the file, and this file is full of them.

    A config written before providers existed has no `provider:` line; one
    is inserted directly above `model:`, since the two only mean anything
    together."""
    text = config_path.read_text(encoding="utf-8")
    new_text, count = _MODEL_LINE.subn(f'model: "{model}"', text, count=1)
    if count == 0:
        raise ValueError(f"no `model:` line found in {config_path}")
    provider_line = f'provider: "{provider}"'
    new_text, count = _PROVIDER_LINE.subn(provider_line, new_text, count=1)
    if count == 0:
        new_text = _MODEL_LINE.sub(lambda m: f"{provider_line}\n{m.group(0)}", new_text, count=1)
    config_path.write_text(new_text, encoding="utf-8")


def save_concurrency(config_path: Path, concurrency: int) -> None:
    """Rewrites just the `concurrency:` line in config.yaml in place, for
    the same reason save_model_choice does it by regex: a yaml round-trip
    would strip every comment in the file.

    A config written before this was configurable still has the line (it
    has always had a default), so unlike `provider:` there is no insert
    case to handle."""
    if concurrency < 1:
        raise ValueError(f"concurrency must be at least 1, got {concurrency}")
    text = config_path.read_text(encoding="utf-8")
    new_text, count = _CONCURRENCY_LINE.subn(f"concurrency: {concurrency}", text, count=1)
    if count == 0:
        raise ValueError(f"no `concurrency:` line found in {config_path}")
    config_path.write_text(new_text, encoding="utf-8")
