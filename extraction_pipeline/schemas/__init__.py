"""Registry mapping schema name -> the Pydantic model the model must fill in."""
from .characters import CharacterEntity, CharacterExtractionResult
from .events import EventEntity, EventExtractionResult
from .factions import FactionEntity, FactionExtractionResult
from .items import ItemEntity, ItemExtractionResult
from .locations import LocationEntity, LocationExtractionResult
from .relationships import RelationshipEntity, RelationshipExtractionResult
from .threads import ThreadEntity, ThreadExtractionResult

# Order matters: "relationships" depends on "characters" having already
# run for the same note (see runner.py), and dict order here is the
# fallback processing order when the config/CLI doesn't specify one.
# runner.py also defensively re-sorts "relationships" to last regardless
# of the order it's requested in.
SCHEMA_REGISTRY = {
    "characters": CharacterExtractionResult,
    "locations": LocationExtractionResult,
    "items": ItemExtractionResult,
    "factions": FactionExtractionResult,
    "events": EventExtractionResult,
    "threads": ThreadExtractionResult,
    "relationships": RelationshipExtractionResult,
}

ALL_SCHEMAS = list(SCHEMA_REGISTRY.keys())

__all__ = [
    "SCHEMA_REGISTRY",
    "ALL_SCHEMAS",
    "CharacterEntity",
    "CharacterExtractionResult",
    "LocationEntity",
    "LocationExtractionResult",
    "EventEntity",
    "EventExtractionResult",
    "ItemEntity",
    "ItemExtractionResult",
    "FactionEntity",
    "FactionExtractionResult",
    "ThreadEntity",
    "ThreadExtractionResult",
    "RelationshipEntity",
    "RelationshipExtractionResult",
]
