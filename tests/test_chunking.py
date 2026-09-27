from pathlib import Path

from extraction_pipeline.chunking import MIN_TAIL_FRACTION, chunk_note


def test_small_note_is_single_chunk():
    chunks = chunk_note("Title", {}, "Just a short paragraph.", budget_chars=10_000)
    assert len(chunks) == 1
    assert chunks[0].chunk_index == 0
    assert chunks[0].chunk_total == 1


def test_oversized_note_splits_on_top_level_headings():
    body = "# Intro\n\nIntro text.\n\n# Middle\n\n" + ("word " * 200) + "\n\n# End\n\nEnd text."
    chunks = chunk_note("Title", {}, body, budget_chars=200)
    assert len(chunks) > 1
    assert all(c.chunk_total == len(chunks) for c in chunks)
    assert [c.chunk_index for c in chunks] == list(range(len(chunks)))


def test_never_splits_a_paragraph_apart():
    para_a = "Sentence one. " * 20
    para_b = "Sentence two. " * 20
    body = f"# Heading\n\n{para_a}\n\n{para_b}"
    chunks = chunk_note("Title", {}, body, budget_chars=len(para_a) + 10)

    joined = "".join(c.text for c in chunks)
    assert para_a in joined
    assert para_b in joined
    # each paragraph appears whole in exactly one chunk, never fragmented
    assert sum(para_a in c.text for c in chunks) == 1
    assert sum(para_b in c.text for c in chunks) == 1


def test_title_and_frontmatter_prepended_to_every_chunk():
    body = "# Sect1\n\n" + ("x" * 300) + "\n\n# Sect2\n\n" + ("y" * 300)
    chunks = chunk_note("Fallback Title", {"tags": "a"}, body, budget_chars=150)
    assert len(chunks) > 1
    for c in chunks:
        assert "Frontmatter:" in c.text
        assert "tags: a" in c.text


def test_falls_back_to_min_heading_level_when_document_has_no_h1():
    body = "## First\n\n" + ("x" * 300) + "\n\n## Second\n\n" + ("y" * 300)
    chunks = chunk_note("Title", {}, body, budget_chars=150)
    assert len(chunks) > 1


def test_max_chunk_chars_tightens_the_budget():
    from extraction_pipeline.config import Settings
    s = Settings(vault_path=Path("v"), output_path=Path("o"))
    derived = s.chunk_budget_chars
    assert derived > 4000  # the context-derived budget, unchanged by default

    tightened = Settings(vault_path=Path("v"), output_path=Path("o"), max_chunk_chars=4000)
    assert tightened.chunk_budget_chars == 4000


def test_max_chunk_chars_never_loosens_past_what_the_context_fits():
    # A value above the context-derived budget would truncate the PROMPT,
    # which is worse than a long chunk — so it only ever tightens.
    from extraction_pipeline.config import Settings
    s = Settings(vault_path=Path("v"), output_path=Path("o"), max_chunk_chars=10_000_000)
    assert s.chunk_budget_chars == Settings(vault_path=Path("v"), output_path=Path("o")).chunk_budget_chars


def test_a_long_prose_note_splits_into_many_small_chunks():
    # The player journal case: one 60k-char document that used to go in whole.
    body = "\n\n".join(f"Параграф {i}. " + "слово " * 40 for i in range(300))
    chunks = chunk_note("journal", {}, body, 2500)
    assert len(chunks) > 30
    # Every chunk fits the budget except the last, which may absorb a short
    # remainder (MIN_TAIL_FRACTION) rather than leaving a context-free runt.
    assert all(len(c.text) <= 2500 + 200 for c in chunks[:-1])
    assert len(chunks[-1].text) <= 2500 * (1 + MIN_TAIL_FRACTION) + 200
    assert all(c.chunk_total == len(chunks) for c in chunks)
    # nothing is dropped
    assert sum(len(c.text) for c in chunks) >= len(body)


# ---------------- packing and the short tail ----------------

def _body(n_chars: int) -> str:
    """A body of roughly n_chars made of 400-char paragraphs."""
    para = "слово " * 66  # ~400 chars
    return "\n\n".join([para] * max(1, round(n_chars / len(para))))


def _sizes(body: str, budget: int) -> list[int]:
    return [len(c.text) - c.preamble_chars for c in chunk_note("t", {}, body, budget)]


def test_a_note_just_over_budget_is_not_split_into_a_runt():
    sizes = _sizes(_body(2700), 2500 + 200)  # +200 ~ preamble slack
    assert len(sizes) == 1


def test_a_note_well_over_budget_does_split():
    assert len(_sizes(_body(3600), 2500 + 200)) == 2


def test_the_last_chunk_absorbs_a_short_remainder():
    sizes = _sizes(_body(8000), 2500 + 200)
    assert len(sizes) == 3
    # ... and it's the biggest, not a fragment
    assert sizes[-1] >= sizes[0]
    assert min(sizes) > 2500 * 0.4


def test_many_short_heading_sections_are_packed_not_one_chunk_each():
    # The real regression: every top-level section used to become its own
    # call, so twenty short sections cost twenty calls.
    body = "\n\n".join(f"## Раздел {i}\n\nКороткий текст раздела {i}." for i in range(20))
    chunks = chunk_note("t", {}, body, 2500)
    assert len(chunks) <= 2


def test_packing_keeps_the_text_intact():
    body = _body(8000)
    rejoined = "".join(c.text[c.preamble_chars:] for c in chunk_note("t", {}, body, 2700))
    assert rejoined.replace("\n", "") == body.replace("\n", "")
