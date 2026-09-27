"""Pydantic schema for the `characters` extraction (R9).

Identity and facts only — relationships are a separate pass (see
relationships.py) because asking a 32B model to fill two structured
arrays in one response reliably shortchanges the second one."""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class CharacterEntity(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    aliases: list[str] = []
    role: str | None = None
    facts: list[str] = []  # what we ask the model for; persisted output turns
    # each entry into {"quote": ..., "verified": bool} — see validation.py's
    # verify_quotes(keep_unverified=True)


class CharacterExtractionResult(BaseModel):
    """What we ask the model for: only the entities array (R9)."""
    model_config = ConfigDict(extra="forbid")
    entities: list[CharacterEntity] = []
