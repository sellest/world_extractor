"""Unit tests for the shared Markdown renderers. No DB — hand-built result
dicts shaped exactly like world_index.query returns."""
from world_index import render as r


def test_who_collapses_duplicates_before_limit_and_preserves_sources_and_layers():
    observations = [
        {"field": "role", "value": "лич", "layer": "canon", "note_path": "a.md"},
    ] * 8 + [
        {"field": "role", "value": "лич", "layer": "canon", "note_path": "b.md"},
        {"field": "role", "value": "главная угроза", "layer": "canon", "note_path": None},
        {"field": "role", "value": "лич", "layer": "account", "note_path": "journal.md"},
    ]
    result = {"found": True, "ambiguous": False, "entity": {"canonical_name": "X", "kind": "character"},
              "observations": observations, "fact_count": 1, "last_appearance": None}
    out = r.render_who(result, "X")
    assert out.count("- role:") == 3
    assert "- role: лич (canon) — [[a.md]], [[b.md]]" in out
    assert "- role: лич (account) — [[journal.md]]" in out
    assert "more role" not in out
    assert len(result["observations"]) == 11  # original query data stays intact


def test_facts_collapse_equal_quotes_but_positions_mode_preserves_occurrences():
    result = {"found": True, "ambiguous": False, "entity": {"canonical_name": "X"}, "truncated": False,
              "facts": [_fact("same", "a.md", id=1, chunk_index=0, position=1),
                        _fact("same", "a.md", id=2, chunk_index=0, position=2),
                        _fact("other", "b.md", id=3)]}
    out = r.render_facts(result, "X")
    assert out.count("[[a.md]]") == 1
    assert out.count('"same"') == 1
    assert out.count("Layer: canon") == 1
    assert "(canon)" not in out
    assert '## [[b.md]]\n- "other" #f3' in out
    assert "0:1" not in out
    positioned = r.render_facts(result, "X", positions=True)
    assert positioned.count('"same"') == 2


def test_mixed_layer_facts_share_source_but_keep_layer_tags():
    result = {"found": True, "ambiguous": False, "entity": {"canonical_name": "X"}, "truncated": False,
              "facts": [_fact("same", "a.md", id=1), {**_fact("same", "a.md", id=2), "layer": "account"}]}
    out = r.render_facts(result, "X")
    assert out.count("[[a.md]]") == 1
    assert '"same" (canon) #f1' in out
    assert '"same" (account) #f2' in out
    assert "Layer:" not in out


def test_grouped_fact_paging_counts_consumed_rows_not_headings(monkeypatch):
    monkeypatch.setattr(r, "TOKEN_BUDGET", 36)
    result = {"found": True, "ambiguous": False, "entity": {"canonical_name": "X"},
              "facts": [_fact("one", "a.md", id=1), _fact("one", "a.md", id=2),
                        _fact("two", "b.md", id=3), _fact("x" * 80, "c.md", id=4)],
              "truncated": True, "total": 10, "offset": 5}
    out = r.render_facts(result, "X")
    assert '"two" #f3' in out
    assert "[[c.md]]" not in out  # no source heading without its quote
    assert out.endswith("… showing 6-8 of 10 — next page: offset 8")


def test_render_who_full_card():
    result = {
        "found": True, "ambiguous": False,
        "entity": {"canonical_name": "Мира", "kind": "character"},
        "observations": [
            {"field": "role", "value": "торговка", "layer": "canon", "note_path": None},
        ],
        "fact_count": 3,
        "last_appearance": {"note_path": "chapters/02. Война/01. Битва.md", "episode_order": "02.01"},
    }
    out = r.render_who(result, "Мира")
    assert out.startswith("# Мира (character)")
    assert "- role: торговка" in out
    assert "Layer: canon" in out
    assert "Facts: 3" in out
    assert "Last appearance: [[chapters/02. Война/01. Битва.md]] (episode 02.01)" in out


