"""Pydantic schema for the `events` extraction (R9)."""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class EventEntity(BaseModel):
    model_config = ConfigDict(extra="forbid")
    summary: str
    participants: list[str] = []
    location: str | None = None
    time_marker: str | None = None
    anchor: str | None = None
    absolute_date: str | None = None
    facts: list[str] = []  # what we ask the model for; persisted output turns
    # each entry, and the top-level `quote` below, into {"quote": ...,
    # "verified": bool} — see validation.py's verify_quotes(keep_unverified=True)
    quote: str


class EventExtractionResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entities: list[EventEntity] = []
