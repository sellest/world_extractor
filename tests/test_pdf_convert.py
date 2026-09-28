"""PDF -> Markdown conversion. Builds its own PDFs with pymupdf so the suite
never depends on a book being present on disk."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

pymupdf = pytest.importorskip("pymupdf")

from extraction_pipeline import pdf_convert as pc


def block(x0, y0, x1, y1, text, size=9.0, bold=False, page=0) -> pc.Block:
    return pc.Block((x0, y0, x1, y1), text, size, bold, page)


# --- normalization ---------------------------------------------------------

def test_line_break_hyphens_are_repaired():
    assert pc.normalize("защи- щать город") == "защищать город"
    assert pc.normalize("defend-\ning the wealth") == "defending the wealth"


def test_a_real_hyphenated_word_survives():
    assert pc.normalize("half-elf ranger") == "half-elf ranger"


def test_whitespace_collapses():
    assert pc.normalize("a   b\n\n c") == "a b c"


# --- alphabet soup ---------------------------------------------------------

def test_an_alphabet_chart_is_not_a_heading():
    assert pc.is_alphabet_soup("A B c D E F G H I J K L M")
    assert pc.is_alphabet_soup("N 0 p Q R s T u v w x y z")


def test_a_real_heading_with_short_words_survives():
    assert not pc.is_alphabet_soup("NOTE TO THE DM")
    assert not pc.is_alphabet_soup("THE LORDS' ALLIANCE")
    assert not pc.is_alphabet_soup("AMPHAIL")


# --- letter-spacing repair -------------------------------------------------

def chars(spec: str, size: float = 14.0, gap: float = 0.2, word_gap: float = 4.0):
    """Glyphs laid out left to right; '|' marks a real word gap."""
    out, x = [], 0.0
    for ch in spec:
        if ch == "|":
            out.append({"c": " ", "size": size, "bbox": (x, 0, x + word_gap, size)})
            x += word_gap
            continue
        if ch == " ":
            out.append({"c": " ", "size": size, "bbox": (x, 0, x + gap, size)})
            x += gap
            continue
        out.append({"c": ch, "size": size, "bbox": (x, 0, x + 8, size)})
        x += 8 + gap
    return out


def test_display_letter_spacing_is_removed():
    # "AM PH AIL" as the text layer reports it, with sub-word gaps
    assert pc.repair_letter_spacing(chars("AM PH AIL")) == "AMPHAIL"


def test_a_real_word_space_is_kept():
    assert pc.repair_letter_spacing(chars("NOTE|TO|THE|DM")) == "NOTE TO THE DM"


def test_mixed_spacing_keeps_only_the_wide_gaps():
    assert pc.repair_letter_spacing(chars("AM PH AIL|DALE")) == "AMPHAIL DALE"


# --- column ordering -------------------------------------------------------

WIDTH = 600.0
GUTTER = 0.5


def test_two_columns_are_read_down_then_across():
    blocks = [
        block(40, 100, 280, 140, "left one"),
        block(320, 100, 560, 140, "right one"),
        block(40, 200, 280, 240, "left two"),
        block(320, 200, 560, 240, "right two"),
    ]
    ordered = [b.text for b in pc.order_blocks(blocks, WIDTH, GUTTER)]
    assert ordered == ["left one", "left two", "right one", "right two"]


def test_a_full_width_block_splits_the_page_into_bands():
    """A heading halfway down must not sort above the text it follows."""
    blocks = [
        block(40, 100, 280, 140, "left top"),
        block(320, 100, 560, 140, "right top"),
        block(40, 300, 560, 330, "BANNER ACROSS"),
        block(40, 400, 280, 440, "left below"),
        block(320, 400, 560, 440, "right below"),
    ]
    ordered = [b.text for b in pc.order_blocks(blocks, WIDTH, GUTTER)]
    assert ordered == ["left top", "right top", "BANNER ACROSS", "left below", "right below"]


def test_a_single_column_page_keeps_document_order():
    blocks = [block(40, 100 + i * 50, 560, 140 + i * 50, f"para {i}") for i in range(4)]
    ordered = [b.text for b in pc.order_blocks(blocks, WIDTH, GUTTER)]
    assert ordered == ["para 0", "para 1", "para 2", "para 3"]


def test_ordering_an_empty_page_is_not_an_error():
    assert pc.order_blocks([], WIDTH, GUTTER) == []


# --- heading classification ------------------------------------------------

def test_bold_text_smaller_than_body_is_not_a_heading():
    """Sidebar labels and stat-block lines are bold but small; taking them as
    headings invented a 7pt heading level under a 9.1pt body."""
    assert not pc._is_heading_shape(block(0, 0, 100, 10, "Armor Class", 7.0, bold=True), 9.1)


def test_bold_text_at_body_size_is_a_heading():
    assert pc._is_heading_shape(block(0, 0, 100, 10, "AMPHAIL", 10.5, bold=True), 9.1)


def test_large_text_is_a_heading_even_unbolded():
    assert pc._is_heading_shape(block(0, 0, 100, 10, "THE NORTH", 14.0), 9.1)


def test_a_long_bold_paragraph_is_not_a_heading():
    assert not pc._is_heading_shape(block(0, 0, 500, 10, "x" * 200, 12.0, bold=True), 9.1)


def test_heading_sizes_cluster_so_ocr_jitter_is_one_level():
    pages = [[
        block(0, 0, 100, 10, "BIG", 16.5, bold=True),
        block(0, 20, 100, 30, "MID A", 10.5, bold=True),
        block(0, 40, 100, 50, "MID B", 10.6, bold=True),
        block(0, 60, 100, 70, "MID C", 10.7, bold=True),
        block(0, 80, 100, 90, "body text here", 9.1),
    ]]
    levels = pc.heading_levels(pages, 9.1)
    assert levels[16.5] == 1
    # 10.5/10.6/10.7 are one typographic level, not three
    assert levels[10.5] == levels[10.6] == levels[10.7] == 2


# --- furniture -------------------------------------------------------------

def test_lines_repeated_across_pages_are_furniture():
    pages = [[block(0, 0, 200, 10, "CHAPTER 2 THE NORTH"),
              block(0, 20, 200, 30, f"unique body {i}")] for i in range(10)]
    furniture = pc.find_furniture(pages)
    assert "CHAPTER 2 THE NORTH" in furniture
    assert "unique body 3" not in furniture


def test_a_line_on_only_a_couple_of_pages_is_not_furniture():
    pages = [[block(0, 0, 200, 10, "rare line" if i < 2 else f"body {i}")] for i in range(10)]
    assert "rare line" not in pc.find_furniture(pages)


# --- end to end on a generated PDF ----------------------------------------

@pytest.fixture
def two_column_pdf(tmp_path: Path) -> Path:
    """Three pages, two columns, a heading hierarchy and a running head."""
    doc = pymupdf.open()
    for page_no in range(3):
        page = doc.new_page(width=WIDTH, height=800)
        page.insert_text((40, 40), "RUNNING HEAD", fontsize=8)
        page.insert_text((290, 780), str(page_no + 1), fontsize=8)
        if page_no == 0:
            page.insert_text((40, 80), "THE NORTH", fontsize=16, fontname="hebo")
        page.insert_text((40, 120), f"SETTLEMENT {page_no}", fontsize=11, fontname="hebo")
        # Text boxes, not bare insert_text: two strings placed on one baseline
        # are grouped into a single block, so the columns would never be
        # separate blocks and the ordering under test could not be exercised.
        left = "\n".join(f"left column line {page_no}-{i}" for i in range(6))
        right = "\n".join(f"right column line {page_no}-{i}" for i in range(6))
        page.insert_textbox(pymupdf.Rect(40, 140, 280, 380), left, fontsize=9)
        page.insert_textbox(pymupdf.Rect(320, 140, 560, 380), right, fontsize=9)
    out = tmp_path / "book.pdf"
    doc.save(out)
    doc.close()
    return out


def test_convert_writes_markdown_with_headings(two_column_pdf, tmp_path):
    out_dir = tmp_path / "out"
    chapters = pc.convert(two_column_pdf, out_dir, book_title="Test Book")
    assert chapters
    files = sorted(out_dir.glob("*.md"))
    assert files
    text = files[0].read_text(encoding="utf-8")
    assert "source: Test Book" in text
    assert "SETTLEMENT 0" in text
    assert "#" in text


def test_convert_keeps_columns_in_order(two_column_pdf, tmp_path):
    out_dir = tmp_path / "out"
    pc.convert(two_column_pdf, out_dir, book_title="Test Book")
    text = "\n".join(p.read_text(encoding="utf-8") for p in sorted(out_dir.glob("*.md")))
    # the whole left column of page 0 precedes the whole right column
    assert text.index("left column line 0-5") < text.index("right column line 0-0")


def test_convert_drops_the_running_head_and_page_numbers(two_column_pdf, tmp_path):
    out_dir = tmp_path / "out"
    pc.convert(two_column_pdf, out_dir, book_title="Test Book")
    text = "\n".join(p.read_text(encoding="utf-8") for p in sorted(out_dir.glob("*.md")))
    assert "RUNNING HEAD" not in text
    assert not [ln for ln in text.splitlines() if ln.strip().isdigit()]


def test_convert_records_the_page_range(two_column_pdf, tmp_path):
    out_dir = tmp_path / "out"
    pc.convert(two_column_pdf, out_dir, book_title="Test Book", page_offset=10)
    text = sorted(out_dir.glob("*.md"))[0].read_text(encoding="utf-8")
    # page markers are 1-based (matching a PDF reader), then shifted by the
    # offset, so the first page of a book with 10 pages of front matter is 11
    assert "pages: 11-" in text
    assert "<!-- page 11 -->" in text


def test_convert_does_not_modify_the_pdf(two_column_pdf, tmp_path):
    before = two_column_pdf.stat().st_mtime_ns, two_column_pdf.stat().st_size
    pc.convert(two_column_pdf, tmp_path / "out", book_title="Test Book")
    assert (two_column_pdf.stat().st_mtime_ns, two_column_pdf.stat().st_size) == before


# --- span joining (regression) --------------------------------------------

def test_spans_within_a_line_join_without_added_spaces():
    """A span boundary is a change of font or position, not a word boundary.
    Joining spans with a space turned "Citadel Felbarr" into
    "C it ade l Fe lbarr" on every book whose text layer positions words
    individually — damage that looks exactly like a bad scan."""
    block = {"lines": [{"spans": [
        {"text": "C"}, {"text": "it"}, {"text": "ade"}, {"text": "l"},
        {"text": " Felbarr"},
    ]}]}
    assert pc.block_text(block) == "Citadel Felbarr"


def test_lines_within_a_block_join_with_a_space():
    block = {"lines": [
        {"spans": [{"text": "the great North"}]},
        {"spans": [{"text": "kingdom of the shield"}]},
    ]}
    assert pc.block_text(block) == "the great North kingdom of the shield"


def test_block_text_keeps_spaces_the_spans_already_carry():
    block = {"lines": [{"spans": [{"text": "a place of "}, {"text": "worship"}]}]}
    assert pc.block_text(block) == "a place of worship"


# --- heading sanity (regression) ------------------------------------------

def test_decoration_is_not_a_heading():
    """Drop caps, folio letters, map scale bars and ornamental rules are all
    large and bold. Each one otherwise started a new chapter note."""
    assert not pc.looks_like_heading("r -")
    assert not pc.looks_like_heading("I iF")
    assert not pc.looks_like_heading("8 9 0 10 50 100")
    assert not pc.looks_like_heading("11111111")


def test_real_headings_pass_the_sanity_check():
    assert pc.looks_like_heading("THE LORDS' ALLIANCE")
    assert pc.looks_like_heading("CITADEL FELBARR")
    assert pc.looks_like_heading("CHAPTER 2: THE SWORD COAST AND THE NORTH")


def test_trailing_ornament_is_stripped_from_a_heading():
    assert pc.clean_heading("CHAPTER 5 I BACKGROUNDS ~~~--!!!... ~ ...--") == \
        "CHAPTER 5 I BACKGROUNDS"


def test_chapter_level_is_the_shallowest_recurring_one():
    """The cover carries the largest type in the book and appears once;
    splitting on it put 125 pages into a single note."""
    pages = [[
        block(0, 0, 100, 10, "THE COVER", 40.0, bold=True),       # level 1, once
        block(0, 20, 100, 30, "CHAPTER ONE", 16.0, bold=True),    # level 2
        block(0, 40, 100, 50, "body text", 9.0),
    ], [
        block(0, 0, 100, 10, "CHAPTER TWO", 16.0, bold=True),
        block(0, 20, 100, 30, "body text", 9.0),
    ], [
        block(0, 0, 100, 10, "CHAPTER THREE", 16.0, bold=True),
        block(0, 20, 100, 30, "body text", 9.0),
    ]]
    levels = pc.heading_levels(pages, 9.0)
    assert pc.chapter_level(pages, 9.0, levels) == levels[16.0]
    assert levels[16.0] > levels[40.0]


def test_frontmatter_survives_colons_and_apostrophes(tmp_path):
    """A chapter title routinely holds a colon ("CHAPTER 3: RACES OF THE
    REALMS") or an apostrophe. Unquoted, either breaks the YAML, discovery
    treats the whole file as body, and the metadata lines become extractable
    text."""
    import yaml
    doc = pymupdf.open()
    page = doc.new_page(width=WIDTH, height=800)
    page.insert_text((40, 80), "CHAPTER 3: RACES OF THE REALMS", fontsize=16, fontname="hebo")
    page.insert_textbox(pymupdf.Rect(40, 140, 280, 380),
                        "\n".join(f"body line {i}" for i in range(6)), fontsize=9)
    src = tmp_path / "b.pdf"
    doc.save(src)
    doc.close()

    out_dir = tmp_path / "out"
    pc.convert(src, out_dir, book_title="Sword Coast Adventurer's Guide")
    for path in out_dir.glob("*.md"):
        raw = path.read_text(encoding="utf-8")
        assert raw.startswith("---\n")
        front = raw.split("---", 2)[1]
        parsed = yaml.safe_load(front)          # must not raise
        assert isinstance(parsed, dict)
        assert parsed["source"] == "Sword Coast Adventurer's Guide"
