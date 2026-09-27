"""Pydantic schema for the `locations` extraction (R9)."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict


class LocationEntity(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    aliases: list[str] = []
    type: Literal["settlement", "building", "region", "plane", "other"] | None = None
    parent_location: str | None = None
    facts: list[str] = []  # what we ask the model for; persisted output turns
    # each entry into {"quote": ..., "verified": bool} — see validation.py's
    # verify_quotes(keep_unverified=True)


class LocationExtractionResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entities: list[LocationEntity] = []
