"""
Convert a PDF sourcebook into Markdown notes the existing pipeline can read.

Deliberately a SEPARATE step rather than a PDF reader wired into discovery.
Once a book is Markdown with real `#` headings, everything downstream works
unchanged — chunking, heading paths, quote verification, note_context,
read_note — and none of it has to learn what a PDF is. It also makes the
result auditable: the text the model will read is on disk, so when a quote
comes back mangled you can open the note and see whether the book or the
extractor did it.

Three things a D&D sourcebook does that a naive `page.get_text()` gets wrong:

* Two columns. Reading a page top-to-bottom interleaves the columns and turns
  two arguments into one nonsense one. Measured on Sword Coast Adventurer's
  Guide: a clean gutter at 48% of page width that only 0.95 blocks per page
  cross, and ordering by column halves the backwards jumps within a column.

* No headings. A PDF has font sizes, not `#`. Body text in SCAG is 97.5%
  Times-Roman 9pt and its headings are Times-Bold at 10/11/14pt, so weight
  plus size recovers the hierarchy where size alone would not — SCAG has 27
  distinct sizes above body, nearly all of them OCR jitter.

* Page furniture. Running heads and page numbers repeat on every page and
  would be extracted as facts. They are dropped by repetition, not by
  position, so a book that puts them anywhere still loses them.

Read-only with respect to the PDF; writes only into the output directory.
"""
from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import pymupdf
import yaml

# A band this wide either side of the gutter still counts as "in" a column:
# column edges wobble by a point or two and a hard line would misfile them.
GUTTER_TOLERANCE = 0.03
# Where to look for the gutter. Outside this range it would be a margin.
GUTTER_SEARCH = (0.30, 0.70)
# A span this much larger than body text is a heading candidate.
HEADING_SIZE_RATIO = 1.12
# …and no heading is meaningfully smaller than the body text it introduces.
MIN_HEADING_RATIO = 0.98
# Heading sizes within this many points of each other are the same level —
# without it, OCR jitter (10.5, 10.6, 10.7 …) becomes three levels.
SIZE_CLUSTER_PT = 0.8
# A heading is short. Anything longer is body text that happens to be bold.
MAX_HEADING_CHARS = 90
# …and long enough to be a name. Below this it is a drop cap, a folio letter
# or a roman numeral set in display type, which produced a chapter titled "I".
MIN_HEADING_CHARS = 3
# A heading level has to recur to be a structural tier. A cover or a plate
# carries the largest type in the book and appears once or twice; splitting
# chapters on it put 125 pages into a single note.
MIN_CHAPTER_HEADINGS = 3
# A "heading" this full of one-letter tokens is not a heading: it is a
# decorative alphabet chart or a rune table, which SCAG sets in display type
# and which would otherwise land in heading paths as `A B c D E F G H I J K`.
ALPHABET_SOUP_TOKENS = 5
ALPHABET_SOUP_RATIO = 0.6
# A space whose surrounding glyph gap is smaller than this fraction of the
# font size was never a word space — it is letter-spacing in a display font,
# reported as spaces by the text layer ("AM PH AIL" for AMPHAIL). A real word
# space runs 25-30% of font size; the spurious ones measured 0-4%.
WORD_SPACE_RATIO = 0.15
# …and a line is only treated as letter-spaced when this share of its spaces
# are that narrow. Below it the line is ordinary prose whose spaces are real.
LETTER_SPACED_LINE_RATIO = 0.6
# A line repeated on at least this fraction of pages is furniture.
FURNITURE_THRESHOLD = 0.4

_WS = re.compile(r"\s+")
# A hyphen at the end of a line, joining a word split across lines. The space
# is optional because extraction sometimes keeps the line break as a space.
_HYPHEN_BREAK = re.compile(r"(\w)[-‐‑]\s+(\w)")
_PAGE_NUMBER = re.compile(r"^\s*\d{1,4}\s*$")


@dataclass(frozen=True)
class Block:
    """One text block, with what is needed to place and classify it."""

    bbox: tuple[float, float, float, float]
    text: str
    size: float  # dominant font size, by characters
    bold: bool
    page: int

    @property
    def top(self) -> float:
        return self.bbox[1]


@dataclass(frozen=True)
class Chapter:
    title: str
    first_page: int
    last_page: int
    markdown: str


