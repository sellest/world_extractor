"""
Item 2 of assignments/note-context-requirements.md — `note_context`: from fact
ids to the regions of their source notes, in one round trip.

Entry is by fact id, not by note path, because the caller is already holding
the fact when the question arises; making it reconstruct a path is an extra
step and an extra chance to get it wrong. Ids reach the caller as the `#fN`
that `render._fact_ref` prints after every quote.

Batched because several quotes usually need checking together — one round trip
instead of four — and because the notes behind a batch repeat, so the parse
cache in `source_extraction` does most of the work once.

What this must NOT do (R2.5): attach context to `facts` output by default, and
apply any relevance heuristic to pick "the important part" of a section.
Section boundaries are mechanical and debuggable by eye; they cannot lie about
what the author grouped together, and a model-chosen excerpt can.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from . import source_extraction as se

MAX_FACT_IDS = 20
MAX_RESPONSE_CHARS = 24000
MAX_ENTRY_CHARS = 6000

FACT_NOT_FOUND = "FACT_NOT_FOUND"


def _cut(text: str, limit: int) -> tuple[str, bool]:
    """`text` trimmed to `limit`, at a paragraph boundary where there is one."""
    if len(text) <= limit:
        return text, False
    breaks = [m.start() for m in se._PARAGRAPH_BREAK_RE.finditer(text[:limit])]
    return (text[:breaks[-1]] if breaks else text[:limit]), True


def _entry_from_region(region: se.Region, max_entry_chars: int) -> dict:
    text, truncated = _cut(region.text, max_entry_chars)
    span = region.quote_span
    # A span past the cut would point into text the caller no longer has.
    if span and span[1] > len(text):
        span = None
    return {"heading_path": region.heading_path, "text": text, "quote_span": span,
            "mode": region.mode, "truncated": truncated}


def gather(
    conn: sqlite3.Connection,
    vault: Path,
    fact_ids: list[int],
    *,
    scope: str = "section",
    window_chars: int = se.WINDOW_CHARS,
    max_section_chars: int = se.MAX_SECTION_CHARS,
    max_response_chars: int = MAX_RESPONSE_CHARS,
    max_entry_chars: int = MAX_ENTRY_CHARS,
) -> dict:
    """One entry per requested fact id, in the order they were passed.

    A failure on one id never fails the call: that entry carries its error
    code and the rest come back normally. A batch of twenty is routinely a
    batch of twenty guesses, and one stale id must not cost the other
    nineteen answers.
    """
    if not fact_ids:
        raise ValueError("note_context needs at least one fact id")
    if len(fact_ids) > MAX_FACT_IDS:
        raise ValueError(f"at most {MAX_FACT_IDS} fact ids per call, got {len(fact_ids)}")

    ordered = list(dict.fromkeys(fact_ids))
    duplicates_removed = len(fact_ids) - len(ordered)

    placeholders = ",".join("?" * len(ordered))
    # `verified` tells two different failures apart further down: a quote that
    # was verbatim at build time and no longer matches means the note was
    # edited, while one that never matched was the extractor's own wording all
    # along. Reporting both as "not found" would invite the wrong conclusion.
    verified = "verified" if _has_verified(conn) else "1 AS verified"
    rows = {
        r["id"]: r for r in conn.execute(
            f"SELECT id, quote, note_path, layer, {verified} FROM facts WHERE id IN ({placeholders})",
            ordered,
        )
    }

    entries: list[dict] = []
    spent = 0
    dropped = 0
    for fact_id in ordered:
        row = rows.get(fact_id)
        if row is None:
            entries.append({"fact_id": fact_id, "error": FACT_NOT_FOUND, "path": None,
                            "text": "", "truncated": False})
            continue

        base = {"fact_id": fact_id, "path": row["note_path"], "quote": row["quote"],
                "layer": row["layer"], "was_verified": bool(row["verified"]), "error": None}
        try:
            source = se.load_note(vault, row["note_path"])
        except se.SourceError as e:
            # The attempted absolute path travels with the error: a note that
            # moved in Obsidian since the build is the commonest cause, and
            # the path is what makes that diagnosable instead of mysterious.
            entries.append({**base, "error": e.code, "attempted_path": e.detail,
                            "text": "", "truncated": False})
            continue

        context = se.context_for(source, row["quote"], scope=scope, window_chars=window_chars,
                                 max_section_chars=max_section_chars)
        regions = [_entry_from_region(r, max_entry_chars) for r in context["regions"]]
        entry = {
            **base,
            "frontmatter": context["frontmatter"],
            "quote_found": context["quote_found"],
            "match_count": context["match_count"],
            "anchor": context["anchor"],
            "mode": context["mode"],
        }
        if "frontmatter_error" in context:
            entry["frontmatter_error"] = context["frontmatter_error"]

        cost = sum(len(r["text"]) for r in regions)
        if spent and spent + cost > max_response_chars:
            # Past the budget: the entry still comes back, saying what it is
            # and that its text was withheld, so the caller can ask for this
            # id on its own rather than wondering whether it failed.
            dropped += 1
            entries.append({**entry, "text": "", "truncated": True, "heading_path": []})
            continue
        spent += cost

        if len(regions) > 1:
            # R2.3: several occurrences are several regions, each with its own
            # heading path — not one of them picked as the real one.
            entry["regions"] = regions
            entry["truncated"] = any(r["truncated"] for r in regions)
            entry["heading_path"] = regions[0]["heading_path"]
            entry["text"] = ""
        else:
            entry.update(regions[0])
        entries.append(entry)

    return {"entries": entries, "duplicates_removed": duplicates_removed, "dropped": dropped}


def _has_verified(conn: sqlite3.Connection) -> bool:
    """Databases built before quote verification existed don't have the
    column and must still answer — the same allowance query.py makes."""
    return "verified" in {row[1] for row in conn.execute("PRAGMA table_info(facts)")}
