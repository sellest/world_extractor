import pytest

from extraction_pipeline import validation as v
from extraction_pipeline.validation import normalize_whitespace, verify_quotes


def test_normalize_handles_smart_quotes():
    source = "He said “the dragon sleeps” that night."
    quote = "the dragon sleeps"
    assert normalize_whitespace(quote) in normalize_whitespace(source)


def test_normalize_handles_em_dash():
    source = "The baron—once a hero—turned traitor."
    quote = "once a hero-turned traitor"
    assert normalize_whitespace(quote) in normalize_whitespace(source)


def test_normalize_handles_non_breaking_space():
    source = "Chapter Twelve begins here."
    quote = "Chapter Twelve begins"
    assert normalize_whitespace(quote) in normalize_whitespace(source)


def test_normalize_handles_quote_spanning_a_line_break():
    source = "The baron said the\ntreaty was broken."
    quote = "the treaty was broken"
    assert normalize_whitespace(quote) in normalize_whitespace(source)


def test_verify_quotes_rejects_fabricated_quote():
    entities = [{"name": "Baron Vex", "facts": ["words never in the text"]}]
    kept, rejected, checks, matches = verify_quotes(entities, "Baron Vex smiled warmly at the crowd.")
    assert checks == 1
    assert matches == 0
    assert len(rejected) == 1
    assert rejected[0]["reason"] == "quote_not_found"
    assert kept[0]["facts"] == []  # rejected fact stripped, not silently dropped from the record


def test_verify_quotes_keeps_valid_quote():
    entities = [{"name": "Baron Vex", "facts": ["Baron Vex smiled warmly"]}]
    kept, rejected, checks, matches = verify_quotes(entities, "Baron Vex smiled warmly at the crowd.")
    assert checks == 1
    assert matches == 1
    assert rejected == []
    assert len(kept[0]["facts"]) == 1


def test_verify_quotes_keep_unverified_marks_instead_of_stripping():
    entities = [{
        "name": "Baron Vex",
        "facts": ["Baron Vex smiled warmly", "words never in the text"],
    }]
    kept, rejected, checks, matches = verify_quotes(
        entities, "Baron Vex smiled warmly at the crowd.", keep_unverified=True,
    )
    assert checks == 2
    assert matches == 1
    assert rejected == []  # facts carry their own status now, not duplicated into rejected
    # Asserted field by field, not as exact dicts: this test is about
    # retention and verification status, and a fact record is a growing
    # shape — adding `position` to it broke this test once already.
    assert [f["quote"] for f in kept[0]["facts"]] == [
        "Baron Vex smiled warmly", "words never in the text",
    ]
    assert [f["verified"] for f in kept[0]["facts"]] == [True, False]


def test_verify_quotes_records_where_in_the_chunk_each_quote_was_found():
    # Everything extracted from one note shares an episode_order, so this
    # offset is the only thing that says what was written first.
    source = "Mira drew her blade. Later, Baron Vex fled the hall."
    entities = [{"name": "X", "facts": ["Baron Vex fled the hall", "Mira drew her blade"]}]

    kept, _, _, _ = verify_quotes(entities, source, keep_unverified=True)

    positions = [f["position"] for f in kept[0]["facts"]]
    assert positions == [source.index("Baron Vex"), source.index("Mira")]
    assert sorted(positions) == [positions[1], positions[0]]  # written order != model order


def test_an_unverified_quote_carries_no_position():
    entities = [{"name": "X", "facts": ["nowhere in the text"]}]
    kept, _, _, _ = verify_quotes(entities, "Mira drew her blade.", keep_unverified=True)
    assert kept[0]["facts"] == [{"quote": "nowhere in the text", "verified": False}]


def test_position_survives_normalization_differences():
    # Blank lines and doubled spaces collapse during normalization, so
    # the offset is into the normalized chunk — ordered correctly
    # relative to everything else, but not a position in the file.
    source = "First line.\n\n\nMira said  it   plainly."
    entities = [{"name": "X", "facts": ["Mira said it plainly"]}]

    kept, _, _, matches = verify_quotes(entities, source, keep_unverified=True)

    assert matches == 1
    position = kept[0]["facts"][0]["position"]
    assert 0 < position < source.index("Mira")  # normalization shortened the gap


def test_positions_are_counted_once_per_quote():
    # locate() drives both the verdict and the offset; counting a quote
    # twice would quietly corrupt the run's quote-match rate.
    entities = [{"name": "X", "facts": ["Mira drew her blade", "not here"]}]
    _, _, checks, matches = verify_quotes(entities, "Mira drew her blade.", keep_unverified=True)
    assert (checks, matches) == (2, 1)


