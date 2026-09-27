"""
R4 — Ollama invocation, behind an interface so tests run without a GPU
(FakeOllamaClient below stands in for the real one).
"""
from __future__ import annotations

from typing import Protocol

import requests


class OllamaClient(Protocol):
    def generate(self, model: str, prompt: str, format_schema: dict, options: dict, keep_alive: str) -> str:
        """Return the model's raw text response (expected to be JSON)."""
        ...


class RealOllamaClient:
    # 300s was the original default, sized for the small test notes this
    # pipeline was first validated on. A real chapters/ note crashed a live
    # run past it (a single call genuinely took longer than 300s to
    # generate) — 900s gives real dense notes room without masking an
    # actually-hung request for too long.
    def __init__(self, base_url: str, timeout: float = 900.0):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def generate(self, model: str, prompt: str, format_schema: dict, options: dict, keep_alive: str) -> str:
        resp = requests.post(
            f"{self.base_url}/api/chat",
            json={
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "format": format_schema,
                "stream": False,
                "options": options,
                "keep_alive": keep_alive,
            },
            timeout=self.timeout,
        )
        resp.raise_for_status()
        return resp.json()["message"]["content"]


class FakeOllamaClient:
    """Test double. `responses` is consumed in order; a callable entry is
    invoked with (model, prompt, format_schema, options) instead of being
    returned verbatim, so a test can vary behaviour per call (e.g. fail
    twice then succeed)."""

    def __init__(self, responses: list):
        self._responses = list(responses)
        self.calls: list[dict] = []

    def generate(self, model: str, prompt: str, format_schema: dict, options: dict, keep_alive: str) -> str:
        self.calls.append({"model": model, "prompt": prompt, "format_schema": format_schema, "options": options})
        if not self._responses:
            raise AssertionError("FakeOllamaClient ran out of canned responses")
        item = self._responses.pop(0)
        return item(model, prompt, format_schema, options) if callable(item) else item
