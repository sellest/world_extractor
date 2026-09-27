"""
Pydantic schema for the Path 2 alias-match pass (see alias_merge.py):
given one new name and a shortlist of already-known entities, asks the
model which one — if any — the new name is really an alias of. Always a
proposal; the user confirms before anything is written to
name_groups.json.

Deliberately NOT part of SCHEMA_REGISTRY in __init__.py, same reasoning
as name_groups.py: this runs its own small driver, not the per-note
runner."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict


class AliasMatchResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    matches_existing: bool
    matched_canonical_name: str | None = None
    confidence: Literal["high", "medium", "low"]
    reasoning: str