def normalize(text: str) -> str:
    """Collapse whitespace and repair words split across a line break.

    Sourcebooks hyphenate heavily — 46 line-end breaks per 5 pages in SCAG,
    130 in the Russian books — and leaving them in means the quote a model
    copies contains a hyphen the reader's search will never match.
    """
    text = unicodedata.normalize("NFC", text)
    text = _HYPHEN_BREAK.sub(r"\1\2", text)
    return _WS.sub(" ", text).strip()


def _spans(block: dict) -> list[dict]:
    return [s for line in block.get("lines", []) for s in line.get("spans", [])
            if s.get("text", "").strip()]


def block_text(block: dict) -> str:
    """The block's text, joining spans the way the PDF itself does.

    Spans within one line are concatenated with NOTHING between them: a span
    boundary is a change of font or position, not a word boundary, and the
    span text already carries whatever spaces belong there. Joining spans with
    a space instead — which is the obvious thing to write — inserts one at
    every boundary, and a book whose text layer positions words individually
    (as SCAG's OCR-derived layer does) comes out as "C it ade l Fe lbarr".
    That damage looks exactly like a bad scan, which is what it was mistaken
    for; the book is fine.

    Lines within a block ARE joined with a space, since a line break inside a
    paragraph is a word boundary.
    """
    lines = []
    for line in block.get("lines", []):
        text = "".join(s.get("text", "") for s in line.get("spans", []))
        if text.strip():
            lines.append(text.strip())
    return " ".join(lines)


def page_blocks(page, page_number: int) -> list[Block]:
    out: list[Block] = []
    for raw in page.get_text("dict")["blocks"]:
        if raw.get("type") != 0:
            continue
        spans = _spans(raw)
        if not spans:
            continue
        text = normalize(block_text(raw))
        if not text:
            continue
        # Dominant size and weight, weighted by characters: a heading with a
        # stray body-sized space should still read as a heading.
        sizes: Counter = Counter()
        bold_chars = 0
        for span in spans:
            n = len(span["text"].strip())
            sizes[round(span["size"], 1)] += n
            if "bold" in span.get("font", "").lower():
                bold_chars += n
        size = sizes.most_common(1)[0][0]
        total = sum(sizes.values()) or 1
        out.append(Block(tuple(raw["bbox"]), text, size, bold_chars / total > 0.6, page_number))
    return out


def gutter_fraction(doc, sample: int = 40, start: float = 0.25) -> tuple[float, float]:
    """Where the column gutter sits, as a fraction of page width, and how many
    blocks per page cross it.

    Found as the least-crossed vertical band rather than assumed at the centre:
    a book with unequal columns or a wide outer margin does not put it at 50%,
    and a crossing rate near zero is what proves the page really is two-column.
    """
    steps = 100
    crossed = [0] * steps
    pages = 0
    first = int(doc.page_count * start)
    for number in range(first, min(first + sample, doc.page_count)):
        page = doc[number]
        width = page.rect.width or 1
        blocks = page_blocks(page, number)
        if not blocks:
            continue
        pages += 1
        for block in blocks:
            lo = max(0, int(block.bbox[0] / width * steps))
            hi = min(steps, int(block.bbox[2] / width * steps) + 1)
            for i in range(lo, hi):
                crossed[i] += 1
    if not pages:
        return 0.5, 0.0
    lo, hi = (int(steps * f) for f in GUTTER_SEARCH)
    best = min(range(lo, hi), key=lambda i: crossed[i])
    return (best + 0.5) / steps, crossed[best] / pages


def order_blocks(blocks: list[Block], page_width: float, gutter: float) -> list[Block]:
    """Column reading order: down the left column, then down the right.

    A block spanning the gutter is full-width — a chapter title, a wide table,
    a banner — and splits the page into horizontal bands. Columns are read
    within a band, so a heading halfway down the page does not get sorted
    above the text that precedes it.
    """
    if not blocks:
        return []
    gutter_x = page_width * gutter
    tolerance = page_width * GUTTER_TOLERANCE
    full = [b for b in blocks
            if b.bbox[0] < gutter_x - tolerance and b.bbox[2] > gutter_x + tolerance]
    columns = [b for b in blocks if b not in full]

    ordered: list[Block] = []
    low = float("-inf")
    for divider in sorted(full, key=lambda b: b.top) + [None]:
        high = divider.top if divider else float("inf")
        band = [b for b in columns if low <= b.top < high]
        left = sorted([b for b in band if b.bbox[2] <= gutter_x + tolerance],
                      key=lambda b: b.top)
        right = sorted([b for b in band if b.bbox[0] > gutter_x - tolerance],
                       key=lambda b: b.top)
        ordered += left + right
        if divider is not None:
            ordered.append(divider)
            low = divider.top
    return ordered


