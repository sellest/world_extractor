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

    # Where `model` runs. "ollama" is local; "anthropic" and "openai" are
    # frontier APIs reached with a key (see api_keys.py). A separate field
    # rather than a prefix on `model`: Ollama tags already contain ":" and
    # "/", so "anthropic:claude-opus-5" couldn't be told apart from a tag.
    provider: str = "ollama"
    model: str = "qwen3:32b"
    ollama_base_url: str = "http://localhost:11434"

    num_ctx: int = 32768
    context_reserve_tokens: int = 4096
    chars_per_token_estimate: float = 3.5

    num_predict: int = 2048
    keep_alive: str = "30m"
    seed: int = 42
    temperature: float = 0.0
    repeat_penalty: float = 1.1

    concurrency: int = 1
    min_note_chars: int = 200

    # Hard cap on one chunk's content, in characters, overriding the num_ctx
    # derivation below. What limits a chunk is not how much the model can
    # READ: it's how much it will bother to report from one call. Measured on
    # the real vault, fact density falls from ~287 chars/fact at 1-2.5k-char
    # chunks to ~717 at 10-20k, and a long chunk can also blow the output
    # token cap outright and lose the whole unit. None keeps the old
    # context-derived behaviour.
    max_chunk_chars: int | None = None

    schemas: list[str] = Field(default_factory=lambda: ["characters", "locations", "events", "threads"])
    prompts_dir: Path = Path("prompts")

    @property
    def chunk_budget_chars(self) -> int:
        """Content budget for one chunk, in characters (R3.1, R4.1).

        There's no local tokenizer for qwen3, so this estimates from
        num_ctx minus a reserve for the prompt template, JSON schema, and
        generated output, using a conservative chars-per-token ratio
        rather than an exact count.
        """
        budget_tokens = self.num_ctx - self.context_reserve_tokens
        derived = int(budget_tokens * self.chars_per_token_estimate)
        # max_chunk_chars only ever tightens: a value above what the context
        # actually fits would truncate the prompt instead of the output.
        return min(derived, self.max_chunk_chars) if self.max_chunk_chars else derived


def load_settings(config_path: Path, **overrides) -> Settings:
    with open(config_path, "r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    raw.update({k: v for k, v in overrides.items() if v is not None})
    return Settings.model_validate(raw)
