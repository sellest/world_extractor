"""
Pydantic schema for the name-grouping pass: clusters entity names that
were extracted independently across chunks/notes and likely refer to the
same real-world character or location (e.g. "Каладвен" vs "Каладвен
д'Аранетт").

Deliberately NOT part of SCHEMA_REGISTRY in __init__.py — that registry
drives the per-note, per-chunk runner with quote verification against
source text; this pass runs once over a flat list of names with no
source text to verify against, so it has its own small driver in
group_names.py."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict


class NameGroup(BaseModel):
    model_config = ConfigDict(extra="forbid")
    names: list[str]
    confidence: Literal["high", "medium", "low"]


class NameGroupingResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    groups: list[NameGroup] = []