def find_furniture(pages: list[list[Block]]) -> set[str]:
    """Lines that repeat across pages: running heads, footers, section rubrics.

    Bare page numbers are dropped separately, by shape — they differ on every
    page, so repetition cannot catch them.
    """
    counts: Counter = Counter()
    for blocks in pages:
        for text in {b.text for b in blocks if len(b.text) <= 60}:
            counts[text] += 1
    threshold = max(3, int(len(pages) * FURNITURE_THRESHOLD))
    return {text for text, n in counts.items() if n >= threshold}


def body_style(pages: list[list[Block]]) -> float:
    """The dominant body-text size, by characters."""
    sizes: Counter = Counter()
    for blocks in pages:
        for block in blocks:
            sizes[block.size] += len(block.text)
    return sizes.most_common(1)[0][0] if sizes else 10.0


def heading_levels(pages: list[list[Block]], body: float) -> dict[float, int]:
    """Map each heading size to a Markdown level, largest size = level 1.

    Sizes are clustered first: SCAG's OCR reports 10.5, 10.6 and 10.7pt for
    what is typographically one heading level, and treating those as three
    levels would produce a heading path that nests where the book does not.
    """
    sizes: Counter = Counter()
    for blocks in pages:
        for block in blocks:
            if _is_heading_shape(block, body):
                sizes[block.size] += 1
    if not sizes:
        return {}
    clusters: list[list[float]] = []
    for size in sorted(sizes, reverse=True):
        if clusters and clusters[-1][-1] - size <= SIZE_CLUSTER_PT:
            clusters[-1].append(size)
        else:
            clusters.append([size])
    levels: dict[float, int] = {}
    for index, cluster in enumerate(clusters):
        for size in cluster:
            levels[size] = min(index + 1, 6)
    return levels


def is_alphabet_soup(text: str) -> bool:
    """Whether a short bold line is really a decorative character chart.

    SCAG sets alphabet and rune plates in display type, so they pass every
    other heading test — bold, large, short — and arrive as headings full of
    single letters. Nothing downstream can recover from that: a heading path
    ending in `A B c D E F G` is worse than no heading at all.
    """
    tokens = [t for t in text.split() if any(ch.isalnum() for ch in t)]
    if len(tokens) < ALPHABET_SOUP_TOKENS:
        return False
    singles = sum(1 for t in tokens if len(t) == 1)
    return singles / len(tokens) >= ALPHABET_SOUP_RATIO


def _space_gaps(chars: list[dict]) -> list[tuple[int, float]]:
    """(index, gap as a fraction of font size) for each space glyph."""
    out = []
    for index, char in enumerate(chars):
        if char["c"] != " " or index == 0 or index + 1 >= len(chars):
            continue
        gap = chars[index + 1]["bbox"][0] - chars[index - 1]["bbox"][2]
        size = char.get("size") or (char["bbox"][3] - char["bbox"][1]) or 1
        out.append((index, gap / size))
    return out


def repair_letter_spacing(chars: list[dict]) -> str:
    """Rebuild a line from its glyphs, dropping letter-spacing that the text
    layer reports as spaces.

    The decision is per LINE, not per space. Measured on this corpus, ordinary
    body prose puts 99% of its space gaps between 0.21 and 0.36 of the font
    size, so a per-space threshold applied to prose deletes real word spaces —
    it turned "place of worship" into "place ofworship". A display line that
    is genuinely letter-spaced has almost all of its gaps below the threshold,
    which is what this tests before touching anything.

    Geometry rather than a word list, so it is language-independent: the
    Russian books need the same repair and share no vocabulary with SCAG.
    """
    gaps = _space_gaps(chars)
    text = _WS.sub(" ", "".join(c["c"] for c in chars)).strip()
    if not gaps:
        return text
    narrow = [g for _, g in gaps if g < WORD_SPACE_RATIO]
    if len(narrow) / len(gaps) < LETTER_SPACED_LINE_RATIO:
        return text  # an ordinary line; its spaces are real
    drop = {index for index, g in gaps if g < WORD_SPACE_RATIO}
    kept = "".join(c["c"] for i, c in enumerate(chars) if i not in drop)
    return _WS.sub(" ", kept).strip()


