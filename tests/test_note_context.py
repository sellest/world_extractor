"""Item 2 of assignments/note-context-requirements.md — the batched tool."""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from world_index import note_context as nc
from world_index import render
from world_index import source_extraction as se
from world_index.db import create_schema

SECTIONED = (
    "# Освобождая Штормрек\n"
    "\n"
    "## Потенциальные сценарии\n"
    "\n"
    "Каладвен сражается с Шаррутом и побеждает его.\n"
    "\n"
    "## Последствия\n"
    "\n"
    "Город празднует победу.\n"
)

# paragraphs end in a full stop so a boundary cut is distinguishable from a
# mid-paragraph one
PROSE = "\n\n".join(f"Абзац {i}. " + ("слово " * 30).strip() + "." for i in range(60))
TWICE = "# A\n\nповторяющаяся строка\n\n## B\n\nповторяющаяся строка\n"


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    root = tmp_path / "vault"
    (root / "chapters").mkdir(parents=True)
    (root / "journals").mkdir()
    (root / "chapters" / "plan.md").write_text(SECTIONED, encoding="utf-8")
    (root / "journals" / "journal.md").write_text(
        PROSE + "\n\nИллиндра ударила Каладвен ножом в спину.\n\n" + PROSE, encoding="utf-8")
    (root / "chapters" / "twice.md").write_text(TWICE, encoding="utf-8")
    (root / "chapters" / "big.md").write_text("# H\n\n" + PROSE, encoding="utf-8")
    return root