def test_render_who_not_found_and_ambiguous():
    assert r.render_who({"found": False}, "Nobody") == "no matches"
    ambiguous = {"found": True, "ambiguous": True, "candidates": [
        {"canonical_name": "Каладвен", "kind": "character", "id": 22, "fact_count": 533,
         "last_appearance": {"note_path": "chapters/09. Пробуждение/Статус мира.md", "episode_order": "09"}},
        {"canonical_name": "Каладвен", "kind": "location", "id": 525, "fact_count": 14,
         "last_appearance": None},
    ]}
    out = r.render_who(ambiguous, "Каладвен")
    assert out.splitlines() == [
        'Multiple matches for "Каладвен":',
        "- Каладвен (character) [id 22] — 533 fact(s), last seen [[chapters/09. Пробуждение/Статус мира.md]]",
        "- Каладвен (location) [id 525] — 14 fact(s)",
    ]


def test_render_who_caps_observations_per_field():
    result = {
        "found": True, "ambiguous": False,
        "entity": {"canonical_name": "Многоликий", "kind": "character"},
        "observations": [
            {"field": "role", "value": f"роль {i}", "layer": "canon", "note_path": None}
            for i in range(20)
        ],
        "fact_count": 1, "last_appearance": None,
    }
    out = r.render_who(result, "Многоликий")
    assert out.count("- role:") == r.OBSERVATIONS_PER_FIELD
    assert f"… {20 - r.OBSERVATIONS_PER_FIELD} more role, use --json" in out
    assert "Facts: 1" in out  # trailer survives


def test_render_facts_line_format_and_quiet_mode():
    result = {
        "found": True, "ambiguous": False,
        "entity": {"canonical_name": "Каладвен"},
        "facts": [
            {"quote": "Капитан отряда", "note_path": "chapters/07. Тэй/01. Y.md",
             "chunk_index": 0, "layer": "canon", "episode_order": "07.01"},
        ],
        "truncated": False,
    }
    full = r.render_facts(result, "Каладвен")
    assert '## [[chapters/07. Тэй/01. Y.md]]\n- "Капитан отряда"' in full
    assert "Layer: canon" in full

    quiet = r.render_facts(result, "Каладвен", quiet=True)
    assert "Капитан отряда" not in quiet
    assert "## [[chapters/07. Тэй/01. Y.md]]" in quiet
    assert "Layer: canon" in quiet


def test_render_dedups_identical_lines_and_reports_the_total():
    fact = {"quote": "то же самое", "note_path": "chapters/01. X/01. Y.md",
            "chunk_index": 0, "layer": "canon", "episode_order": "01.01"}
    result = {
        "found": True, "ambiguous": False, "entity": {"canonical_name": "X"},
        "facts": [fact, dict(fact), dict(fact)],  # three identical rows
        "truncated": True, "total": 42,
    }
    out = r.render_facts(result, "X")
    assert out.count('- "то же самое"') == 1  # collapsed
    assert out.endswith("… showing 1-3 of 42 — next page: offset 3")


def test_render_search_empty_is_no_matches():
    assert r.render_search({"results": [], "truncated": False}, "ничего") == "no matches"


def test_render_search_annotates_partial_term_matches_only():
    result = {
        "query_terms": ["виктория", "вампир", "уотердип"],
        "results": [
            {"quote": "Виктория — вампир из Уотердипа", "note_path": "chapters/01. X/01. Y.md",
             "layer": "canon", "episode_order": "01.01", "canonical_name": "Виктория",
             "kind": "character", "matched": ["виктория", "вампир", "уотердип"]},
            {"quote": "Уотердип готовится к обороне", "note_path": "chapters/01. X/02. Y.md",
             "layer": "canon", "episode_order": "01.02", "canonical_name": "Совет",
             "kind": "event", "matched": ["уотердип"]},
        ],
        "truncated": False, "total": 2,
    }
    out = r.render_search(result, "виктория вампир уотердип")
    # full match: no annotation; partial match: shows which words hit
    assert "Виктория — вампир из Уотердипа\" — [[chapters/01. X/01. Y.md]] (canon)\n" in out + "\n"
    assert "⟨уотердип⟩" in out
    assert out.count("⟨") == 1


