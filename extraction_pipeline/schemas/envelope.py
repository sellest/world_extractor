"""
Shared building blocks and the output envelope (R9).

The envelope is assembled by the script; it is never sent to or returned
by the model. Only the `entities` array is model output — see the
per-schema modules in this package.
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class RejectedItem(BaseModel):
    entity_name: str
    field: str
    reason: str
    value: dict[str, Any]


class Stats(BaseModel):
    entity_count: int
    quote_checks: int
    quote_matches: int
    quote_match_rate: float
    retries: int
    duration_ms: int


class ExtractionEnvelope(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    note_path: str
    note_sha256: str
    layer: Literal["canon", "account"]
    frontmatter: dict[str, Any]
    schema_name: str = Field(alias="schema")  # "schema" shadows BaseModel internals
    prompt_version: str
    model: str
    extracted_at: str
    chunk_index: int
    chunk_total: int
    # The budget this chunk was cut at. Part of the cache key: change the
    # budget and every boundary moves, so a stored chunk_index means
    # something different and must not be reused. Older output has no such
    # field and is treated as a miss.
    chunk_budget_chars: int | None = None
    entities: list[dict[str, Any]]
    rejected: list[RejectedItem]
    flags: list[str]
    stats: Stats
