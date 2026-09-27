"""
Pydantic schema for the `relationships` extraction — pass 2.

Split out from `characters` because a 32B model asked to fill two
structured arrays (facts + relationships) in one response reliably does
the first well and phones in the second. This pass runs after
`characters` for the same note/chunk and gets that pass's character list
injected into its prompt (see runner.py's _build_prompt).
"""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class RelationshipEntity(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    from_: str = Field(alias="from")  # "from" is a Python keyword
    to: str
    nature: str
    quote: str  # what we ask the model for; persisted output turns this into
    # {"quote": ..., "verified": bool} — see validation.py's
    # verify_quotes(keep_unverified=True)


class RelationshipExtractionResult(BaseModel):
    """What we ask the model for: only the entities array (R9)."""
    model_config = ConfigDict(extra="forbid")
    entities: list[RelationshipEntity] = []