def test_render_related_arrow_direction():
    result = {
        "found": True, "ambiguous": False,
        "entity": {"canonical_name": "Мира"},
        "results": [
            {"other_name": "Каладвен", "nature": "знакомы", "direction": "from",
             "quote": "…", "note_path": "chapters/01. X/01. Y.md", "layer": "canon"},
            {"other_name": "Загадка", "nature": "raised_by", "direction": "to",
             "quote": "…", "note_path": "chapters/01. X/01. Y.md", "layer": "canon"},
        ],
        "truncated": False,
    }
    out = r.render_related(result, "Мира")
    assert "- знакомы -> Каладвен" in out
    assert "- raised_by <- Загадка" in out
    assert out.count("[[chapters/01. X/01. Y.md]]") == 1
    assert out.count("Layer: canon") == 1
    assert "(canon)" not in out


def _related_result(rows, **extra):
    return {"found": True, "ambiguous": False, "entity": {"canonical_name": "X"},
            "results": rows, "truncated": False, **extra}


def _relationship(note, layer="canon", other="Y", direction="from"):
    return {"other_name": other, "nature": "ally", "direction": direction,
            "quote": "evidence", "note_path": note, "layer": layer}


def test_related_groups_nonconsecutive_notes_and_separates_layers():
    rows = [_relationship("a.md"), _relationship("b.md"), _relationship("a.md"),
            _relationship("a.md", "account"), _relationship("a.md", other="Z", direction="to")]
    out = r.render_related(_related_result(rows), "X")
    assert out.count("[[a.md]]") == 1
    assert out.count("[[b.md]]") == 1
    assert out.count("- ally -> Y") == 2  # canon and account remain separate
    assert "## [[a.md]]\n### Layer: canon\n- ally -> Y — also [[b.md]]\n- ally <- Z\n### Layer: account\n- ally -> Y" in out
    assert "## [[b.md]]" not in out


def test_facts_duplicate_copied_note_retains_both_sources_and_paging():
    rows = [_fact("Валиндра призвала изверга.", "original.md", id=31900),
            _fact("Валиндра призвала изверга.", "split.md", id=31902),
            _fact("Валиндра призвала изверга!", "split.md", id=31903)]
    result = {"found": True, "ambiguous": False, "entity": {"canonical_name": "X"},
              "facts": rows, "truncated": True, "total": 5}
    out = r.render_facts(result, "X")
    assert out.count('"Валиндра призвала изверга."') == 1
    assert '"Валиндра призвала изверга!"' in out  # no fuzzy matching
    assert '#f31900 — also [[split.md]]' in out
    assert "[[original.md]]" in out and "#f31902" not in out
    assert out.endswith("… showing 1-3 of 5 — next page: offset 3")


def test_related_same_edge_with_different_evidence_is_not_a_full_duplicate():
    rows = [_relationship("a.md"), {**_relationship("b.md"), "quote": "different evidence"}]
    out = r.render_related(_related_result(rows), "X")
    assert out.count("- ally -> Y") == 2
    assert "## [[a.md]]" in out and "## [[b.md]]" in out


def _neighbor(id, name="Event", kind="event", quote="Валиндра призвала изверга.", layer="canon", **extra):
    return {"id": id, "canonical_name": name, "kind": kind, "quote": quote,
            "layer": layer, "note_path": "n.md", **extra}


def test_neighbors_collapses_sample_duplicate_and_prefers_target_id():
    result = {"found": True, "fact": _neighbor(31902), "note_path": "n.md", "total_in_note": 5,
              "before": [_neighbor(31900), _neighbor(10, name="Other", quote="other quote")],
              "after": [_neighbor(31904), _neighbor(11, name="Other", quote="other quote")]}
    out = r.render_neighbors(result)
    assert out.count('"Валиндра призвала изверга."') == 1
    assert "**>** Event (event)" in out and "#f31902" in out
    assert "#f31900" not in out and "#f31904" not in out
    assert out.count('"other quote"') == 1


def test_neighbors_keeps_different_entities_kinds_layers_and_positions():
    target = _neighbor(1, chunk_index=0, position=1)
    rows = [_neighbor(2, name="Other"), _neighbor(3, kind="character"),
            _neighbor(4, layer="account"), _neighbor(5, chunk_index=0, position=2)]
    result = {"found": True, "fact": target, "note_path": "n.md", "total_in_note": 5,
              "before": [], "after": rows}
    out = r.render_neighbors(result)
    assert out.count('"Валиндра призвала изверга."') == 4
    assert '(account) #f4' in out
    assert '(canon) #f1' in out
    assert r.render_neighbors(result, positions=True).count('"Валиндра призвала изверга."') == 5


