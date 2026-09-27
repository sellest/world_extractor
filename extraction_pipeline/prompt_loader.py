"""R8 — prompt files: one per schema, versioned via YAML frontmatter."""
from __future__ import annotations

from pathlib import Path

import yaml


def load_prompt(path: Path) -> tuple[str, str]:
    raw = path.read_text(encoding="utf-8")
    if not raw.startswith("---"):
        raise ValueError(f"prompt file {path} is missing YAML frontmatter with a 'version'")
    _, fm_text, body = raw.split("---", 2)
    fm = yaml.safe_load(fm_text) or {}
    version = fm.get("version")
    if not version:
        raise ValueError(f"prompt file {path} frontmatter has no 'version'")
    return str(version), body.strip()