def test_verify_quotes_keep_unverified_marks_top_level_quote_too():
    entities = [{
        "summary": "The baron arrives",
        "facts": [],
        "quote": "words never in the text",
    }]
    kept, rejected, checks, matches = verify_quotes(
        entities, "Baron Vex smiled warmly at the crowd.", keep_unverified=True,
    )
    assert checks == 1
    assert matches == 0
    assert rejected == []
    assert kept[0]["quote"] == {"quote": "words never in the text", "verified": False}


def test_verify_quotes_tolerates_truncation_with_swapped_punctuation():
    # The model quotes a clause that actually continues with a comma in
    # the source, but ends its quote with a period instead — a real
    # character-level difference, not whitespace, that should still count
    # as a valid (if trimmed) quote rather than a fabrication.
    source = "He fortified the eastern wall, using the last of the timber."
    quote = "He fortified the eastern wall."
    entities = [{"name": "Baron Vex", "facts": [quote]}]
    kept, rejected, checks, matches = verify_quotes(entities, source)
    assert matches == 1
    assert rejected == []


def test_verify_quotes_tolerates_ellipsis_truncation():
    source = "Aldric and Mira believe the eggs could be used as leverage."
    quote = "Aldric and Mira believe..."
    entities = [{"name": "Aldric", "facts": [quote]}]
    kept, rejected, checks, matches = verify_quotes(entities, source)
    assert matches == 1
    assert rejected == []


def test_verify_quotes_still_rejects_a_genuinely_fabricated_ending():
    # Swapping trailing punctuation is tolerated; inventing new words at
    # the cut point is not.
    source = "He fortified the eastern wall, using the last of the timber."
    quote = "He fortified the eastern wall single-handedly."
    entities = [{"name": "Baron Vex", "facts": [quote]}]
    kept, rejected, checks, matches = verify_quotes(entities, source)
    assert matches == 0
    assert len(rejected) == 1


def test_verify_quotes_handles_smart_quotes_end_to_end():
    entities = [{"name": "Baron Vex", "facts": ["the dragon sleeps"]}]
    source = "He said “the dragon sleeps” that night."
    kept, rejected, checks, matches = verify_quotes(entities, source)
    assert matches == 1
    assert rejected == []


def test_normalize_handles_markdown_escaped_hyphen():
    source = r"встретились с губернатором Гринеста \- Торбо Найтхиллом"
    quote = "встретились с губернатором Гринеста - Торбо Найтхиллом"
    assert normalize_whitespace(quote) in normalize_whitespace(source)


def test_verify_quotes_ignores_case_at_quote_boundary():
    # The model commonly re-capitalizes the first word when a quote
    # starts mid-sentence (or, as here, lowercases a word that was
    # sentence-initial in the source) — cosmetic, not a fabrication.
    source = "Герои добрались до Гринеста после заката солнца, но..."
    quote = "добрались до Гринеста после заката солнца"
    entities = [{"summary": "arrival", "facts": [quote]}]
    kept, rejected, checks, matches = verify_quotes(entities, source)
    assert matches == 1
    assert rejected == []


def test_verify_quotes_still_rejects_mid_quote_ellipsis_splicing():
    # Tolerating a TRAILING "..." (already covered elsewhere) must not be
    # confused with tolerating one stitching two non-adjacent spans
    # together — that's fabricating contiguity, not just truncating.
    source = "Полудракон, переполняемый уверенностью в своем превосходстве, представился Лангдедросой и вызвал бойца."
    quote = "Полудракон... представился Лангдедросой и вызвал бойца"
    entities = [{"name": "Лангдедроса", "facts": [quote]}]
    kept, rejected, checks, matches = verify_quotes(entities, source)
    assert matches == 0
    assert len(rejected) == 1


def test_verify_quotes_handles_flat_relationship_entity_via_top_level_quote():
    # The standalone `relationships` schema has no nested list — each
    # entity IS a {from, to, nature, quote} record, verified via the
    # generic top-level `quote` path.
    entities = [{"from": "Baron Vex", "to": "Mira", "nature": "ally", "quote": "words never in the text"}]
    kept, rejected, checks, matches = verify_quotes(entities, "Baron Vex smiled warmly at the crowd.")
    assert checks == 1
    assert matches == 0
    assert len(rejected) == 1
    assert rejected[0]["entity_name"] == "Baron Vex -> Mira"


# ---------------- note scaffolding is not a fact ----------------
# Every chunk is prefixed with the note's title and frontmatter so the
# model knows what it's reading (chunking._build_preamble), so some of it
# comes back quoted as fact. These two rules drop that in code, where the
# judgement is exact and costs no tokens.

CHUNK_PREAMBLE = "# 8. На болотах\n\nFrontmatter:\nparent: [[chapters/03. Болота]]\ntags: место\n\n---\n\n"
CHUNK_BODY = "Отряд вышел к трясине на рассвете. Резмир ждала их у переправы."
CHUNK = CHUNK_PREAMBLE + CHUNK_BODY


