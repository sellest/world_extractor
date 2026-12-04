"""Item 1 of assignments/note-context-requirements.md."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from extraction_pipeline.validation import normalize_whitespace
from world_index import source_extraction as se


def write(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def load(tmp_path: Path, name: str, text: str) -> se.NoteSource:
    write(tmp_path, name, text)
    return se.load_note(tmp_path, name)


# --- R1.1 path resolution ---------------------------------------------------

def test_missing_note_raises_typed_error_carrying_the_path(tmp_path):
    with pytest.raises(se.SourceError) as excinfo:
        se.load_note(tmp_path, "chapters/gone.md")
    assert excinfo.value.code == se.NOTE_NOT_FOUND
    assert excinfo.value.path == "chapters/gone.md"


def test_a_directory_is_not_found_rather_than_read(tmp_path):
    (tmp_path / "folder.md").mkdir()
    with pytest.raises(se.SourceError) as excinfo:
        se.load_note(tmp_path, "folder.md")
    assert excinfo.value.code == se.NOTE_NOT_FOUND


def test_undecodable_note_is_unreadable_with_the_os_message(tmp_path):
    (tmp_path / "bad.md").write_bytes(b"\xff\xfe\x00 not utf-8 \xc3\x28")
    with pytest.raises(se.SourceError) as excinfo:
        se.load_note(tmp_path, "bad.md")
    assert excinfo.value.code == se.NOTE_UNREADABLE
    assert excinfo.value.detail


def test_backslash_separated_note_path_resolves(tmp_path):
    write(tmp_path, "chapters/note.md", "# T\n\nbody text here")
    assert se.load_note(tmp_path, "chapters\\note.md").body.endswith("body text here")


@pytest.mark.parametrize("absolute", [False, True])
def test_note_reading_cannot_escape_the_vault(tmp_path, absolute):
    vault = tmp_path / "vault"
    vault.mkdir()
    outside = write(tmp_path, "outside.md", "private content")
    path = str(outside) if absolute else "../outside.md"
    with pytest.raises(se.SourceError) as error:
        se.load_note(vault, path)
    assert error.value.code == se.NOTE_OUTSIDE_VAULT
    assert "private content" not in str(error.value)


def test_symlink_cannot_escape_the_vault(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    outside = write(tmp_path, "outside.md", "private content")
    try:
        (vault / "linked.md").symlink_to(outside)
    except OSError as error:
        pytest.skip(f"Symlinks unavailable: {error}")
    with pytest.raises(se.SourceError) as error:
        se.load_note(vault, "linked.md")
    assert error.value.code == se.NOTE_OUTSIDE_VAULT


# --- R1.2 frontmatter ------------------------------------------------------

def test_unknown_frontmatter_keys_pass_through_verbatim(tmp_path):
    source = load(tmp_path, "n.md", "---\nstatus: plan\nnot_a_known_key: 7\n---\n\nbody")
    assert source.frontmatter == {"status": "plan", "not_a_known_key": 7}
    assert source.frontmatter_error is None


def test_malformed_yaml_reports_the_error_and_still_returns_the_body(tmp_path):
    source = load(tmp_path, "n.md", "---\nbroken: [unclosed\n---\n\nreal body\n")
    assert source.frontmatter == {}
    assert source.frontmatter_error
    assert "real body" in source.body


def test_frontmatter_is_excluded_from_the_body(tmp_path):
    source = load(tmp_path, "n.md", "---\nsecret: metadata\n---\n\n# Heading\n\nbody\n")
    assert "secret" not in source.body
    assert se.find_quote(source, "secret: metadata") == []


def test_malformed_frontmatter_is_still_excluded_from_the_body(tmp_path):
    # The divergence from extraction_pipeline.discovery, which keeps it: a
    # metadata line returned as note content is the confusion being fixed.
    source = load(tmp_path, "n.md", "---\nbroken: [unclosed\n---\n\nreal body\n")
    assert "unclosed" not in source.body


def test_a_note_opening_with_a_horizontal_rule_is_not_frontmatter(tmp_path):
    source = load(tmp_path, "n.md", "---\n\nJust prose after a rule.\n")
    assert source.frontmatter == {}
    assert "Just prose after a rule." in source.body


def test_frontmatter_that_is_not_a_mapping_is_reported(tmp_path):
    source = load(tmp_path, "n.md", "---\n- one\n- two\n---\n\nbody\n")
    assert source.frontmatter == {}
    assert source.frontmatter_error == "frontmatter is not a mapping"


# --- R1.3 heading path -----------------------------------------------------

HEADED = (
    "intro before any heading\n"
    "\n"
    "# Освобождая Штормрек\n"
    "\n"
    "lead paragraph\n"
    "\n"
    "## Потенциальные сценарии\n"
    "\n"
    "### Финал\n"
    "\n"
    "Каладвен сражается с Шаррутом и побеждает его.\n"
    "\n"
    "## Последствия\n"
    "\n"
    "aftermath text\n"
)


def test_heading_path_nests_and_replaces_the_tail(tmp_path):
    source = load(tmp_path, "n.md", HEADED)
    at = source.body.index("Каладвен сражается")
    assert se.heading_path_at(source, at) == [
        "Освобождая Штормрек", "Потенциальные сценарии", "Финал",
    ]


def test_a_shallower_heading_replaces_the_deeper_tail(tmp_path):
    source = load(tmp_path, "n.md", HEADED)
    at = source.body.index("aftermath text")
    assert se.heading_path_at(source, at) == ["Освобождая Штормрек", "Последствия"]


def test_text_before_the_first_heading_has_an_empty_path(tmp_path):
    source = load(tmp_path, "n.md", HEADED)
    assert se.heading_path_at(source, source.body.index("intro")) == []


def test_heading_text_is_stripped_of_hashes_and_whitespace(tmp_path):
    source = load(tmp_path, "n.md", "##   Spaced Out   \n\nbody\n")
    assert se.heading_path_at(source, source.body.index("body")) == ["Spaced Out"]


def test_hash_without_a_space_is_not_a_heading(tmp_path):
    source = load(tmp_path, "n.md", "#NotAHeading\n\nbody\n")
    assert se.heading_path_at(source, source.body.index("body")) == []


# --- bold separators -------------------------------------------------------

def _filler(tag: str, n: int = 12) -> str:
    """Enough text that a bold-delimited section is worth returning as a
    section — below half a window it widens into one by design."""
    return "\n\n".join(f"{tag} {i}: строка с достаточным количеством текста для объёма." for i in range(n))


BOLD_NOTE = (
    "# Зулькират\n"
    "\n"
    "## Chapter content\n"
    "\n"
    "**Событие 1: Лаборатория**\n"
    "\n"
    "Каладвен обнаруживает признаки того, что кристаллы используются.\n"
    "\n"
    + _filler("Лаборатория")
    + "\n"
    "\n"
    "**Событие 3: Раскрытие плана**\n"
    "\n"
    "Финальная схватка происходит возле Лунного Колодца.\n"
    "\n"
    + _filler("Раскрытие")
    + "\n"
)


def test_an_all_bold_line_is_a_boundary_and_a_label(tmp_path):
    source = load(tmp_path, "n.md", BOLD_NOTE)
    result = se.context_for(source, "Финальная схватка происходит возле Лунного Колодца")
    assert result["heading_path"] == [
        "Зулькират", "Chapter content", "**Событие 3: Раскрытие плана**",
    ]
    # the section is bounded by its own bold line, not by '## Chapter content'
    assert "Событие 1" not in result["regions"][0].text
    assert "Лунного Колодца" in result["regions"][0].text


def test_a_bold_separator_keeps_its_asterisks_so_it_is_distinguishable(tmp_path):
    source = load(tmp_path, "n.md", BOLD_NOTE)
    path = se.context_for(source, "Финальная схватка")["heading_path"]
    assert path[1] == "Chapter content"  # a real heading: bare
    assert path[2].startswith("**") and path[2].endswith("**")  # a bold line: marked


def test_a_later_heading_closes_a_bold_separator(tmp_path):
    body = BOLD_NOTE + "\n## Последствия\n\nГород празднует победу и восстанавливается.\n"
    source = load(tmp_path, "n.md", body)
    assert se.heading_path_at(source, source.body.index("Город празднует")) == [
        "Зулькират", "Последствия",
    ]


def test_an_inline_bold_label_is_not_a_separator(tmp_path):
    """`**Личность:** Рорик - опытный наемник…` — 597 such lines in the vault.
    They are labelled fields mid-paragraph, and cutting on them would shred
    every character sheet in the corpus."""
    body = ("# Рорик\n\n## Chapter content\n\n"
            "**Личность:** Рорик - опытный наемник, ценящий силу и мастерство в бою.\n"
            "**Биография:** Бывший солдат, ставший наемником, уважает лидерские качества.\n")
    source = load(tmp_path, "n.md", body)
    assert [h.text for h in source.headings if h.bold] == []
    result = se.context_for(source, "Рорик - опытный наемник")
    assert "Биография" in result["regions"][0].text  # one section, not two


def test_an_all_italic_line_is_not_a_separator(tmp_path):
    """549 such lines: whole narrative paragraphs set in italics."""
    body = ("# Сцена\n\n## Chapter content\n\n"
            "*Только что она стояла с ним лицом к лицу, так близко, что лишить его жизни было легко.*\n")
    source = load(tmp_path, "n.md", body)
    assert [h.text for h in source.headings if h.bold] == []


def test_two_bold_spans_on_one_line_are_not_a_separator(tmp_path):
    source = load(tmp_path, "n.md", "# H\n\n**Йорван** и **Линда** ушли\n")
    assert [h.text for h in source.headings if h.bold] == []


def test_a_bold_line_in_a_list_item_is_not_a_separator(tmp_path):
    source = load(tmp_path, "n.md", "# H\n\n- **Вариант 1: Уничтожить Колодец**\n- **Вариант 2: Запечатать**\n")
    assert [h.text for h in source.headings if h.bold] == []


def test_a_thin_bold_section_keeps_its_label_but_widens_its_text(tmp_path):
    # The next bold line is what makes the block thin: a section runs to the
    # following separator, so a short block trailed by prose is not thin.
    body = ("# H\n\n## Chapter content\n\n" + _filler("Раньше")
            + "\n\n**Йорван**\n\nОн мёртв.\n\n**Далее**\n\n" + _filler("Позже"))
    source = load(tmp_path, "n.md", body)
    result = se.context_for(source, "Он мёртв", window_chars=600)
    assert result["mode"] == "window"  # two words is not enough text
    assert result["heading_path"][-1] == "**Йорван**"  # but the label survives
    assert len(result["regions"][0].text) > len("Он мёртв.")


def test_a_short_hash_section_is_still_returned_as_a_section(tmp_path):
    """Only bold-delimited blocks widen. A '#' section is the author's own
    top-level unit and is returned however short."""
    source = load(tmp_path, "n.md", "# H\n\n## Кратко\n\nДва слова.\n\n## Далее\n\nЕщё текст.\n")
    result = se.context_for(source, "Два слова")
    assert result["mode"] == "section"
    assert result["regions"][0].text.strip() == "Два слова."


# --- normalize_with_map ----------------------------------------------------

@pytest.mark.parametrize("text", [
    "plain text",
    "  leading and trailing  ",
    "line one\nline two\n\nline three",
    "smart “quotes” and — dashes – here",
    "escaped \\- dash and \\. dot",
    "non breaking space",
    "tabs\tand\r\nwindows breaks",
    "",
    "   ",
    "\\",
    "trailing backslash \\",
    "Каладвен сражается",
])
def test_normalize_with_map_agrees_with_normalize_whitespace(text):
    """The guard against drift: if this fails, normalize_with_map must be
    re-synced with validation.normalize_whitespace, not the test relaxed."""
    normalized, index_map = se.normalize_with_map(text)
    assert normalized == normalize_whitespace(text)
    assert len(index_map) == len(normalized)


def test_index_map_points_at_real_offsets_in_the_raw_text():
    raw = "a\n\n  b\tc  — d"
    normalized, index_map = se.normalize_with_map(raw)
    for i, offset in enumerate(index_map):
        assert 0 <= offset < len(raw)
        if normalized[i] != " ":  # a collapsed run maps to the run's start
            assert raw[offset].translate(se.SMART_QUOTES) == normalized[i]


# --- R1.4 quote anchoring --------------------------------------------------

def test_quote_is_found_across_a_line_break(tmp_path):
    source = load(tmp_path, "n.md", "# H\n\nОна ударила его\nэфесом меча в подбородок.\n")
    spans = se.find_quote(source, "Она ударила его эфесом меча")
    assert len(spans) == 1
    start, end = spans[0]
    assert source.body[start:end].startswith("Она ударила")
    assert source.body[start:end].endswith("меча")


def test_quote_matching_is_case_insensitive_like_the_indexer(tmp_path):
    # The extractor re-capitalises a mid-sentence opening routinely; the
    # index verified those quotes, so anchoring must find them too.
    source = load(tmp_path, "n.md", "# H\n\n...и она ударила его эфесом.\n")
    assert se.find_quote(source, "И она ударила его эфесом")


def test_quote_with_tidied_trailing_punctuation_still_anchors(tmp_path):
    source = load(tmp_path, "n.md", "# H\n\nОна ударила его, используя эфес.\n")
    assert se.find_quote(source, "Она ударила его.")


def test_absent_quote_is_not_found_rather_than_relocated(tmp_path):
    source = load(tmp_path, "n.md", "# H\n\nОна ударила его эфесом меча.\n")
    assert se.find_quote(source, "Он ударил её ножом в спину") == []


def test_every_occurrence_is_returned(tmp_path):
    body = "# A\n\nтот же текст здесь\n\n## B\n\nтот же текст здесь\n"
    source = load(tmp_path, "n.md", body)
    assert len(se.find_quote(source, "тот же текст здесь")) == 2


def test_empty_quote_anchors_nothing(tmp_path):
    source = load(tmp_path, "n.md", "# H\n\nbody\n")
    assert se.find_quote(source, "   ") == []


# --- R1.5 section boundaries ----------------------------------------------

def test_section_runs_from_after_its_heading_to_the_next_peer(tmp_path):
    source = load(tmp_path, "n.md", HEADED)
    result = se.context_for(source, "Каладвен сражается с Шаррутом и побеждает его")
    assert result["mode"] == "section"
    region = result["regions"][0]
    # "### Финал" to "## Последствия": the quote's own section, nothing past it
    assert "Каладвен сражается" in region.text
    assert "Последствия" not in region.text
    assert "Потенциальные сценарии" not in region.text


def test_section_before_the_first_heading_stops_at_that_heading(tmp_path):
    source = load(tmp_path, "n.md", HEADED)
    result = se.context_for(source, "intro before any heading")
    region = result["regions"][0]
    assert region.text.strip() == "intro before any heading"
    assert region.heading_path == []


def test_quote_span_locates_the_quote_inside_the_returned_text(tmp_path):
    source = load(tmp_path, "n.md", HEADED)
    result = se.context_for(source, "Каладвен сражается с Шаррутом")
    region = result["regions"][0]
    lo, hi = region.quote_span
    assert region.text[lo:hi] == "Каладвен сражается с Шаррутом"


def test_heading_path_is_reported_for_the_planning_note(tmp_path):
    """Acceptance criterion 1, in miniature: the planning nature of the note
    is visible without reading the body."""
    source = load(tmp_path, "n.md", HEADED)
    result = se.context_for(source, "Каладвен сражается с Шаррутом")
    assert "Потенциальные сценарии" in result["heading_path"]


# --- R1.6 fallback window -------------------------------------------------

def test_a_note_with_no_headings_falls_back_to_a_window(tmp_path):
    prose = "\n\n".join(f"Абзац номер {i} с некоторым текстом." for i in range(200))
    prose += "\n\nИллиндра ударила Каладвен ножом в спину.\n\n" + prose
    source = load(tmp_path, "journal.md", prose)
    result = se.context_for(source, "Иллиндра ударила Каладвен ножом в спину")
    assert result["mode"] == "window"
    assert len(result["regions"][0].text) < len(source.body)
    assert "Иллиндра ударила" in result["regions"][0].text


def test_an_oversized_section_falls_back_to_a_window(tmp_path):
    filler = "\n\n".join(f"строка {i}" for i in range(500))
    source = load(tmp_path, "n.md", f"# H\n\n{filler}\n\nнужная цитата здесь\n")
    result = se.context_for(source, "нужная цитата здесь", max_section_chars=100)
    assert result["mode"] == "window"
    assert "нужная цитата здесь" in result["regions"][0].text


def test_window_scope_is_honoured_even_when_a_section_would_fit(tmp_path):
    source = load(tmp_path, "n.md", HEADED)
    result = se.context_for(source, "Каладвен сражается с Шаррутом", scope="window")
    assert result["mode"] == "window"


def test_window_snaps_outward_to_paragraph_breaks(tmp_path):
    body = "\n\n".join(["абзац " + "x" * 110 for _ in range(10)] + ["цитата тут"])
    source = load(tmp_path, "n.md", body)
    result = se.context_for(source, "цитата тут", window_chars=400)
    text = result["regions"][0].text
    assert "цитата тут" in text
    # snapped to a paragraph edge, so it does not begin mid-word
    assert text.startswith("абзац")


def test_the_outward_snap_is_capped_at_one_window_a_side(tmp_path):
    """A paragraph much longer than the window must not drag itself in whole —
    that is the failure windowing exists to prevent."""
    body = "первый абзац\n\n" + "щ" * 20_000 + " цитата тут " + "щ" * 20_000
    source = load(tmp_path, "n.md", body)
    result = se.context_for(source, "цитата тут", window_chars=400)
    assert len(result["regions"][0].text) <= 3 * 400


def test_unfound_quote_returns_a_window_and_says_the_anchor_is_unknown(tmp_path):
    source = load(tmp_path, "n.md", HEADED)
    result = se.context_for(source, "это предложение было отредактировано после индексации")
    assert result["quote_found"] is False
    assert result["match_count"] == 0
    assert result["mode"] == "window"
    assert result["anchor"] == se.ANCHOR_NONE
    assert result["regions"][0].text  # never empty: empty means "says nothing"
    assert result["regions"][0].quote_span is None


def test_a_found_quote_says_the_anchor_is_the_quote(tmp_path):
    source = load(tmp_path, "n.md", HEADED)
    result = se.context_for(source, "aftermath text")
    assert result["anchor"] == se.ANCHOR_QUOTE


def test_multiple_matches_return_one_region_each(tmp_path):
    body = "# A\n\nтот же текст\n\n## B\n\nтот же текст\n"
    source = load(tmp_path, "n.md", body)
    result = se.context_for(source, "тот же текст")
    assert result["match_count"] == 2
    assert [r.heading_path for r in result["regions"]] == [["A"], ["A", "B"]]
    for region in result["regions"]:
        lo, hi = region.quote_span
        assert region.text[lo:hi] == "тот же текст"


# --- R1.7 read-only -------------------------------------------------------

def test_nothing_is_written_to_the_vault(tmp_path):
    write(tmp_path, "n.md", HEADED)
    before = {p: p.stat().st_mtime_ns for p in tmp_path.rglob("*")}
    source = se.load_note(tmp_path, "n.md")
    se.context_for(source, "Каладвен сражается с Шаррутом")
    se.read_note(source)
    after = {p: p.stat().st_mtime_ns for p in tmp_path.rglob("*")}
    assert before == after


# --- caching --------------------------------------------------------------

def test_an_edit_invalidates_the_cached_parse(tmp_path):
    path = write(tmp_path, "n.md", "# H\n\nfirst version\n")
    assert "first version" in se.load_note(tmp_path, "n.md").body
    import os
    stat = path.stat()
    path.write_text("# H\n\nsecond version\n", encoding="utf-8")
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 10_000_000))
    assert "second version" in se.load_note(tmp_path, "n.md").body


# --- R3.1 read_note -------------------------------------------------------

def test_read_note_pages_and_reports_the_total(tmp_path):
    source = load(tmp_path, "n.md", "---\na: 1\n---\n\n" + "x" * 500)
    first = se.read_note(source, offset=0, limit=100)
    assert first["returned_chars"] == 100
    assert first["total_chars"] == len(source.body)
    assert first["frontmatter"] == {"a": 1}
    second = se.read_note(source, offset=100, limit=100)
    assert second["text"] == source.body[100:200]


def test_read_note_past_the_end_returns_empty_not_an_error(tmp_path):
    source = load(tmp_path, "n.md", "# H\n\nshort\n")
    result = se.read_note(source, offset=10_000)
    assert result["text"] == ""
    assert result["returned_chars"] == 0
    assert result["offset"] == result["total_chars"]