def test_related_grouped_paging_tracks_raw_prefix_without_dangling_headings(monkeypatch):
    monkeypatch.setattr(r, "TOKEN_BUDGET", 32)
    rows = [_relationship("a.md"), _relationship("b.md"), _relationship("a.md"),
            _relationship("c.md", other="Z" * 120)]
    out = r.render_related(_related_result(rows, truncated=True, total=12, offset=5), "X")
    assert "[[a.md]]" in out and "[[b.md]]" in out
    assert "[[c.md]]" not in out
    assert out.endswith("… showing 6-8 of 12 — next page: offset 8")


def test_related_empty_and_ambiguous_still_use_shared_resolution():
    assert r.render_related(_related_result([]), "X") == "no matches"
    assert r.render_related({"found": False}, "X") == "no matches"
    ambiguous = {"found": True, "ambiguous": True, "candidates": [
        {"canonical_name": "X", "kind": "character", "id": 1, "fact_count": 2, "last_appearance": None}]}
    assert r.render_related(ambiguous, "X").startswith('Multiple matches for "X":')


def test_render_list_shows_id_and_fact_count():
    result = {
        "results": [
            {"id": 4, "canonical_name": "Мира", "kind": "character", "fact_count": 0},
            {"id": 22, "canonical_name": "Каладвен", "kind": "character", "fact_count": 533},
        ],
        "truncated": False, "total": 2,
    }
    out = r.render_list(result)
    assert out.splitlines() == [
        "# Entities", "",
        "- Мира (character) [id 4] — 0 fact(s)",
        "- Каладвен (character) [id 22] — 533 fact(s)",
    ]


def test_render_list_titles_with_the_kind_filter():
    result = {"results": [{"id": 1, "canonical_name": "X", "kind": "event", "fact_count": 1}],
              "truncated": False, "total": 1}
    out = r.render_list(result, kind="event")
    assert out.startswith("# Entities (event)")


def test_render_list_empty_is_no_matches():
    assert r.render_list({"results": [], "truncated": False}) == "no matches"


def test_render_threads_and_timeline_and_where_and_unexecuted_empty():
    assert r.render_threads({"results": [], "truncated": False}) == "no matches"
    assert r.render_timeline({"found": True, "ambiguous": False, "results": [], "truncated": False}) == "no matches"
    assert r.render_where({"found": True, "ambiguous": False, "notes": [], "truncated": False}, "X") == "no matches"
    assert r.render_unexecuted({"found": True, "ambiguous": False, "results": [], "truncated": False}) == "no matches"


# ---------------- position keys in citations ----------------

def _fact(quote: str, note: str = "Horror.md", **extra) -> dict:
    return {"quote": quote, "note_path": note, "layer": "canon", "episode_order": None, **extra}


def test_a_fact_citation_carries_its_position_key():
    # The list is already ordered; the key exists so a caller merging two
    # separate answers can interleave them.
    result = {"found": True, "ambiguous": False, "entity": {"canonical_name": "Ганс"},
              "facts": [_fact("сначала", chunk_index=3, position=1511)],
              "truncated": False, "total": 1}
    assert "3:1511" not in r.render_facts(result, "Ганс")
    line = r.render_facts(result, "Ганс", positions=True)
    assert '"сначала" · 3:1511' in line


def test_a_fact_with_no_position_carries_no_key():
    # An unverified quote was never located, so there is nothing to claim.
    result = {"found": True, "ambiguous": False, "entity": {"canonical_name": "Ганс"},
              "facts": [_fact("где-то", chunk_index=0, position=None)],
              "truncated": False, "total": 1}
    out = r.render_facts(result, "Ганс")
    assert "·" not in out


def test_the_key_survives_quiet_mode():
    result = {"found": True, "ambiguous": False, "entity": {"canonical_name": "Ганс"},
              "facts": [_fact("сначала", chunk_index=1, position=42)],
              "truncated": False, "total": 1}
    out = r.render_facts(result, "Ганс", quiet=True, positions=True)
    assert "· 1:42" in out and "сначала" not in out


