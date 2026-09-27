"""Pydantic schema for the `threads` extraction (R9)."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict


class ThreadEntity(BaseModel):
    model_config = ConfigDict(extra="forbid")
    description: str
    kind: Literal["hook", "promise", "prophecy", "debt", "mystery", "other"]
    raised_by: str | None = None
    involves: list[str] = []
    status: Literal["open", "resolved", "unknown"]
    quote: str  # what we ask the model for; persisted output turns this into
    # {"quote": ..., "verified": bool} — see validation.py's
    # verify_quotes(keep_unverified=True)


class ThreadExtractionResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entities: list[ThreadEntity] = []
