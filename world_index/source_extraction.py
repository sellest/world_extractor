"""
Item 1 of assignments/note-context-requirements.md — given a fact's quote and
the note it cites, return the region of that note the quote was extracted
from, plus the structural metadata that says what kind of text that region is.

The problem this exists for: a fact is stored as a verbatim quote with a
`[[note]]` citation, and a quote can be accurate as text while being wrong as
meaning. "Каладвен сражается с Шаррутом и побеждает его" is really in the
note; the note's own heading says "Потенциальные сценарии", and the session
was never played. The heading is the whole answer, and it costs an array of
short strings.

Read-only by construction (R1.7): nothing here opens a file for writing.
Notes are edited in Obsidian; a second write path into the vault would create
a second source of truth.

Two deliberate differences from the extraction pipeline, both load-bearing:

* `_split_frontmatter` here EXCLUDES the frontmatter from the body even when
  its YAML is malformed, and reports the parser message instead (R1.2).
  `extraction_pipeline.discovery` does the opposite — on bad YAML it treats
  the whole file as body — which is right for extraction (better to read the
  metadata as prose than to lose it) and wrong here, where returning a
  metadata line as note content is exactly the confusion being fixed.

* Offsets are computed against the raw body and never taken from the
  database. `facts.position` is an offset into the NORMALIZED CHUNK — not the
  file — and `extraction_pipeline.validation` says outright that it must not
  be used to seek into a note. Chunk boundaries also moved when the chunk
  budget went 83k -> 2,500, and the database never recorded which budget a
  fact came from. The quote is the anchor; `position` stays an ordering key.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

# Imported, not reimplemented — including the private helper. Anchoring has
# to normalize a quote exactly the way verification did, or it will report
# "not found" for facts the index marked verified. A copy here would drift.
from extraction_pipeline.validation import (
    MARKDOWN_ESCAPE_RE,
    SMART_QUOTES,
    _strip_trailing_punctuation,
    normalize_whitespace,
)

MAX_SECTION_CHARS = 4000
WINDOW_CHARS = 1200

NOTE_NOT_FOUND = "NOTE_NOT_FOUND"
NOTE_UNREADABLE = "NOTE_UNREADABLE"
NOTE_OUTSIDE_VAULT = "NOTE_OUTSIDE_VAULT"

# What anchored the returned region. "quote" means the quote was found
# verbatim and the region is centred on it. "none" means it wasn't, so there
# is nothing in the note to centre on: `facts.position` cannot be turned into
# a file offset (see the module docstring), so the alternative to saying so is
# pointing confidently at the wrong paragraph.
ANCHOR_QUOTE = "quote"
ANCHOR_NONE = "none"

_HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(.*)$", re.MULTILINE)
_PARAGRAPH_BREAK_RE = re.compile(r"\n\s*\n")

# A line that is ENTIRELY bold and nothing else. In this vault such a line is
# always a separator of some sort and usually a heading outright — 1,264 of
# them across 224 of 509 notes, reading `**Наемник №1: Рорик Айронфист**`.
# They matter because 276 notes carry only the two headings the Obsidian
# template gives them (`# Title`, `## Chapter content`), and 141 notes have no
# more than those two yet do have bold lines: for those, this is the only
# structure below the note itself.
#
# The shape is deliberately narrow, because two nearby shapes are NOT
# separators and a looser rule would swallow both:
#   `**Личность:** Рорик - опытный наемник…`  597 lines — an inline labelled
#       field, mid-paragraph; excluded by requiring the line to END with `**`.
#   `*Только что она стояла с ним лицом к лицу…*`  549 lines — a whole
#       narrative paragraph in italics; excluded by requiring two asterisks.
# `[^*]+` rather than `.+?` so a line holding two bold spans (`**A** и **B**`)
# is not read as one separator whose label is `A** и **B`.
_BOLD_SEPARATOR_RE = re.compile(r"^\*\*(?!\s)([^*]+)\*\*[ \t]*$", re.MULTILINE)

# Bold separators sit below every Markdown heading, so a `#` heading of any
# level closes them and the next bold line replaces the previous one. Level 7
# expresses exactly that in the same nesting rule headings already use.
BOLD_LEVEL = 7

# One pass over the text, in the same three rewrites normalize_whitespace
# applies, so an offset in the normalized string can be mapped back to the
# raw one. Alternatives in priority order: a Markdown-escaped punctuation
# character (two chars in, one out), a run of whitespace (many in, one out),
# a run of ordinary characters (unchanged), or a lone backslash. The escape
# class is spliced in from validation rather than retyped, so the two cannot
# disagree about what counts as an escape.
_SCAN_RE = re.compile(MARKDOWN_ESCAPE_RE.pattern + r"|\s+|[^\s\\]+|\\")


class SourceError(Exception):
    """A typed failure with the path that was tried.

    Typed because the caller has to tell "the note says nothing" from "the
    note is gone" (R1.1): an empty string would be indistinguishable between
    the two, and the second one means the database is stale.
    """

    def __init__(self, code: str, path: str, detail: str = "") -> None:
        super().__init__(f"{code}: {path}{f' ({detail})' if detail else ''}")
        self.code = code
        self.path = path
        self.detail = detail


@dataclass(frozen=True)
class Heading:
    start: int  # offset of the '#', or of the first '*' of a bold separator
    body_start: int  # offset of the first character after the heading's line
    level: int
    text: str
    bold: bool = False  # an all-bold line used as a separator, not a '#' heading


@dataclass(frozen=True)
class Region:
    """One place in a note where the quote occurs, and the text around it.

    `mode` is per-region, not per-note: one occurrence of a quote can sit in a
    short section and another in a section too long to return, and a single
    note-level mode would misreport one of them.
    """

    heading_path: list[str]
    text: str
    quote_span: tuple[int, int] | None  # within `text`, not within the note
    mode: str  # "section" | "window"


@dataclass(frozen=True)
class NoteSource:
    """A parsed note, ready to be searched. Everything derived from the file
    is computed once here because a batch of twenty facts routinely cites the
    same note twenty times."""

    path: str  # as stored in the database
    abs_path: Path
    frontmatter: dict
    frontmatter_error: str | None
    body: str  # frontmatter excluded, so metadata can never be returned as content
    headings: list[Heading] = field(default_factory=list)
    paragraph_breaks: list[tuple[int, int]] = field(default_factory=list)
    # The body normalized the way quote verification normalized it — and
    # lowercased, since the comparison is case-insensitive — plus the map from
    # each normalized character back to its offset in `body`.
    normalized: str = ""
    index_map: list[int] = field(default_factory=list)
    # Set when .lower() changed the string's length, which would invalidate
    # index_map. Vanishingly rare (it takes a character like 'İ'), but the
    # failure mode is silently returning the wrong paragraph, so the flag
    # costs less than the bug.
    case_insensitive: bool = True


def normalize_with_map(text: str) -> tuple[str, list[int]]:
    """`normalize_whitespace`, plus the offset of every output character in
    the input.

    Matching has to happen in normalized space — a quote copied out of a note
    loses its line breaks — but the region to return is in raw space, so the
    match offset has to survive the round trip. `test_source_extraction`
    asserts this agrees with `normalize_whitespace` character for character;
    if that test fails, this function drifted and must be re-synced rather
    than the test relaxed.
    """
    translated = text.translate(SMART_QUOTES)  # 1:1, length-preserving
    chars: list[str] = []
    offsets: list[int] = []
    for match in _SCAN_RE.finditer(translated):
        token = match.group()
        if token[0] == "\\" and len(token) == 2:
            chars.append(token[1])
            offsets.append(match.start() + 1)
        elif token[0].isspace():
            chars.append(" ")
            offsets.append(match.start())
        else:
            chars.extend(token)
            offsets.extend(range(match.start(), match.end()))
    # normalize_whitespace ends with .strip(); a leading or trailing
    # whitespace run has already collapsed to a single space by now.
    start, end = 0, len(chars)
    while start < end and chars[start] == " ":
        start += 1
    while end > start and chars[end - 1] == " ":
        end -= 1
    return "".join(chars[start:end]), offsets[start:end]


def _split_frontmatter(raw: str) -> tuple[dict, str | None, str]:
    """(frontmatter, parser error or None, body with the frontmatter removed).

    Unknown keys pass straight through — the consumer needs keys that don't
    exist yet (a future `status: plan`) to work without a server change, so
    nothing here interprets or filters what it found.
    """
    if not raw.startswith("---"):
        return {}, None, raw
    lines = raw.splitlines(keepends=True)
    if lines[0].strip() != "---":
        return {}, None, raw
    end_idx = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    if end_idx is None:
        # No closing fence: this isn't frontmatter at all, it's a note that
        # opens with a horizontal rule. Treating the rest of the file as
        # metadata would hide the whole note.
        return {}, "no closing '---'", raw
    body = "".join(lines[end_idx + 1:])
    try:
        parsed = yaml.safe_load("".join(lines[1:end_idx])) or {}
    except yaml.YAMLError as e:
        return {}, str(e).replace("\n", " "), body
    if not isinstance(parsed, dict):
        return {}, "frontmatter is not a mapping", body
    return parsed, None, body


def _headings(body: str) -> list[Heading]:
    """Every Markdown heading, plus every all-bold line, in document order.

    A bold separator keeps its asterisks in `text` — `**Событие 3: …**` rather
    than `Событие 3: …` — so a consumer reading a heading path can tell which
    entries are real headings and which are the author's bold convention. They
    are usually headings but not always, and the difference is worth seeing
    rather than flattening away.
    """
    out: list[Heading] = []
    for match in _HEADING_RE.finditer(body):
        line_end = body.find("\n", match.end())
        out.append(Heading(
            start=match.start(),
            body_start=len(body) if line_end == -1 else line_end + 1,
            level=len(match.group(1)),
            text=match.group(2).strip(),
        ))
    for match in _BOLD_SEPARATOR_RE.finditer(body):
        line_end = body.find("\n", match.end())
        out.append(Heading(
            start=match.start(),
            body_start=len(body) if line_end == -1 else line_end + 1,
            level=BOLD_LEVEL,
            text=match.group().strip(),
            bold=True,
        ))
    out.sort(key=lambda h: h.start)
    return out


def parse_note(path: str, abs_path: Path, raw: str) -> NoteSource:
    frontmatter, frontmatter_error, body = _split_frontmatter(raw)
    normalized, index_map = normalize_with_map(body)
    lowered = normalized.lower()
    return NoteSource(
        path=path,
        abs_path=abs_path,
        frontmatter=frontmatter,
        frontmatter_error=frontmatter_error,
        body=body,
        headings=_headings(body),
        paragraph_breaks=[(m.start(), m.end()) for m in _PARAGRAPH_BREAK_RE.finditer(body)],
        normalized=lowered if len(lowered) == len(normalized) else normalized,
        index_map=index_map,
        case_insensitive=len(lowered) == len(normalized),
    )


_cache: dict[tuple[Path, int, int], NoteSource] = {}
_CACHE_LIMIT = 32


def load_note(vault: Path, note_path: str) -> NoteSource:
    """Parse the note at `note_path` under `vault`, or raise SourceError.

    Cached on (path, mtime, size): a batch of twenty fact ids very often
    cites one or two notes, and the player journal is 60k characters to
    normalize. An edit in Obsidian changes mtime, so a stale entry cannot
    outlive the file it came from.
    """
    vault = vault.resolve()
    abs_path = (vault / note_path.replace("\\", "/")).resolve()
    if not abs_path.is_relative_to(vault):
        raise SourceError(NOTE_OUTSIDE_VAULT, note_path)
    try:
        stat = abs_path.stat()
    except OSError:
        raise SourceError(NOTE_NOT_FOUND, note_path, str(abs_path)) from None
    if not abs_path.is_file():
        raise SourceError(NOTE_NOT_FOUND, note_path, str(abs_path))

    key = (abs_path, stat.st_mtime_ns, stat.st_size)
    cached = _cache.get(key)
    if cached is not None:
        return cached
    try:
        raw = abs_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise SourceError(NOTE_UNREADABLE, note_path, str(e)) from e

    source = parse_note(note_path, abs_path, raw)
    if len(_cache) >= _CACHE_LIMIT:
        _cache.pop(next(iter(_cache)))
    _cache[key] = source
    return source


def heading_path_at(source: NoteSource, offset: int) -> list[str]:
    """The chain of headings enclosing `offset`, outermost first.

    A deeper heading appends to the chain; a same-or-shallower one replaces
    the tail. Text before the first heading has an empty path.
    """
    stack: list[Heading] = []
    for heading in source.headings:
        if heading.start >= offset:
            break
        while stack and stack[-1].level >= heading.level:
            stack.pop()
        stack.append(heading)
    return [h.text for h in stack]


def find_quote(source: NoteSource, quote: str) -> list[tuple[int, int]]:
    """Every place `quote` occurs in the body, as (start, end) raw offsets.

    Normalization matches what verified the quote at index time — whitespace
    collapsed, smart quotes and dashes folded, trailing punctuation dropped,
    compared case-insensitively. Anything stricter would report "not found"
    for facts the index itself marked verified, purely because the model
    re-capitalised a mid-sentence opening, and that false signal is exactly
    what `quote_found` exists to be trusted about.

    Matching is verbatim in that space and nothing more. No fuzzy match: the
    quote is the only evidence the fact has, and a near-match would silently
    relocate it.
    """
    needle = _strip_trailing_punctuation(normalize_whitespace(quote))
    if not needle:
        return []
    if source.case_insensitive:
        needle = needle.lower()
    spans: list[tuple[int, int]] = []
    at = source.normalized.find(needle)
    while at != -1:
        raw_start = source.index_map[at]
        raw_end = source.index_map[at + len(needle) - 1] + 1
        spans.append((raw_start, raw_end))
        at = source.normalized.find(needle, at + 1)
    return spans


def enclosing_heading(source: NoteSource, offset: int) -> Heading | None:
    """The nearest heading or bold separator at or above `offset`."""
    preceding = [h for h in source.headings if h.start <= offset]
    return preceding[-1] if preceding else None


def section_bounds(source: NoteSource, offset: int) -> tuple[int, int]:
    """The enclosing section: the line after the nearest heading at or above
    `offset`, to the character before the next heading of the same or
    shallower level.

    A section is a unit the author created deliberately. A fixed character
    window cuts sentences in half and can stop short of the heading that
    gives the region its meaning.

    A bold separator counts as a boundary here even where it is not really a
    heading: whatever else it is, it marks a break the author put in, and
    cutting on it can only align the region with the text's own structure.
    """
    current = enclosing_heading(source, offset)
    if current is None:
        first = source.headings[0].start if source.headings else len(source.body)
        return 0, first
    end = len(source.body)
    for heading in source.headings:
        if heading.start > current.start and heading.level <= current.level:
            end = heading.start
            break
    return current.body_start, end


def window_bounds(source: NoteSource, start: int, end: int, window_chars: int) -> tuple[int, int]:
    """`window_chars` centred on (start, end), grown outward to paragraph
    breaks.

    The snap reaches at most one window per side, so a region is never more
    than three windows wide. Without a cap a note written as one unbroken
    block — which is what the player journal is — would drag its whole
    paragraph in and defeat the point of windowing; with a tighter cap a
    paragraph merely longer than the window becomes unreachable and the text
    starts mid-word, which is the thing being avoided.
    """
    centre = (start + end) // 2
    half = max(window_chars // 2, (end - start) // 2)
    lo, hi = max(0, centre - half), min(len(source.body), centre + half)
    reach = max(window_chars, 1)

    before = [b for b in source.paragraph_breaks if b[1] <= lo]
    if before and lo - before[-1][1] <= reach:
        lo = before[-1][1]
    after = [b for b in source.paragraph_breaks if b[0] >= hi]
    if after and after[0][0] - hi <= reach:
        hi = after[0][0]
    return min(lo, start), max(hi, end)


def _tighten(source: NoteSource, lo: int, hi: int, keep: tuple[int, int] | None) -> tuple[int, int]:
    """Trim whitespace off both edges of a region without ever trimming into
    the quote — a section starts on the blank line after its heading, and
    that blank line would otherwise shift every quote_span by one."""
    body = source.body
    limit_lo = keep[0] if keep else hi
    limit_hi = keep[1] if keep else lo
    while lo < limit_lo and body[lo].isspace():
        lo += 1
    while hi > limit_hi and body[hi - 1].isspace():
        hi -= 1
    return lo, hi


def _region(source: NoteSource, lo: int, hi: int, quote: tuple[int, int] | None, mode: str) -> Region:
    lo, hi = _tighten(source, lo, hi, quote)
    span = (quote[0] - lo, quote[1] - lo) if quote else None
    return Region(heading_path=heading_path_at(source, quote[0] if quote else lo),
                  text=source.body[lo:hi], quote_span=span, mode=mode)


def context_for(
    source: NoteSource,
    quote: str | None,
    *,
    scope: str = "section",
    window_chars: int = WINDOW_CHARS,
    max_section_chars: int = MAX_SECTION_CHARS,
) -> dict:
    """Everything this layer knows about where `quote` sits in `source`.

    `mode` says which shape came back, because the consumer cannot tell a
    section from a window by looking: "section" is the author's own unit,
    "window" is a bounded excerpt used when the section is too big to return
    or the note has no headings to cut on at all.
    """
    spans = find_quote(source, quote) if quote else []
    base = {
        "path": source.path,
        "frontmatter": source.frontmatter,
        "heading_path": [],
        "quote_found": bool(spans),
        "match_count": len(spans),
        "anchor": ANCHOR_QUOTE if spans else ANCHOR_NONE,
    }
    if source.frontmatter_error:
        base["frontmatter_error"] = source.frontmatter_error

    if not spans:
        # Nothing in the note to centre on. The window is the head of the
        # body and `anchor` says the position is unknown, rather than
        # implying a location the stored offset cannot actually support.
        lo, hi = 0, min(len(source.body), window_chars)
        return {**base, "mode": "window", "regions": [_region(source, lo, hi, None, "window")]}

    regions: list[Region] = []
    for span in spans:
        lo, hi = section_bounds(source, span[0])
        enclosing = enclosing_heading(source, span[0])
        # A bold separator often delimits only two or three lines. Its label
        # still answers "what kind of text is this" and stays in heading_path
        # either way — but that little text on its own answers nothing, so the
        # text widens to a window while the label survives. A `#` section is
        # returned however short: that one is the author's top-level unit.
        thin = (enclosing is not None and enclosing.bold
                and hi - lo < window_chars // 2)
        if scope == "window" or not source.headings or hi - lo > max_section_chars or thin:
            lo, hi = window_bounds(source, span[0], span[1], window_chars)
            mode = "window"
        else:
            mode = "section"
        regions.append(_region(source, lo, hi, span, mode))
    return {**base, "mode": regions[0].mode, "heading_path": regions[0].heading_path, "regions": regions}


def read_note(source: NoteSource, offset: int = 0, limit: int = 8000) -> dict:
    """R3.1 — a whole note, paged. For reading a status document end to end
    before a session rather than a quote at a time."""
    body = source.body
    offset = max(0, min(offset, len(body)))
    text = body[offset:offset + max(limit, 0)]
    out = {
        "path": source.path,
        "frontmatter": source.frontmatter,
        "text": text,
        "offset": offset,
        "returned_chars": len(text),
        "total_chars": len(body),
    }
    if source.frontmatter_error:
        out["frontmatter_error"] = source.frontmatter_error
    return out