def heading_text(page, block: Block) -> str:
    """`block.text` with display letter-spacing repaired, when it needs it."""
    tokens = [t for t in block.text.split() if t.isalpha()]
    if len(tokens) < 2 or sum(1 for t in tokens if len(t) <= 2) / len(tokens) < 0.5:
        return block.text
    for raw in page.get_text("rawdict")["blocks"]:
        if raw.get("type") != 0:
            continue
        for line in raw.get("lines", []):
            chars = [c for s in line.get("spans", []) for c in s.get("chars", [])]
            if not chars:
                continue
            if normalize("".join(c["c"] for c in chars))[:14] == block.text[:14]:
                repaired = repair_letter_spacing(chars)
                if repaired:
                    return repaired
    return block.text


def chapter_level(pages: list[list[Block]], body: float, levels: dict[float, int]) -> int:
    """Which heading level starts a new chapter note.

    The shallowest level that recurs, not simply level 1. Over a whole book
    the largest type belongs to the cover and the full-page plates, which
    appear once or twice — splitting on those produced two notes for 161
    pages, one of them 596,000 characters. Chapter headings are the shallowest
    tier that behaves like a series.
    """
    counts: Counter = Counter()
    for blocks in pages:
        for block in blocks:
            if _is_heading_shape(block, body):
                level = levels.get(block.size)
                if level:
                    counts[level] += 1
    recurring = [level for level, n in counts.items() if n >= MIN_CHAPTER_HEADINGS]
    return min(recurring) if recurring else 1


_EDGE_JUNK = re.compile(r"^[^\w]+|[^\w]+$")
_WORD = re.compile(r"[^\W\d_]+")


def clean_heading(text: str) -> str:
    """Strip the decorative rule a running head trails behind it.

    A scanned page turns an ornamental border into a run of tildes, dashes,
    quotes and underscores on the end of the heading. It differs page to page,
    so the repetition test never catches it, and it ends up inside chapter
    titles and the file names built from them.
    """
    return _EDGE_JUNK.sub("", text).strip()


def looks_like_heading(text: str) -> bool:
    """Whether a short display line is words rather than decoration.

    A page is full of large bold things that are not headings: drop caps, folio
    letters, map scale bars, the rules of an ornamental border. Each one
    otherwise starts a new chapter note — the worst put 96,000 characters
    under a chapter called `r -`.
    """
    words = _WORD.findall(text)
    if not any(len(word) >= 3 for word in words):
        return False
    dense = sum(1 for ch in text if not ch.isspace())
    letters = sum(1 for ch in text if ch.isalpha())
    return dense > 0 and letters / dense >= 0.55


def _is_heading_shape(block: Block, body: float) -> bool:
    """Bold, or meaningfully larger than body text — and short either way.

    Bold alone is not enough: a sourcebook sets sidebar text, table labels and
    stat-block lines in bold at SMALLER than body size, and taking those as
    headings invented a whole 7pt heading level under a 9.1pt body. A heading
    is never smaller than the text it introduces.
    """
    if not MIN_HEADING_CHARS <= len(block.text) <= MAX_HEADING_CHARS:
        return False
    if not looks_like_heading(block.text):
        return False
    if block.size < body * MIN_HEADING_RATIO:
        return False
    if is_alphabet_soup(block.text):
        return False
    return block.bold or block.size >= body * HEADING_SIZE_RATIO


