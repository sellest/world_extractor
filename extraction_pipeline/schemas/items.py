"""Pydantic schema for the `items` extraction (R9).

Objects the story fights over: artefacts, weapons, armour, devices,
documents. A separate pass rather than a field on characters, because an
item outlives whoever is carrying it this chapter — `held_by` and
`located_at` are where it is NOW, per this note, not what it is.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict


class ItemEntity(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    aliases: list[str] = []
    kind: Literal["artifact", "weapon", "armour", "device", "document", "substance", "other"] | None = None
    held_by: str | None = None
    located_at: str | None = None
    facts: list[str] = []  # what we ask the model for; persisted output turns
    # each entry into {"quote": ..., "verified": bool} — see validation.py's
    # verify_quotes(keep_unverified=True)


class ItemExtractionResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entities: list[ItemEntity] = []
