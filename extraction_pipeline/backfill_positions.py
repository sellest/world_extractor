"""
Adds `position` to facts extracted before positions existed.

The position of a quote is computed, never generated: validation.py finds
it by searching the chunk the model was given. So it can be recovered
exactly, with no model calls — re-extracting would spend hours
regenerating facts that are already on disk to arrive at the same answer.

Safety comes from the envelope itself: every chunk file records the
note's sha256 and how many chunks it was split into. A note edited since
extraction, or a chunk budget that no longer reproduces the same
boundaries, is skipped with a reason rather than filled in with offsets
that point at the wrong text.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

from .cache import atomic_write_json
from .chunking import chunk_note
from .discovery import _split_frontmatter
from .validation import find_quote, normalize_whitespace


@dataclass
class Report:
    facts_positioned: int = 0
    facts_already_positioned: int = 0
    facts_unlocatable: int = 0
    files_updated: int = 0
    files_skipped: list[tuple[str, str]] = field(default_factory=list)  # (file, reason)

    @property
    def coverage(self) -> float:
        located = self.facts_positioned + self.facts_already_positioned
        total = located + self.facts_unlocatable
        return located / total if total else 0.0


def _quote_records(entity: dict) -> list[dict]:
    """Every quote-bearing record on an entity: the `facts` list plus a
    top-level `quote` (threads and relationships carry one of those)."""
    records = [f for f in (entity.get("facts") or []) if isinstance(f, dict)]
    if isinstance(entity.get("quote"), dict):
        records.append(entity["quote"])
    return records


def backfill_envelope(envelope: dict, chunk_text: str, report: Report) -> bool:
    """Fills in positions on one chunk's entities, in place. Returns
    whether anything changed."""
    normalized = normalize_whitespace(chunk_text).lower()
    changed = False
    for entity in envelope.get("entities", []):
        for record in _quote_records(entity):
            if "position" in record:
                report.facts_already_positioned += 1
                continue
            found = find_quote(record.get("quote"), normalized)
            if found is None:
                # Same outcome a fresh extraction would reach: a quote the
                # model altered can't be placed, and is left unpositioned.
                report.facts_unlocatable += 1
                continue
            record["position"] = found
            report.facts_positioned += 1
            changed = True
    return changed


def _chunks_for(note_file: Path, note_path: str, envelope: dict, settings) -> list[str] | None:
    """The chunk texts the model was actually given, or None if they can't
    be reproduced. The envelope's note_sha256 is what makes that
    answerable: a note edited since extraction would still chunk cleanly
    and still contain most of the quotes, just at the wrong offsets."""
    if not note_file.is_file():
        return None
    raw = note_file.read_text(encoding="utf-8", errors="replace")
    if hashlib.sha256(raw.encode("utf-8")).hexdigest() != envelope.get("note_sha256"):
        return None
    frontmatter, body = _split_frontmatter(raw, note_path)
    chunks = chunk_note(Path(note_path).stem, frontmatter, body, settings.chunk_budget_chars)
    return [c.text for c in chunks]


def backfill(process_dir: Path, vault: Path, settings, report: Report | None = None) -> Report:
    """Walks a world's process/ folder, re-deriving each chunk's text
    from the note it came from and positioning every fact in it."""
    report = report or Report()
    chunks_by_note: dict[str, list[str] | None] = {}

    # rglob, not glob: a vault with folders keeps that structure under
    # each schema dir (characters/chapters/03. .../note.chunk-0.json), so
    # a one-level pattern silently finds nothing for most worlds.
    for path in sorted(process_dir.rglob("*.chunk-*.json")):
        envelope = json.loads(path.read_text(encoding="utf-8"))
        note_path = envelope["note_path"]
        note_file = vault / note_path

        if note_path not in chunks_by_note:
            chunks_by_note[note_path] = _chunks_for(note_file, note_path, envelope, settings)

        chunks = chunks_by_note[note_path]
        if chunks is None:
            report.files_skipped.append((path.name, f"note missing or edited since extraction: {note_path}"))
            continue
        if len(chunks) != envelope.get("chunk_total"):
            report.files_skipped.append((
                path.name,
                f"note now splits into {len(chunks)} chunk(s), extracted as {envelope.get('chunk_total')}"
                " — note edited, or the chunk budget changed",
            ))
            continue

        index = envelope["chunk_index"]
        if backfill_envelope(envelope, chunks[index], report):
            atomic_write_json(path, envelope)
            report.files_updated += 1

    return report
