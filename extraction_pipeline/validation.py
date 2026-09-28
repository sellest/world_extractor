"""
R6 — three validation gates applied in order: structure, quote
verification, sanity bounds.
"""
from __future__ import annotations

import json
import re

from pydantic import BaseModel, ValidationError

SMART_QUOTES = str.maketrans({
    "‘": "'", "’": "'", "“": '"', "”": '"',
    "–": "-", "—": "-", " ": " ",
})


MARKDOWN_ESCAPE_RE = re.compile(r"\\([-.!?()\[\]*_~\"',:;])")


def normalize_whitespace(text: str) -> str:
    """Undo the typographic/whitespace variance that quietly breaks
    verbatim quote matching: smart quotes, em/en dashes, non-breaking
    spaces, line breaks inside a quoted span, and Markdown's backslash
    escaping of punctuation (source notes contain literal `\\-` etc.,
    which a model naturally reproduces as a clean `-`)."""
    text = text.translate(SMART_QUOTES)
    text = MARKDOWN_ESCAPE_RE.sub(r"\1", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def _strip_trailing_punctuation(text: str) -> str:
    """Models tend to tidy up a mid-sentence quote by swapping whatever
    comes next for a period, or appending "..." — e.g. quoting a clause
    that actually continues with ", using..." as if it ended in ".".
    That's a real character-level difference (comma vs. period), not
    whitespace, so it wouldn't survive normalize_whitespace alone.
    Stripping trailing punctuation from the quote before searching for it
    neutralises exactly that pattern without loosening anything else: a
    substring match doesn't care what actually follows in the source."""
    return text.rstrip(".,;:!?…")


# A quote that is nothing but a heading, or nothing but a link/path, is
# the note's scaffolding rather than something written about the world.
# Deliberately narrow: "[[X]] убедила близнецов помочь культу" is a real
# sentence that happens to contain a link, and stays.
_HEADING_QUOTE_RE = re.compile(r"^#{1,6}\s")
_LINK_RE = re.compile(r"\[\[[^\]]*\]\]|\[[^\]]*\]\([^)]*\)")
_PATH_RE = re.compile(r"[\w\-. ]+(?:/[\w\-. ]+)+(?:\.md)?")


def is_metadata_quote(quote: str | None) -> bool:
    """Whether this quote is note scaffolding rather than content.

    Metadata reaches the model on purpose — chunk_note prefixes every
    chunk with the title and frontmatter so it knows what it is reading —
    so some of it comes back as "facts". Deciding this in code rather than
    in the prompt keeps it exact, costs no tokens, and applies whichever
    model answered."""
    if not quote:
        return False
    text = normalize_whitespace(quote)
    if _HEADING_QUOTE_RE.match(text):
        return True
    stripped = _PATH_RE.sub("", _LINK_RE.sub("", text))
    return not re.search(r"\w", stripped)


class StructureError(Exception):
    pass


def validate_structure(raw_response: str, result_model: type[BaseModel]) -> BaseModel:
    try:
        data = json.loads(raw_response)
    except json.JSONDecodeError as e:
        raise StructureError(f"invalid JSON: {e}") from e
    try:
        return result_model.model_validate(data)
    except ValidationError as e:
        raise StructureError(f"schema validation failed: {e}") from e


def find_quote(quote: str | None, normalized_source_lower: str) -> int | None:
    """Offset of `quote` in an already-normalized, lowercased chunk, or
    None if it isn't there.

    The offset is into the NORMALIZED chunk (whitespace collapsed, smart
    quotes folded), not into the file. Normalization rewrites characters
    in place or shortens runs, never reorders, so offsets still sort
    correctly — but they must not be used to seek into the original note.
    """
    if quote is None:
        return None
    normalized_quote = _strip_trailing_punctuation(normalize_whitespace(quote))
    if not normalized_quote:
        return None
    found = normalized_source_lower.find(normalized_quote.lower())
    return None if found == -1 else found


# How much of a published sourcebook one fact may quote. Reference-layer
# notes are a licensed book converted for private use, and a fact should be a
# fact rather than a passage — without a cap, dense sourcebook prose comes
# back as whole paragraphs and the database drifts towards being a copy of
# the book rather than an index of it. The vault's own notes are uncapped.
REFERENCE_MAX_QUOTE_CHARS = 300


def _trim_quote(quote: str | None, limit: int | None) -> str | None:
    """A long quote cut back to a sentence boundary inside `limit`.

    Trimming rather than rejecting: the fact is usually true and worth having,
    and a prefix of a verbatim span is still verbatim, so the shortened quote
    still verifies against the source and a reader can still find it.
    """
    if quote is None or limit is None or len(quote) <= limit:
        return quote
    head = quote[:limit]
    for boundary in (". ", "! ", "? ", "; "):
        cut = head.rfind(boundary)
        if cut > limit // 2:
            return head[:cut + 1]
    cut = head.rfind(" ")
    return head[:cut] if cut > limit // 2 else head


def _verified_record(quote: str, position: int | None) -> dict:
    """The stored shape of a quote-bearing fact. `position` is only
    meaningful for a quote that was actually found, so an unverified one
    carries no position at all rather than a misleading zero."""
    record = {"quote": quote, "verified": position is not None}
    if position is not None:
        record["position"] = position
    return record


def _entity_name(entity: dict) -> str:
    if "from" in entity and "to" in entity:
        return f"{entity['from']} -> {entity['to']}"
    return entity.get("name") or entity.get("summary") or entity.get("description") or "<unnamed>"


def verify_quotes(
    entities: list[dict], source_text: str, keep_unverified: bool = False, preamble_chars: int = 0,
    max_quote_chars: int | None = None,
) -> tuple[list[dict], list[dict], int, int]:
    """Returns (kept_entities, rejected_items, quote_checks, quote_matches).

    Every entity is kept, but individual facts (and a top-level `quote`,
    for schemas that have one — including the standalone `relationships`
    schema, whose entities are flat {from, to, nature, quote} records)
    failing verification are stripped and recorded in `rejected` instead
    (R6.2) — never silently dropped, never trusted as valid.

    `facts` is a list of plain quote strings (no separate paraphrase
    field — the quote IS the fact).

    `preamble_chars`: how many characters of `source_text` are the
    chunk's own preamble (title + frontmatter, added by chunk_note so the
    model knows what it is reading). A quote found inside it is quoting
    the note's metadata, not its content: it is dropped and recorded in
    `rejected`, never kept, since no amount of `keep_unverified` makes
    `parent: [[chapters/...]]` a fact about the world.

    `keep_unverified`: on narrative-prose
    notes the model often states a true fact in its own reworded phrase
    rather than copying the source span, so strict rejection was
    discarding a lot of accurate information into `rejected`, where nobody
    reads it as data. When set:
    - failing `facts` entries are kept as `{"quote": ..., "verified":
      false}` objects instead of being stripped out — passing ones become
      `{"quote": ..., "verified": true}` for a consistent shape.
    - a failing top-level `quote` is likewise turned into `{"quote": ...,
      "verified": false}` in place (it was never actually strippable
      before, since it's a required scalar field — this just makes the
      same signal visible inline instead of only in `rejected`).
    Nothing is added to `rejected` for either field in this mode; the
    `verified` flag carries that information inline instead.
    """
    normalized_source = normalize_whitespace(source_text)
    # The boundary has to be measured in normalized characters, because
    # that is what a position is an offset into.
    preamble_end = len(normalize_whitespace(source_text[:preamble_chars])) if preamble_chars else 0
    # Case-insensitive: a quote that starts mid-sentence commonly gets its
    # first letter re-capitalized by the model (or, less often, the
    # reverse) to look like a complete sentence on its own — a cosmetic
    # difference, not a fabrication. Only the comparison is case-folded;
    # everything stored on disk keeps the model's original casing.
    normalized_source_lower = normalized_source.lower()
    rejected: list[dict] = []
    checks = 0
    matches = 0

    def locate(quote: str | None) -> int | None:
        """Where this quote sits in the chunk, or None if it isn't there.

        The search happens anyway to verify the quote — keeping the index
        instead of discarding it is what lets facts from one document be
        ordered by where they were written. That order is otherwise lost:
        every fact from a note carries the same episode_order.

        The position is an offset into the NORMALIZED chunk (whitespace
        collapsed, smart quotes folded), not into the file. Normalization
        rewrites characters in place or shortens runs, never reorders, so
        offsets still sort correctly — but they must not be used to seek
        into the original note.
        """
        nonlocal checks, matches
        if quote is None:
            return None
        checks += 1
        found = find_quote(quote, normalized_source_lower)
        if found is not None:
            matches += 1
        return found

    def reject(entity_name: str, field_path: str, value: dict, reason: str = "quote_not_found") -> None:
        rejected.append({
            "entity_name": entity_name,
            "field": field_path,
            "reason": reason,
            "value": value,
        })

    def metadata_reason(quote: str | None, position: int | None) -> str | None:
        """Why this quote is the note's scaffolding, or None if it isn't."""
        if is_metadata_quote(quote):
            return "metadata_quote"
        if position is not None and position < preamble_end:
            return "quote_from_note_metadata"
        return None

    kept: list[dict] = []
    for entity in entities:
        name = _entity_name(entity)
        entity = dict(entity)

        if "quote" in entity:
            entity["quote"] = _trim_quote(entity["quote"], max_quote_chars)
            position = locate(entity["quote"])
            reason = metadata_reason(entity["quote"], position)
            if reason:
                # The quote IS the evidence for an event/thread/relation,
                # and it is a required field — an entity whose only
                # evidence is a heading or a frontmatter line has nothing
                # left to stand on, so it goes rather than entering the
                # database as a fact about the world.
                reject(name, "quote", entity, reason)
                continue
            if keep_unverified:
                entity["quote"] = _verified_record(entity["quote"], position)
            elif position is None:
                reject(name, "quote", entity)

        if isinstance(entity.get("facts"), list):
            keep_facts = []
            for i, quote in enumerate(entity["facts"]):
                quote = _trim_quote(quote, max_quote_chars)
                position = locate(quote)
                reason = metadata_reason(quote, position)
                if reason:
                    reject(name, f"facts[{i}]", {"quote": quote}, reason)
                elif keep_unverified:
                    keep_facts.append(_verified_record(quote, position))
                elif position is not None:
                    keep_facts.append(quote)
                else:
                    reject(name, f"facts[{i}]", {"quote": quote})
            entity["facts"] = keep_facts

        kept.append(entity)

    return kept, rejected, checks, matches


def sanity_flags(entities: list[dict], body_len: int, min_substantial_chars: int = 500, implausible_count: int = 50) -> list[str]:
    flags = []
    if len(entities) == 0 and body_len >= min_substantial_chars:
        flags.append("zero_entities")
    if len(entities) >= implausible_count:
        flags.append("implausible_count")
    return flags
