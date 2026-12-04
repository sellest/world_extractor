"""
Setup tab support: persist the extraction provider, model and concurrency
into config.local.yaml — the one model the whole tool then uses everywhere
(no multi-model pipeline; see the WORLD_INDEX design discussion).
"""
from __future__ import annotations

import re
from pathlib import Path

_MODEL_LINE = re.compile(r'^model:\s*.*$', re.MULTILINE)
_PROVIDER_LINE = re.compile(r'^provider:\s*.*$', re.MULTILINE)
_CONCURRENCY_LINE = re.compile(r'^concurrency:\s*.*$', re.MULTILINE)

# How many notes to extract at once, per provider. An API call spends
# nearly all its wall time waiting on the network, so running several at
# once is the difference between a full-vault scan taking hours and taking
# days.
DEFAULT_CONCURRENCY = {"anthropic": 8, "openai": 8}


def save_model_choice(config_path: Path, model: str, provider: str) -> None:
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
