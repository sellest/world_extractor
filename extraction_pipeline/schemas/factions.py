"""Pydantic schema for the `factions` extraction (R9).

Bodies of people that act as one: cults, orders, councils, houses,
companies. A separate pass because the characters pass has nowhere to put
them — in the current corpus "Культ Дракона" is a *character* whose role
reads "Эретическая фракция", with 37 facts hanging off it.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict


class FactionEntity(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    aliases: list[str] = []
    kind: Literal["state", "military", "religious", "criminal",
                  "commercial", "arcane", "political", "other"] | None = None
    leader: str | None = None
    members: list[str] = []
    based_at: str | None = None
    facts: list[str] = []  # what we ask the model for; persisted output turns
    # each entry into {"quote": ..., "verified": bool} — see validation.py's
    # verify_quotes(keep_unverified=True)


class FactionExtractionResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entities: list[FactionEntity] = []