def _facts(*quotes):
    return [{"name": "Резмир", "facts": list(quotes)}]


def test_a_quote_taken_from_the_notes_frontmatter_is_rejected():
    kept, rejected, _, _ = v.verify_quotes(
        _facts("parent: [[chapters/03. Болота]]", "Резмир ждала их у переправы"),
        CHUNK, keep_unverified=True, preamble_chars=len(CHUNK_PREAMBLE),
    )
    assert [f["quote"] for f in kept[0]["facts"]] == ["Резмир ждала их у переправы"]
    assert rejected[0]["reason"] == "quote_from_note_metadata"


def test_the_same_quote_is_kept_when_it_really_is_in_the_body():
    # Nothing is rejected for looking like metadata — only for BEING in it.
    body_only = CHUNK_BODY + " parent: [[chapters/03. Болота]]"
    kept, rejected, _, _ = v.verify_quotes(
        _facts("parent: [[chapters/03. Болота]]"), body_only, keep_unverified=True, preamble_chars=0,
    )
    assert len(kept[0]["facts"]) == 1 and not rejected


@pytest.mark.parametrize("quote", [
    "# 4. Иллюзионист",                                  # a heading alone
    "[[characters/Персонажи культа/Резмир]]",            # a link alone
    "chapters/03. Элланиатский Разлом/01. Последствия.md",  # a path alone
])
def test_a_quote_that_is_only_scaffolding_is_rejected(quote):
    kept, rejected, _, _ = v.verify_quotes(_facts(quote), quote, keep_unverified=True)
    assert kept[0]["facts"] == []
    assert rejected[0]["reason"] == "metadata_quote"


@pytest.mark.parametrize("quote", [
    "[[characters/Персонажи культа/Резмир]] убедила близнецов помочь культу",  # link + real sentence
    "Ему два года: он не разучился — он и не успел толком выучить",           # prose with a colon
    "Реакция: Шок и оборонительная поддержка",                                 # a structured line that IS content
])
def test_a_sentence_that_merely_contains_a_link_or_colon_is_kept(quote):
    kept, rejected, _, _ = v.verify_quotes(_facts(quote), quote, keep_unverified=True)
    assert len(kept[0]["facts"]) == 1
    assert not rejected


def test_an_entity_whose_only_evidence_is_a_heading_is_dropped():
    # events/threads/relationships carry one required `quote`: if that's a
    # heading, nothing is left to stand on.
    entities = [
        {"summary": "Бой на болотах", "quote": "# 8. На болотах"},
        {"summary": "Встреча у переправы", "quote": "Резмир ждала их у переправы"},
    ]
    kept, rejected, _, _ = v.verify_quotes(entities, CHUNK, keep_unverified=True,
                                           preamble_chars=len(CHUNK_PREAMBLE))
    assert [e["summary"] for e in kept] == ["Встреча у переправы"]
    assert rejected[0]["reason"] == "metadata_quote"


# --- reference-layer quote cap --------------------------------------------

def test_a_long_reference_quote_is_trimmed_to_a_sentence_boundary():
    source = ("The city sits at the mouth of the river. Its docks are the busiest on the "
              "coast. Trade flows north from here every season without fail.")
    entities = [{"name": "The city", "facts": [source]}]
    kept, rejected, _, _ = verify_quotes(entities, source, keep_unverified=True,
                                         max_quote_chars=60)
    quote = kept[0]["facts"][0]["quote"]
    assert len(quote) <= 60
    assert quote.endswith(".")          # cut on a sentence, not mid-word
    assert source.startswith(quote)     # still verbatim, so still verifiable
    assert kept[0]["facts"][0]["verified"] is True


def test_a_trimmed_quote_still_verifies_against_the_source():
    source = "x" * 40 + ". " + "y" * 200
    entities = [{"name": "N", "facts": [source]}]
    kept, _, checks, matches = verify_quotes(entities, source, keep_unverified=True,
                                             max_quote_chars=100)
    assert matches == checks  # the trimmed prefix is still found in the source


def test_a_short_quote_is_untouched_by_the_cap():
    source = "A short line about the city."
    kept, _, _, _ = verify_quotes([{"name": "N", "facts": [source]}], source,
                                  keep_unverified=True, max_quote_chars=300)
    assert kept[0]["facts"][0]["quote"] == source


def test_no_cap_means_no_trimming():
    source = "z" * 900
    kept, _, _, _ = verify_quotes([{"name": "N", "facts": [source]}], source,
                                  keep_unverified=True)
    assert kept[0]["facts"][0]["quote"] == source


def test_a_top_level_quote_is_capped_too():
    source = "The first sentence here. " + "w" * 400
    entities = [{"summary": "E", "quote": source}]
    kept, _, _, _ = verify_quotes(entities, source, keep_unverified=True, max_quote_chars=80)
    assert len(kept[0]["quote"]["quote"]) <= 80