def test_unplaced_timeline_events_show_a_marker_and_a_key():
    result = {"found": True, "ambiguous": False, "truncated": False, "total": 1, "results": [
        {"canonical_name": "Драка", "note_path": "Horror.md", "layer": "canon",
         "episode_order": None, "placed": False, "chunk_index": 2, "position": 500},
    ]}
    assert "2:500" not in r.render_timeline(result)
    out = r.render_timeline(result, positions=True)
    assert "[unplaced] Драка" in out
    assert "· 2:500" in out


# ---------------- paging: the footer has to be actionable ----------------

def _threads_result(count: int, offset: int = 0, limit: int = 500) -> dict:
    rows = [{"canonical_name": f"Нить номер {i} — довольно длинное название сюжетной линии",
             "status": "open", "note_path": f"chapters/01. X/{i}.md", "layer": "canon"}
            for i in range(count)]
    page = rows[offset:offset + limit]
    return {"results": page, "truncated": len(rows) > offset + limit, "total": len(rows), "offset": offset}


def test_a_page_cut_by_the_token_budget_points_at_the_rows_it_actually_showed():
    # The bug this covers: the budget ends the page long before `limit`,
    # so a footer counting the limit would tell the reader to skip past
    # results they never saw.
    out = r.render_threads(_threads_result(1581))
    shown = out.count("\n- ")
    assert shown < 1581  # the budget, not the limit, ended this page
    assert out.endswith(f"… showing 1-{shown} of 1581 — next page: offset {shown}")


def test_the_next_page_starts_where_the_previous_one_stopped():
    first = r.render_threads(_threads_result(1581))
    shown = first.count("\n- ")
    second = r.render_threads(_threads_result(1581, offset=shown))
    assert second.splitlines()[-1].startswith(f"… showing {shown + 1}-")
    # no row appears on both pages
    assert not ({l for l in first.splitlines() if l.startswith("- ")}
                & {l for l in second.splitlines() if l.startswith("- ")})


def test_the_last_page_advertises_no_next_one():
    out = r.render_threads(_threads_result(3, offset=2))
    assert "next page" not in out  # nothing follows it, so nothing to point at


# --- fact ids (note_context / neighbors addressability) -------------------

def test_a_fact_line_carries_its_id():
    result = {
        "found": True, "ambiguous": False, "entity": {"canonical_name": "X"},
        "facts": [{"id": 4471, "quote": "цитата", "note_path": "n.md", "chunk_index": 0,
                   "position": 12, "layer": "canon", "episode_order": "01.01"}],
        "truncated": False, "total": 1,
    }
    out = r.render_facts(result, "X")
    assert '## [[n.md]]\n- "цитата" #f4471' in out
    assert "0:12" not in out


def test_duplicate_quotes_still_collapse_despite_differing_ids():
    """The ids differ, so deduping on the finished line would print all three.
    The key is taken before the id is appended."""
    fact = {"quote": "то же самое", "note_path": "n.md", "chunk_index": 0,
            "layer": "canon", "episode_order": "01.01"}
    result = {
        "found": True, "ambiguous": False, "entity": {"canonical_name": "X"},
        "facts": [{**fact, "id": 1}, {**fact, "id": 2}, {**fact, "id": 3}],
        "truncated": False, "total": 3,
    }
    out = r.render_facts(result, "X")
    assert out.count('- "то же самое"') == 1
    assert "#f1" in out and "#f2" not in out  # the first one's id


def test_a_database_without_fact_ids_renders_no_reference():
    result = {
        "found": True, "ambiguous": False, "entity": {"canonical_name": "X"},
        "facts": [{"quote": "цитата", "note_path": "n.md", "chunk_index": 0,
                   "layer": "canon", "episode_order": "01.01"}],
        "truncated": False, "total": 1,
    }
    assert "#f" not in r.render_facts(result, "X")


def test_search_lines_carry_the_id_too():
    result = {
        "results": [{"id": 77, "quote": "цитата", "note_path": "n.md", "layer": "canon",
                     "canonical_name": "X", "kind": "character", "episode_order": None}],
        "truncated": False, "total": 1, "query_terms": ["цитата"],
    }
    assert "#f77" in r.render_search(result, "цитата")