def convert(
    pdf_path: Path,
    out_dir: Path,
    *,
    book_title: str | None = None,
    first_page: int = 1,
    last_page: int | None = None,
    page_offset: int = 0,
) -> list[Chapter]:
    """Convert `pdf_path` into one Markdown note per chapter under `out_dir`.

    `page_offset` is added to the PDF's own page index to produce the page
    number printed in the book, so a citation matches what a reader holding
    the book would see.
    """
    doc = pymupdf.open(pdf_path)
    title = book_title or pdf_path.stem
    last = doc.page_count if last_page is None else min(last_page, doc.page_count)
    numbers = list(range(max(first_page - 1, 0), last))

    gutter, _ = gutter_fraction(doc)
    pages = [page_blocks(doc[n], n) for n in numbers]
    widths = [doc[n].rect.width or 1 for n in numbers]

    furniture = find_furniture(pages)
    body = body_style(pages)
    levels = heading_levels(pages, body)
    split_at = chapter_level(pages, body, levels)

    chapters: list[Chapter] = []
    current: list[str] = []
    current_title = title
    current_first = numbers[0] + page_offset if numbers else 0

    def flush(last_seen: int) -> None:
        # Page markers alone are not content. Without this, a book whose first
        # chapter heading is on page 1 opens with a stub note holding nothing
        # but `<!-- page 1 -->`, which then gets extracted from.
        if not any(line.strip() and not line.lstrip().startswith("<!--") for line in current):
            return
        chapters.append(Chapter(current_title, current_first, last_seen,
                                "\n".join(current).strip() + "\n"))

    for blocks, width, number in zip(pages, widths, numbers):
        # 1-based, so a page marker matches what a PDF reader shows. An offset
        # shifts it again to the number printed in the book, which on a
        # sourcebook with front matter is not the same thing.
        printed = number + 1 + page_offset
        current.append(f"\n<!-- page {printed} -->\n")
        for block in order_blocks(blocks, width, gutter):
            if block.text in furniture or _PAGE_NUMBER.match(block.text):
                continue
            level = levels.get(block.size) if _is_heading_shape(block, body) else None
            text = clean_heading(heading_text(doc[number], block)) if level else block.text
            if level is not None and level <= split_at:
                # A level-1 heading starts a new chapter file, whose own title
                # line is written from the frontmatter below — emitting the
                # block too would open every chapter with the title twice.
                flush(printed)
                current = [f"\n<!-- page {printed} -->\n"]
                current_title = text
                current_first = printed
                continue
            if level:
                current.append(f"\n{'#' * level} {text}\n")
            else:
                current.append(block.text + "\n")
    flush(numbers[-1] + page_offset if numbers else 0)
    doc.close()

    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Chapter] = []
    for index, chapter in enumerate(chapters, 1):
        name = f"{index:02d}. {_safe_name(chapter.title)}.md"
        # Serialised, not formatted by hand: a chapter title routinely holds a
        # colon ("CHAPTER 3: RACES OF THE REALMS") or an apostrophe ("Sword
        # Coast Adventurer's Guide"), either of which breaks unquoted YAML.
        # Discovery then treats the whole file as body and the metadata lines
        # become extractable text — the exact noise this frontmatter exists to
        # keep out of the facts.
        meta = yaml.safe_dump(
            {"source": title, "chapter": chapter.title,
             "pages": f"{chapter.first_page}-{chapter.last_page}", "kind": "sourcebook"},
            allow_unicode=True, sort_keys=False, default_flow_style=False,
        )
        front = f"---\n{meta}---\n\n# {chapter.title}\n\n"
        (out_dir / name).write_text(front + chapter.markdown, encoding="utf-8")
        written.append(chapter)
    return written


def _safe_name(text: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*]', "", text).strip().strip(".")
    return (cleaned or "Untitled")[:60]


def main() -> None:
    """Run: python -m extraction_pipeline.pdf_convert <book.pdf> --out <dir>

    The output is a vault of ordinary Markdown notes. Extract from it with a
    normal run pointed at that folder — `--layer reference`, since a published
    sourcebook is neither the DM's own notes nor a player's account.
    """
    import argparse
    import sys

    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(
        prog="pdf_convert", description="Convert a PDF sourcebook to Markdown notes.")
    parser.add_argument("pdf", type=Path)
    parser.add_argument("--out", type=Path, required=True, help="directory to write notes into")
    parser.add_argument("--title", default=None, help="book title; defaults to the file name")
    parser.add_argument("--first-page", dest="first_page", type=int, default=1,
                        help="first PDF page to convert, 1-based (default: 1)")
    parser.add_argument("--last-page", dest="last_page", type=int, default=None)
    parser.add_argument("--page-offset", dest="page_offset", type=int, default=0,
                        help="added to the PDF page index to get the number printed in the book")
    args = parser.parse_args()

    if not args.pdf.is_file():
        print(f"error: no such file: {args.pdf}", file=sys.stderr)
        raise SystemExit(2)

    chapters = convert(args.pdf, args.out, book_title=args.title,
                       first_page=args.first_page, last_page=args.last_page,
                       page_offset=args.page_offset)
    total = sum(len(c.markdown) for c in chapters)
    print(f"{len(chapters)} note(s), {total:,} characters -> {args.out}")
    for index, chapter in enumerate(chapters, 1):
        print(f"  {index:02d}. pp.{chapter.first_page}-{chapter.last_page}  "
              f"{len(chapter.markdown):>7,} chars  {chapter.title[:54]}")


if __name__ == "__main__":
    main()