@pytest.fixture
def conn(vault: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    create_schema(conn)
    conn.execute("INSERT INTO entities (id, canonical_name, kind) VALUES (1, 'Каладвен', 'character')")
    for path in ("chapters/plan.md", "journals/journal.md", "chapters/twice.md",
                 "chapters/big.md", "chapters/gone.md"):
        conn.execute("INSERT INTO notes (note_path, layer, title) VALUES (?, 'canon', ?)",
                     (path, Path(path).stem))
    rows = [
        (1, "Каладвен сражается с Шаррутом и побеждает его", "chapters/plan.md", 1),
        (2, "Иллиндра ударила Каладвен ножом в спину", "journals/journal.md", 1),
        (3, "повторяющаяся строка", "chapters/twice.md", 1),
        (4, "эта формулировка никогда не была цитатой", "chapters/plan.md", 0),
        (5, "этой строки в заметке больше нет", "chapters/plan.md", 1),
        (6, "Абзац 7.", "chapters/big.md", 1),
        (7, "Город празднует победу", "chapters/gone.md", 1),
    ]
    for fact_id, quote, note_path, verified in rows:
        conn.execute(
            "INSERT INTO facts (id, entity_id, quote, note_path, chunk_index, position, verified, layer) "
            "VALUES (?, 1, ?, ?, 0, 0, ?, 'canon')", (fact_id, quote, note_path, verified))
    return conn


def entry(conn, vault, fact_id, **kw):
    return nc.gather(conn, vault, [fact_id], **kw)["entries"][0]


# --- R2.1 signature --------------------------------------------------------

def test_more_than_twenty_ids_is_refused(conn, vault):
    with pytest.raises(ValueError, match="at most 20"):
        nc.gather(conn, vault, list(range(1, 22)))


def test_no_ids_is_refused(conn, vault):
    with pytest.raises(ValueError, match="at least one"):
        nc.gather(conn, vault, [])


def test_window_scope_is_honoured(conn, vault):
    assert entry(conn, vault, 1, scope="window")["mode"] == "window"
    assert entry(conn, vault, 1)["mode"] == "section"


# --- R2.2 batching ---------------------------------------------------------

def test_results_come_back_in_the_order_the_ids_were_passed(conn, vault):
    ids = [3, 1, 2]
    result = nc.gather(conn, vault, ids)
    assert [e["fact_id"] for e in result["entries"]] == ids


def test_duplicate_ids_are_deduplicated_and_noted(conn, vault):
    result = nc.gather(conn, vault, [1, 1, 2, 1])
    assert [e["fact_id"] for e in result["entries"]] == [1, 2]
    assert result["duplicates_removed"] == 2


def test_an_unknown_fact_id_does_not_fail_the_call(conn, vault):
    result = nc.gather(conn, vault, [1, 999, 2])
    assert [e["error"] for e in result["entries"]] == [None, nc.FACT_NOT_FOUND, None]
    assert result["entries"][0]["text"]
    assert result["entries"][2]["text"]


def test_a_missing_note_does_not_fail_the_call(conn, vault):
    result = nc.gather(conn, vault, [7, 1])
    gone, fine = result["entries"]
    assert gone["error"] == se.NOTE_NOT_FOUND
    assert gone["path"] == "chapters/gone.md"
    assert "gone.md" in gone["attempted_path"]
    assert gone["text"] == ""  # never empty-without-explanation
    assert fine["error"] is None and fine["text"]


# --- R2.3 response shape ---------------------------------------------------

def test_single_match_carries_the_flat_field_set(conn, vault):
    e = entry(conn, vault, 1)
    for field in ("fact_id", "path", "frontmatter", "heading_path", "mode",
                  "quote_found", "match_count", "text", "quote_span", "truncated", "error"):
        assert field in e, field
    assert e["heading_path"] == ["Освобождая Штормрек", "Потенциальные сценарии"]
    assert e["match_count"] == 1
    lo, hi = e["quote_span"]
    assert e["text"][lo:hi] == "Каладвен сражается с Шаррутом и побеждает его"


def test_several_matches_carry_a_regions_array_instead(conn, vault):
    e = entry(conn, vault, 3)
    assert e["match_count"] == 2
    assert e["text"] == ""
    assert [r["heading_path"] for r in e["regions"]] == [["A"], ["A", "B"]]
    for region in e["regions"]:
        lo, hi = region["quote_span"]
        assert region["text"][lo:hi] == "повторяющаяся строка"


def test_an_unverified_quote_is_reported_as_never_having_been_one(conn, vault):
    e = entry(conn, vault, 4)
    assert e["quote_found"] is False
    assert e["was_verified"] is False
    assert e["anchor"] == se.ANCHOR_NONE
    assert e["text"]  # the head of the note, not nothing


def test_a_quote_edited_out_of_the_note_is_reported_as_an_edit(conn, vault):
    e = entry(conn, vault, 5)
    assert e["quote_found"] is False
    assert e["was_verified"] is True  # it matched at build time, so the note changed
    assert e["error"] is None
    assert e["mode"] == "window"


# --- R2.4 output limits ---------------------------------------------------

def test_per_entry_cap_cuts_at_a_paragraph_boundary(conn, vault):
    e = entry(conn, vault, 6, max_entry_chars=300)
    assert e["truncated"] is True
    assert len(e["text"]) <= 300
    assert e["text"].endswith(".")  # a whole paragraph, not a cut mid-sentence


def test_total_cap_withholds_later_entries_and_counts_them(conn, vault):
    result = nc.gather(conn, vault, [1, 2, 6], max_response_chars=100)
    assert result["dropped"] >= 1
    withheld = [e for e in result["entries"] if e["truncated"] and not e["text"]]
    assert withheld
    # a withheld entry still says what it is, so it can be re-asked on its own
    assert withheld[0]["path"]
    assert withheld[0]["error"] is None


def test_the_first_entry_is_never_withheld(conn, vault):
    """A budget so small that nothing fits must still answer the first id —
    otherwise a batch of one could come back with no content at all."""
    result = nc.gather(conn, vault, [6], max_response_chars=10)
    assert result["entries"][0]["text"]
    assert result["dropped"] == 0


def test_quote_span_is_dropped_when_the_cut_removes_the_quote(conn, vault):
    e = entry(conn, vault, 1, max_entry_chars=5)
    assert e["truncated"] is True
    assert e["quote_span"] is None  # never points into text the caller lacks


# --- rendering ------------------------------------------------------------

def test_rendered_output_shows_the_heading_trail_and_the_quote(conn, vault):
    text = render.render_note_context(nc.gather(conn, vault, [1]))
    assert "Потенциальные сценарии" in text
    assert "Каладвен сражается с Шаррутом" in text
    assert "## fact 1" in text


def test_rendered_output_names_the_error_and_the_attempted_path(conn, vault):
    text = render.render_note_context(nc.gather(conn, vault, [7]))
    assert se.NOTE_NOT_FOUND in text
    assert "gone.md" in text


def test_rendered_output_distinguishes_the_two_not_found_cases(conn, vault):
    never = render.render_note_context(nc.gather(conn, vault, [4]))
    edited = render.render_note_context(nc.gather(conn, vault, [5]))
    assert "never a verbatim quote" in never
    assert "has been edited since" in edited


def test_rendered_output_reports_duplicates_and_drops(conn, vault):
    text = render.render_note_context(
        nc.gather(conn, vault, [1, 1, 2, 6], max_response_chars=100))
    assert "duplicate id" in text
    assert "budget ran out" in text


def test_rendered_output_lists_every_occurrence(conn, vault):
    text = render.render_note_context(nc.gather(conn, vault, [3]))
    assert "occurrence 1" in text and "occurrence 2" in text
    assert "none of them chosen over the others" in text


def test_render_read_note_paginates(conn, vault):
    source = se.load_note(vault, "chapters/big.md")
    text = render.render_read_note(se.read_note(source, offset=0, limit=200))
    assert "next page: offset 200" in text
    tail = render.render_read_note(se.read_note(source, limit=10 ** 6))
    assert "next page" not in tail
