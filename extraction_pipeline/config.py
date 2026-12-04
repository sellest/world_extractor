"""
Typed configuration for the extraction pipeline (R2, R3, R4, R8).

Loaded from config.yaml and overridable by CLI flags (see cli.py).
"""
from __future__ import annotations

from pathlib import Path
import shutil

import yaml
from pydantic import BaseModel, Field


def default_config_path() -> Path:
    local = Path(__file__).with_name("config.local.yaml")
    return local if local.is_file() else Path(__file__).with_name("config.yaml")


def ensure_local_config() -> Path:
    """Dashboard edits belong to an ignored local copy, not public defaults."""
    local = Path(__file__).with_name("config.local.yaml")
    if not local.exists():
        shutil.copyfile(Path(__file__).with_name("config.yaml"), local)
    return local


class Settings(BaseModel):
    vault_path: Path
    output_path: Path

    exclude_dirs: list[str] = Field(default_factory=list)

    # What this run is extracting: "canon" (what's true in the world) or
    # "account" (what someone recorded or believes). Every note of one run
    # shares it — the CLI's --layer sets it, and it ends up on every fact
    # in the database.
    layer: str = "canon"

    # Which API answers: "anthropic" or "openai", reached with a key (see
    # api_keys.py).
    provider: str = "openai"
    model: str = "gpt-6-luna"

    concurrency: int = 1
    min_note_chars: int = 200

    # Chunk size, in characters. What limits a chunk is not how much the
    # model can READ: it's how much it will bother to report from one call.
    # Measured on the real vault, fact density falls from ~287 chars/fact at
    # 1-2.5k-char chunks to ~717 at 10-20k, and a long chunk can also blow
    # the output token cap outright and lose the whole unit. Part of the
    # cache key: changing it re-extracts everything.
    max_chunk_chars: int = 2500

    schemas: list[str] = Field(default_factory=lambda: ["characters", "locations", "events", "threads"])
    prompts_dir: Path = Path("prompts")

    @property
    def chunk_budget_chars(self) -> int:
        """Content budget for one chunk, in characters (R3.1)."""
        return self.max_chunk_chars


def load_settings(config_path: Path, **overrides) -> Settings:
    with open(config_path, "r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    raw.update({k: v for k, v in overrides.items() if v is not None})
    return Settings.model_validate(raw)
