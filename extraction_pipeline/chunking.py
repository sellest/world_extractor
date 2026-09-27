"""
R3 — chunking. Split a note into model-sized chunks only when it exceeds
the configured budget, always on heading boundaries, never mid-paragraph.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

HEADING_RE = re.compile(r"^(#{1,6})\s+.*$", re.MULTILINE)
TITLE_RE = re.compile(r"^#\s+(.*)$", re.MULTILINE)


@dataclass
class Chunk:
    text: str  # preamble (title + frontmatter) + section body
    chunk_index: int
    chunk_total: int
    # How much of `text` is that preamble. The model is shown the note's
    # metadata on purpose, so validation needs to know where it ends to
    # tell a fact about the world from a quoted frontmatter line.
    preamble_chars: int = 0


def _title_from_body(body: str, fallback: str) -> str:
    m = TITLE_RE.search(body)
    return m.group(1).strip() if m else fallback


def _build_preamble(title: str, frontmatter: dict) -> str:
    if not frontmatter:
        return f"# {title}\n\n---\n\n"
    fm_lines = "\n".join(f"{k}: {v}" for k, v in frontmatter.items())
    return f"# {title}\n\nFrontmatter:\n{fm_lines}\n\n---\n\n"


def _split_paragraphs(text: str, budget: int) -> list[str]:
    """Greedily pack paragraphs into chunks; a paragraph is never split apart."""
    paragraphs = re.split(r"\n\s*\n", text)
    chunks: list[str] = []
    current: list[str] = []
    current_len = 0
    for para in paragraphs:
        para_len = len(para) + 2
        if current and current_len + para_len > budget:
            chunks.append("\n\n".join(current))
            current, current_len = [], 0
        current.append(para)
        current_len += para_len
    if current:
        chunks.append("\n\n".join(current))
    return chunks or [text]


# A trailing chunk shorter than this fraction of the budget rides along with
# the chunk before it instead of becoming its own call. Two reasons: a
# fragment pays a full prompt's overhead (~1.2k tokens) for a few hundred
# characters, and a few hundred characters torn off the end of a note have
# no context left in them — the facts drawn from them are the worst in the
# run. At 0.4 a 2,700-char note stays whole, 3,500 splits into two, and
# 8,000 comes out 2,500 + 2,500 + 3,000 rather than 2,500 x3 + 500.
MIN_TAIL_FRACTION = 0.4


def _join(parts: list[str]) -> str:
    """Sections are contiguous slices of the body and already carry their own
    newlines; paragraph groups don't. Only insert a blank line where one
    isn't already there, so a rejoined section is byte-identical to the
    original (quote verification depends on that)."""
    out = ""
    for part in parts:
        if out and not out.endswith("\n"):
            out += "\n\n"
        out += part
    return out


def _pack(pieces: list[str], budget: int) -> list[str]:
    """Greedily fill chunks up to `budget`, then fold any undersized chunk
    into a neighbour.

    Packing is the point: without it every heading section becomes its own
    call regardless of length, so a note of twenty short sections costs
    twenty calls and yields twenty context-free fragments.

    Folding is not only about the tail. Greedy packing strands a short piece
    at the FRONT too — a two-line intro before the first heading, followed
    by a section that won't fit beside it — so any undersized chunk looks
    for a neighbour, not just the last one."""
    groups: list[list[str]] = []
    current: list[str] = []
    current_len = 0
    for piece in pieces:
        if current and current_len + len(piece) > budget:
            groups.append(current)
            current, current_len = [], 0
        current.append(piece)
        current_len += len(piece)
    if current:
        groups.append(current)

    size = lambda g: sum(len(p) for p in g)
    min_size = budget * MIN_TAIL_FRACTION
    # A fold may run past the budget, but only this far: past it the chunk is
    # long enough that the density loss costs more than the runt did.
    ceiling = budget * (1 + MIN_TAIL_FRACTION)

    i = 0
    while len(groups) > 1 and i < len(groups):
        if size(groups[i]) >= min_size:
            i += 1
            continue
        prev_fits = i > 0 and size(groups[i]) + size(groups[i - 1]) <= ceiling
        next_fits = i + 1 < len(groups) and size(groups[i]) + size(groups[i + 1]) <= ceiling
        # Prefer the smaller neighbour, so folding evens the chunks out
        # instead of growing one of them twice.
        if prev_fits and (not next_fits or size(groups[i - 1]) <= size(groups[i + 1])):
            groups[i - 1].extend(groups.pop(i))
        elif next_fits:
            groups[i] = groups[i] + groups.pop(i + 1)  # forward: keeps textual order
            i += 1
        else:
            i += 1  # nowhere to put it without overshooting; leave it alone
    return [_join(g) for g in groups]


def _split_by_headings(body: str) -> list[str]:
    matches = list(HEADING_RE.finditer(body))
    if not matches:
        return [body]
    min_level = min(len(m.group(1)) for m in matches)
    top_matches = [m for m in matches if len(m.group(1)) == min_level]

    sections: list[str] = []
    if top_matches[0].start() > 0:
        sections.append(body[: top_matches[0].start()])
    for i, m in enumerate(top_matches):
        end = top_matches[i + 1].start() if i + 1 < len(top_matches) else len(body)
        sections.append(body[m.start():end])
    return [s for s in sections if s.strip()]


def chunk_note(title_fallback: str, frontmatter: dict, body: str, budget_chars: int) -> list[Chunk]:
    """Split `body` into one or more Chunks, each prefixed with the note's
    title and frontmatter so the model always knows what it's reading."""
    title = _title_from_body(body, title_fallback)
    preamble = _build_preamble(title, frontmatter)

    if len(preamble) + len(body) <= budget_chars:
        return [Chunk(text=preamble + body, chunk_index=0, chunk_total=1, preamble_chars=len(preamble))]

    section_budget = max(budget_chars - len(preamble), 500)
    pieces: list[str] = []
    for section in _split_by_headings(body):
        if len(section) <= section_budget:
            pieces.append(section)
        else:
            pieces.extend(_split_paragraphs(section, section_budget))
    pieces = _pack(pieces, section_budget)

    total = len(pieces)
    return [
        Chunk(text=preamble + piece, chunk_index=i, chunk_total=total, preamble_chars=len(preamble))
        for i, piece in enumerate(pieces)
    ]
