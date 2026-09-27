import json
import sqlite3
from pathlib import Path

import pytest

from world_index import query as q
from world_index.build import build
from world_index.db import create_schema


def _write(path: Path, entities: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"entities": entities}), encoding="utf-8")


def _quote(text: str, note_path: str, chunk_index: int = 0) -> dict:
    return {"quote": text, "verified": True, "note_path": note_path, "chunk_index": chunk_index}


@pytest.fixture
def conn(tmp_path: Path) -> sqlite3.Connection:
    d = tmp_path / "canon"
    _write(d / "characters.json", [
        {"name": "Каладвен д'Аранетт", "aliases": ["Каладвен"], "source_names": ["Каладвен"],
         "role": ["капитан", "разведчица"],
         "facts": [_quote("Капитан 15-го отряда", "chapters/01. Совет/01. Собрание.md"),
                   _quote("Позже стала генералом", "chapters/02. Война/01. Битва.md")]},
        {"name": "Мира", "aliases": [], "source_names": ["Мира"], "role": "торговка", "facts": []},
    ])
    _write(d / "locations.json", [])
    _write(d / "events.json", [
        {"summary": "Совет на рассвете", "participants": ["Каладвен"], "location": None,
         "time_marker": "на рассвете", "anchor": None, "absolute_date": None,
         "facts": [], "quote": _quote("Совет собрался на рассвете", "chapters/01. Совет/01. Собрание.md")},
    ])
    _write(d / "threads.json", [
        {"description": "Кто такой Незнакомец?", "kind": "mystery", "raised_by": "Мира", "involves": [],
         "status": "open", "quote": _quote("Никто не знает, откуда он", "chapters/01. Совет/01. Собрание.md")},
        {"description": "Заговор раскрыт", "kind": "mystery", "raised_by": None, "involves": [],
         "status": "resolved", "quote": _quote("Заговор был раскрыт", "chapters/02. Война/01. Битва.md")},
    ])
    _write(d / "relationships.json", [
        {"from": "Каладвен", "to": "Мира", "nature": "знакомы",
         "quote": _quote("Они давно знакомы", "chapters/01. Совет/01. Собрание.md")},
    ])

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    build(conn, [(d, "canon")])
    return conn


def test_resolve_name_exact_and_alias(conn):
    assert len(q.resolve_name(conn, "Каладвен д'Аранетт")) == 1
    assert len(q.resolve_name(conn, "каладвен")) == 1  # alias, case-insensitive
    assert len(q.resolve_name(conn, "Nobody")) == 0


def test_who_found(conn):
    result = q.who(conn, "Каладвен")
    assert result["found"] and not result["ambiguous"]
    assert result["entity"]["canonical_name"] == "Каладвен д'Аранетт"
    assert result["fact_count"] == 2
    values = {o["value"] for o in result["observations"]}
    assert values == {"капитан", "разведчица"}


def test_who_not_found(conn):
    assert q.who(conn, "Nobody") == {"found": False}


def test_who_and_facts_find_an_event_by_its_exact_name(conn):
    # regression: events/threads previously never got an alias row for
    # their own name, so search() could find them but who/facts couldn't.
    result = q.who(conn, "Совет на рассвете")
    assert result["found"] and not result["ambiguous"]
    assert result["entity"]["kind"] == "event"

    facts = q.facts_for(conn, "Совет на рассвете")
    assert facts["found"]
    assert facts["facts"][0]["quote"] == "Совет собрался на рассвете"


def test_facts_for_orders_by_episode_and_respects_layer_filter(conn):
    result = q.facts_for(conn, "Каладвен")
    assert [f["note_path"] for f in result["facts"]] == [
        "chapters/01. Совет/01. Собрание.md", "chapters/02. Война/01. Битва.md",
    ]
    # --layer now also narrows name resolution: nothing about Каладвен lives
    # in the account layer, so the name resolves to nothing there.
    result = q.facts_for(conn, "Каладвен", layer="account")
    assert result == {"found": False}


def test_facts_for_truncates_and_flags_it(conn):
    result = q.facts_for(conn, "Каладвен", limit=1)
    assert len(result["facts"]) == 1
    assert result["truncated"] is True


def test_facts_for_offset_returns_the_next_page(conn):
    first = q.facts_for(conn, "Каладвен", limit=1)
    second = q.facts_for(conn, "Каладвен", limit=1, offset=1)
    assert second["facts"] and second["facts"] != first["facts"]
    assert second["truncated"] is False  # nothing after it
    assert second["offset"] == 1


def test_list_and_threads_page_without_repeating_or_skipping(conn):
    every = q.list_entities(conn, limit=1000)["results"]
    assert len(every) > 2
    paged = []
    for offset in range(0, len(every), 2):
        page = q.list_entities(conn, limit=2, offset=offset)
        paged += page["results"]
        assert page["truncated"] is (offset + 2 < len(every))
    assert paged == every


def test_search_finds_cyrillic_quote(conn):
    result = q.search(conn, "рассвете")
    assert any("рассвете" in r["quote"] for r in result["results"])


def test_fts_query_quotes_bare_words_and_or_joins_them():
    # every bareword becomes an FTS5 string literal (so punctuation can't
    # crash the parser), then OR-joined
    assert q._fts_query("камень души Саммастер") == '"камень" OR "души" OR "Саммастер"'
    assert q._fts_query("Саммастер") == '"Саммастер"'
    assert q._fts_query("филактер*") == '"филактер"*'  # trailing * kept as a prefix match
    # an explicit expression is passed through untouched
    assert q._fts_query('"камень души"') == '"камень души"'
    assert q._fts_query("камень OR души") == "камень OR души"
    # …unless we force the escape (the retry path)
    assert q._fts_query("камень OR души", force_escape=True) == '"камень" OR "OR" OR "души"'


def test_fts_query_does_not_crash_on_an_apostrophe(conn):
    # "Каладвен д'Аранетт" — the apostrophe is FTS5 punctuation and would
    # be a syntax error unquoted
    result = q.search(conn, "Талас'Энары д'Аранетт")
    assert "results" in result  # ran without raising


def test_search_or_joins_bare_multiword_queries(conn):
    # no single quote holds both words, so a bare FTS AND finds nothing;
    # OR-joining surfaces the quote for each.
    quotes = [r["quote"] for r in q.search(conn, "Заговор рассвете")["results"]]
    assert any("Заговор" in x for x in quotes)
    assert any("рассвете" in x for x in quotes)


def test_search_leaves_explicit_fts_syntax_alone(conn):
    assert q.search(conn, '"собрался на рассвете"')["results"]  # phrase still matches
    assert q.search(conn, "рассвет*")["results"]  # prefix still matches


def test_search_reranks_or_results_by_number_of_terms_matched(tmp_path: Path):
    d = tmp_path / "canon"
    _write(d / "characters.json", [
        {"name": "A", "aliases": [], "source_names": ["A"], "role": None, "facts": [
            _quote("Тень легла на город", "chapters/01. X/01. Y.md"),
            _quote("дракон пролетел над башней", "chapters/01. X/02. Y.md"),
            _quote("Культ дракона поклоняется Тиамат", "chapters/01. X/03. Y.md"),
        ]},
    ])
    for schema in ["locations", "events", "threads", "relationships"]:
        _write(d / f"{schema}.json", [])
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    build(conn, [(d, "canon")])

    result = q.search(conn, "дракон культ тень")
    assert result["query_terms"] == ["дракон", "культ", "тень"]
    top = result["results"][0]
    assert top["quote"] == "Культ дракона поклоняется Тиамат"
    assert set(top["matched"]) == {"дракон", "культ"}  # two of three


def test_ambiguous_candidates_carry_fact_count_and_last_appearance(tmp_path: Path):
    # Same name, two kinds: indexes are per kind, so this is still two
    # entities and still a real disambiguation.
    d = tmp_path / "d"
    _write(d / "characters.json", [
        {"name": "Двойник", "aliases": [], "source_names": ["Двойник"], "role": "маг",
         "facts": [_quote("Мастерская запись", "chapters/07. Тэй/01. Y.md")]},
    ])
    _write(d / "locations.json", [
        {"name": "Двойник", "aliases": [], "source_names": ["Двойник"], "type": "город", "facts": []},
    ])
    for schema in ["events", "threads", "relationships"]:
        _write(d / f"{schema}.json", [])
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    build(conn, [(d, "canon")])

    cands = q.who(conn, "Двойник")["candidates"]
    by_count = {c["fact_count"]: c for c in cands}
    assert set(by_count) == {0, 1}
    assert by_count[1]["last_appearance"]["episode_order"] == "07.01"
    assert by_count[0]["last_appearance"] is None


def test_layer_narrows_one_shared_entity_to_one_sides_facts(tmp_path: Path):
    """Canon and account describe the SAME character, so there is nothing
    to disambiguate — `layer` picks which side of it you get."""
    m, p = tmp_path / "m", tmp_path / "p"
    _write(m / "characters.json", [
        {"name": "Двойник", "aliases": [], "source_names": ["Двойник"], "role": "маг",
         "facts": [_quote("Мастерская запись", "chapters/01. X/01. Y.md")]},
    ])
    _write(p / "characters.json", [
        {"name": "Двойник", "aliases": [], "source_names": ["Двойник"], "role": "друг",
         "facts": [_quote("Игрокская запись", "full_document.md")]},
    ])
    for base in (m, p):
        for schema in ["locations", "events", "threads", "relationships"]:
            _write(base / f"{schema}.json", [])
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    build(conn, [(m, "canon"), (p, "account")])

    assert len(q.resolve_name(conn, "Двойник")) == 1  # one entity, both layers
    r = q.who(conn, "Двойник")
    assert r["found"] and not r["ambiguous"]
    assert {o["value"] for o in r["observations"]} == {"маг", "друг"}
    assert {o["layer"] for o in r["observations"]} == {"canon", "account"}

    r = q.facts_for(conn, "Двойник", layer="account")
    assert r["found"] and [f["quote"] for f in r["facts"]] == ["Игрокская запись"]

    r = q.facts_for(conn, "Двойник", layer="canon")
    assert [f["quote"] for f in r["facts"]] == ["Мастерская запись"]


def test_id_resolves_directly_and_wins_over_a_mismatched_name(conn):
    entity_id = q.who(conn, "Мира")["entity"]["id"]

    result = q.who(conn, id=entity_id)
    assert result["found"] and not result["ambiguous"]
    assert result["entity"]["id"] == entity_id
    assert result["entity"]["canonical_name"] == "Мира"

    # id wins even when a (wrong) name is also given
    result = q.who(conn, name="Каладвен", id=entity_id)
    assert result["entity"]["canonical_name"] == "Мира"


def test_id_finishes_a_disambiguation_without_re_triggering_it(tmp_path: Path):
    # Same name, two kinds — indexes are per kind, so these stay two entities.
    d = tmp_path / "d"
    _write(d / "characters.json", [
        {"name": "Двойник", "aliases": [], "source_names": ["Двойник"], "role": "маг", "facts": []},
    ])
    _write(d / "locations.json", [
        {"name": "Двойник", "aliases": [], "source_names": ["Двойник"], "type": "город", "facts": []},
    ])
    for schema in ["events", "threads", "relationships"]:
        _write(d / f"{schema}.json", [])
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    build(conn, [(d, "canon")])

    ambiguous = q.who(conn, "Двойник")
    assert ambiguous["ambiguous"]
    picked_id = ambiguous["candidates"][0]["id"]

    result = q.who(conn, id=picked_id)
    assert result["found"] and not result["ambiguous"]
    assert result["entity"]["id"] == picked_id


def test_resolve_by_id_not_found_and_kind_filtered(conn):
    assert q.resolve_by_id(conn, 999999) is None
    entity_id = q.who(conn, "Мира")["entity"]["id"]
    assert q.resolve_by_id(conn, entity_id, kind="location") is None
    assert q.resolve_by_id(conn, entity_id, kind="character") is not None


def test_who_requires_name_or_id(conn):
    with pytest.raises(ValueError, match="one of name or id"):
        q.who(conn)


def test_facts_related_where_all_accept_id(conn):
    entity_id = q.who(conn, "Каладвен")["entity"]["id"]
    assert q.facts_for(conn, id=entity_id)["found"]
    assert q.related(conn, id=entity_id)["found"]
    assert q.where(conn, id=entity_id)["found"]


def test_timeline_and_unexecuted_accept_entity_id(conn):
    event_id = q.who(conn, "Совет на рассвете")["entity"]["id"]
    result = q.timeline(conn, entity_id=event_id)
    assert result["found"]

    # unexecuted stays empty (no plan-layer data) but must not raise on entity_id
    result = q.unexecuted(conn, entity_id=event_id)
    assert result["found"]


def test_list_entities_returns_everything_sorted_by_name(conn):
    result = q.list_entities(conn)
    names = [r["canonical_name"] for r in result["results"]]
    assert names == sorted(names, key=str.lower)
    assert "Мира" in names
    assert "Совет на рассвете" in names  # events are listed too


def test_list_entities_filters_by_kind(conn):
    result = q.list_entities(conn, kind="event")
    assert all(r["kind"] == "event" for r in result["results"])
    assert result["results"]


def test_list_entities_filters_by_layer(tmp_path: Path):
    m, p = tmp_path / "m", tmp_path / "p"
    _write(m / "characters.json", [
        {"name": "МастерТолько", "aliases": [], "source_names": ["МастерТолько"], "role": None,
         "facts": [_quote("Из мастерского журнала", "chapters/01. X/01. Y.md")]},
    ])
    _write(p / "characters.json", [
        {"name": "ИгрокТолько", "aliases": [], "source_names": ["ИгрокТолько"], "role": None,
         "facts": [_quote("Из игрокского журнала", "full_document.md")]},
    ])
    for base in (m, p):
        for schema in ["locations", "events", "threads", "relationships"]:
            _write(base / f"{schema}.json", [])
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    build(conn, [(m, "canon"), (p, "account")])

    record_names = {r["canonical_name"] for r in q.list_entities(conn, layer="canon")["results"]}
    assert "МастерТолько" in record_names
    assert "ИгрокТолько" not in record_names


def test_list_entities_reports_fact_count(conn):
    result = q.list_entities(conn, kind="character")
    by_name = {r["canonical_name"]: r["fact_count"] for r in result["results"]}
    assert by_name["Каладвен д'Аранетт"] == 2
    assert by_name["Мира"] == 0


def test_kind_disambiguates_a_name_that_is_both_a_character_and_a_location(tmp_path: Path):
    d = tmp_path / "canon"
    _write(d / "characters.json", [
        {"name": "Тень", "aliases": [], "source_names": ["Тень"], "role": "шпион",
         "facts": [_quote("Тень ускользнула в переулок", "chapters/01. X/01. Y.md")]},
    ])
    _write(d / "locations.json", [
        {"name": "Тень", "aliases": [], "source_names": ["Тень"], "type": "district",
         "parent_location": None, "facts": [_quote("В районе темно даже днём", "chapters/01. X/01. Y.md")]},
    ])
    for schema in ["events", "threads", "relationships"]:
        _write(d / f"{schema}.json", [])

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    build(conn, [(d, "canon")])

    assert len(q.resolve_name(conn, "Тень")) == 2  # ambiguous by kind, same layer
    assert len(q.resolve_name(conn, "Тень", kind="character")) == 1

    r = q.who(conn, "Тень", kind="location")
    assert r["found"] and not r["ambiguous"]
    assert r["entity"]["kind"] == "location"


# ---------------- ordering within a single document ----------------

def _long_note_conn(tmp_path: Path) -> sqlite3.Connection:
    """One unnumbered document — what a player writes — holding three
    events written in a known order. Nothing here is under chapters/, so
    none of it has an episode_order."""
    note = "sessions/Big session write-up.md"
    d = tmp_path / "canon"

    def at(text: str, position: int, chunk_index: int = 0) -> dict:
        return {"quote": text, "verified": True, "note_path": note,
                "chunk_index": chunk_index, "position": position}

    _write(d / "characters.json", [
        {"name": "Ганс", "aliases": [], "source_names": ["Ганс"], "role": None,
         "facts": [at("Ганс вышел последним", 900), at("Ганс пришёл первым", 100)]},
    ])
    _write(d / "locations.json", [])
    _write(d / "events.json", [
        {"summary": "Прибытие", "participants": [], "location": None, "time_marker": None,
         "anchor": None, "absolute_date": None, "facts": [], "quote": at("Они прибыли в город", 50)},
        {"summary": "Драка", "participants": [], "location": None, "time_marker": None,
         "anchor": None, "absolute_date": None, "facts": [], "quote": at("Началась драка", 500)},
        {"summary": "Отъезд", "participants": [], "location": None, "time_marker": None,
         "anchor": None, "absolute_date": None, "facts": [], "quote": at("Они уехали на рассвете", 950)},
    ])
    _write(d / "threads.json", [])
    _write(d / "relationships.json", [])

    out = tmp_path / "world.db"
    c = sqlite3.connect(out)
    c.row_factory = sqlite3.Row
    build(c, [(d, "canon")])
    return c


def test_facts_from_one_note_come_back_in_written_order(tmp_path):
    conn = _long_note_conn(tmp_path)
    result = q.facts_for(conn, "Ганс")
    assert [f["quote"] for f in result["facts"]] == ["Ганс пришёл первым", "Ганс вышел последним"]


def test_an_unnumbered_document_still_appears_in_the_timeline(tmp_path):
    # It used to be dropped outright: episode_order is None for anything
    # outside chapters/, and the timeline filtered those away.
    conn = _long_note_conn(tmp_path)
    result = q.timeline(conn)
    assert [r["canonical_name"] for r in result["results"]] == ["Прибытие", "Драка", "Отъезд"]
    assert all(r["placed"] is False for r in result["results"])


def test_placed_events_sort_before_unplaced_ones(tmp_path):
    conn = _long_note_conn(tmp_path)
    conn.execute(
        "UPDATE facts SET episode_order = '05', note_path = 'chapters/05. Позже/x.md' "
        "WHERE quote = 'Они уехали на рассвете'"
    )
    result = q.timeline(conn)
    assert [r["canonical_name"] for r in result["results"]] == ["Отъезд", "Прибытие", "Драка"]
    assert [r["placed"] for r in result["results"]] == [True, False, False]


def test_an_explicit_range_asks_only_about_placed_events(tmp_path):
    conn = _long_note_conn(tmp_path)
    conn.execute("UPDATE facts SET episode_order = '05' WHERE quote = 'Они уехали на рассвете'")
    result = q.timeline(conn, from_="01")
    assert [r["canonical_name"] for r in result["results"]] == ["Отъезд"]


def test_chunk_order_outranks_position_within_it(tmp_path):
    # Positions are offsets into their own chunk, so a later chunk's
    # position 10 is still after an earlier chunk's position 900.
    conn = _long_note_conn(tmp_path)
    conn.execute("UPDATE facts SET chunk_index = 1, position = 10 WHERE quote = 'Ганс пришёл первым'")
    result = q.facts_for(conn, "Ганс")
    assert [f["quote"] for f in result["facts"]] == ["Ганс вышел последним", "Ганс пришёл первым"]


# ---------------- databases built before positions existed ----------------

def _old_schema_conn(tmp_path: Path) -> sqlite3.Connection:
    """A database exactly as it was before facts.position was added."""
    conn = _long_note_conn(tmp_path)
    conn.execute("ALTER TABLE facts DROP COLUMN position")
    conn.commit()
    assert "position" not in {r[1] for r in conn.execute("PRAGMA table_info(facts)")}
    return conn


def test_facts_still_answer_from_a_database_with_no_position_column(tmp_path):
    # Recording positions is additive: a database that predates it knows
    # nothing about them and must still answer, not raise "no such column".
    conn = _old_schema_conn(tmp_path)
    result = q.facts_for(conn, "Ганс")
    assert len(result["facts"]) == 2
    assert all(f["position"] is None for f in result["facts"])


def test_timeline_still_answers_from_a_database_with_no_position_column(tmp_path):
    conn = _old_schema_conn(tmp_path)
    result = q.timeline(conn)
    assert result["total"] == 3
    assert all(r["position"] is None for r in result["results"])


def test_an_old_database_renders_without_position_keys(tmp_path):
    from world_index import render
    conn = _old_schema_conn(tmp_path)
    out = render.render_facts(q.facts_for(conn, "Ганс"), "Ганс")
    assert "Ганс" in out
    assert "·" not in out  # nothing to cite, so nothing claimed


# ---------------- searching by name, not just by quote ----------------

def test_search_finds_an_entity_by_part_of_its_name(conn):
    # FTS indexes fact quotes only, so a partial name that never appears
    # verbatim inside a quote was previously unfindable.
    result = q.search(conn, "Калад")
    assert any("Каладвен" in e["canonical_name"] for e in result["entities"])


def test_a_name_match_is_reported_apart_from_quote_hits(conn):
    # A name is not a citation; merging the two would let "this is called
    # that" be reported as "someone wrote that".
    result = q.search(conn, "Калад")
    assert "entities" in result and "results" in result
    assert all("quote" not in e for e in result["entities"])


def test_name_search_is_case_insensitive_for_cyrillic(conn):
    # SQLite's own lower()/LIKE fold ASCII only; this works because
    # aliases.normalized was lowercased in Python at build time.
    upper = q.search(conn, "КАЛАДВЕН")["entities"]
    lower = q.search(conn, "каладвен")["entities"]
    assert upper and [e["id"] for e in upper] == [e["id"] for e in lower]


def test_a_trailing_star_is_accepted_as_a_prefix_query(conn):
    # FTS syntax users will type it; substring matching is a superset.
    assert q.search(conn, "Калад*")["entities"]


def test_name_search_respects_the_kind_filter(conn):
    assert all(e["kind"] == "character" for e in q.search(conn, "Калад", kind="character")["entities"])


def test_searching_something_absent_matches_no_names(conn):
    assert q.search(conn, "Никтотакогонет")["entities"] == []


# ---------------- a thread's quote is its only evidence ----------------

def _threads_conn(tmp_path: Path) -> sqlite3.Connection:
    """Two threads: one quoting the note, one whose quote isn't in it."""
    d = tmp_path / "canon"
    _write(d / "threads.json", [
        {"description": "Где физически Бахамут", "kind": "mystery", "status": "open",
         "quote": {"quote": "Где физически Бахамут", "verified": True,
                   "note_path": "chapters/01. X/01. Y.md", "chunk_index": 0}},
        {"description": "Судьба Игнаракса", "kind": "mystery", "status": "open",
         "quote": {"quote": "Судьба Игнаракса... возьмут", "verified": False,
                   "note_path": "chapters/01. X/01. Y.md", "chunk_index": 0}},
    ])
    for schema in ["characters", "locations", "events", "relationships"]:
        _write(d / f"{schema}.json", [])
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    build(conn, [(d, "canon")])
    return conn


def test_threads_leave_out_a_quote_that_isnt_in_the_note(tmp_path):
    conn = _threads_conn(tmp_path)
    result = q.threads(conn)
    assert [r["canonical_name"] for r in result["results"]] == ["Где физически Бахамут"]
    assert result["total"] == 1


def test_asking_for_them_brings_them_back_marked(tmp_path):
    from world_index import render
    conn = _threads_conn(tmp_path)
    result = q.threads(conn, include_unverified=True)
    assert len(result["results"]) == 2

    out = render.render_threads(result)
    assert "Судьба Игнаракса [open] [unverified]" in out
    assert "Где физически Бахамут [open] —" in out  # the verified one carries no marker


def test_the_verification_flag_survives_into_the_database(tmp_path):
    conn = _threads_conn(tmp_path)
    flags = {r[0]: r[1] for r in conn.execute(
        "SELECT quote, verified FROM facts ORDER BY quote")}
    assert flags == {"Где физически Бахамут": 1, "Судьба Игнаракса... возьмут": 0}


def test_threads_still_answer_from_a_database_built_before_the_flag(tmp_path):
    # Same contract as the position column: older databases know nothing
    # about verification and must answer rather than raise.
    conn = _threads_conn(tmp_path)
    conn.execute("ALTER TABLE facts DROP COLUMN verified")
    conn.commit()

    result = q.threads(conn)
    assert len(result["results"]) == 2  # nothing known against either, so nothing hidden
    assert all(r["verified"] == 1 for r in result["results"])


# ---------------- reference-only entities stay out of the way ----------------

def _db_with_an_inferred_entity():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    create_schema(conn)
    conn.execute("INSERT INTO notes (note_path, layer, episode_order, title) "
                 "VALUES ('chapters/04. Неронвейн/04. Неронвейн.md', 'canon', '04', 'Неронвейн')")
    for name, inferred in (("Неронвейн", 0), ("Неронвейном", 1)):
        cur = conn.execute("INSERT INTO entities (canonical_name, kind, inferred) VALUES (?, 'character', ?)",
                           (name, inferred))
        conn.execute("INSERT INTO aliases (entity_id, alias, normalized) VALUES (?, ?, ?)",
                     (cur.lastrowid, name, name.lower()))
        if not inferred:
            conn.execute("INSERT INTO facts (entity_id, quote, note_path, chunk_index, layer) "
                         "VALUES (?, 'Неронвейн правит', 'chapters/04. Неронвейн/04. Неронвейн.md', 0, 'canon')",
                         (cur.lastrowid,))
    conn.commit()
    return conn


def test_list_leaves_out_entities_nothing_was_extracted_about():
    conn = _db_with_an_inferred_entity()
    names = [r["canonical_name"] for r in q.list_entities(conn, kind="character")["results"]]
    assert names == ["Неронвейн"]


def test_list_can_be_asked_for_them():
    conn = _db_with_an_inferred_entity()
    names = sorted(r["canonical_name"] for r in
                   q.list_entities(conn, kind="character", include_inferred=True)["results"])
    assert names == ["Неронвейн", "Неронвейном"]


def test_the_name_match_block_of_search_leaves_them_out_too():
    conn = _db_with_an_inferred_entity()
    # Both names contain "неронвейн", so without the filter both would show.
    found = [e["canonical_name"] for e in q.search(conn, "Неронвейн")["entities"]]
    assert found == ["Неронвейн"]
    both = sorted(e["canonical_name"] for e in q.search(conn, "Неронвейн", include_inferred=True)["entities"])
    assert both == ["Неронвейн", "Неронвейном"]


def test_a_database_built_before_the_flag_still_answers():
    # No `inferred` column at all — the filter has to no-op, not raise.
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    create_schema(conn)
    # Rebuild `entities` in its pre-flag shape. (DROP COLUMN can't parse the
    # comment block the real schema carries on that column.)
    conn.execute("DROP TABLE entities")
    conn.execute("CREATE TABLE entities (id INTEGER PRIMARY KEY, canonical_name TEXT NOT NULL, "
                 "kind TEXT NOT NULL)")
    conn.execute("INSERT INTO entities (canonical_name, kind) VALUES ('Неронвейн', 'character')")
    conn.execute("INSERT INTO aliases (entity_id, alias, normalized) VALUES (1, 'Неронвейн', 'неронвейн')")
    conn.commit()
    assert [r["canonical_name"] for r in q.list_entities(conn, kind="character")["results"]] == ["Неронвейн"]
    assert [e["canonical_name"] for e in q.search(conn, "Неронвейн")["entities"]] == ["Неронвейн"]


# --- neighbors (R3.2) -----------------------------------------------------

def _db_with_one_notes_facts() -> sqlite3.Connection:
    """Six facts in one note plus one in another, positioned out of insert
    order so the ordering under test is actually exercised."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    create_schema(conn)
    conn.execute("INSERT INTO entities (id, canonical_name, kind) VALUES (1, 'Каладвен', 'character')")
    conn.execute("INSERT INTO entities (id, canonical_name, kind) VALUES (2, 'Иллиндра', 'character')")
    for path in ("note.md", "other.md"):
        conn.execute("INSERT INTO notes (note_path, layer, title) VALUES (?, 'canon', ?)", (path, path))
    rows = [
        (1, 1, "пятая", "note.md", 1, 50),
        (2, 2, "первая", "note.md", 0, 10),
        (3, 1, "третья", "note.md", 0, 30),
        (4, 2, "вторая", "note.md", 0, 20),
        (5, 1, "четвёртая", "note.md", 1, 5),
        (6, 2, "без позиции", "note.md", 1, None),
        (7, 1, "в другой заметке", "other.md", 0, 0),
    ]
    for fact_id, entity_id, quote, note_path, chunk, position in rows:
        conn.execute(
            "INSERT INTO facts (id, entity_id, quote, note_path, chunk_index, position, layer) "
            "VALUES (?, ?, ?, ?, ?, ?, 'canon')",
            (fact_id, entity_id, quote, note_path, chunk, position))
    conn.commit()
    return conn


def test_neighbors_returns_document_order_around_the_fact():
    result = q.neighbors(_db_with_one_notes_facts(), 3, n=2)
    assert result["found"] is True
    assert [f["quote"] for f in result["before"]] == ["первая", "вторая"]
    assert [f["quote"] for f in result["after"]] == ["четвёртая", "пятая"]
    assert result["fact"]["quote"] == "третья"


def test_neighbors_names_the_entity_each_quote_is_about():
    result = q.neighbors(_db_with_one_notes_facts(), 3, n=1)
    assert result["before"][0]["canonical_name"] == "Иллиндра"
    assert result["fact"]["canonical_name"] == "Каладвен"


def test_neighbors_never_crosses_into_another_note():
    result = q.neighbors(_db_with_one_notes_facts(), 6, n=5)
    assert result["total_in_note"] == 6
    assert all(f["note_path"] == "note.md" for f in result["before"] + result["after"])
    assert result["after"] == []  # last in its note


def test_neighbors_orders_a_positionless_fact_last_in_its_chunk():
    """An unverified quote has no position at all; without the id tiebreak it
    would shuffle between calls and the target could not be located."""
    result = q.neighbors(_db_with_one_notes_facts(), 1, n=3)
    assert [f["quote"] for f in result["after"]] == ["без позиции"]


def test_neighbors_clamps_at_the_start_of_a_note():
    result = q.neighbors(_db_with_one_notes_facts(), 2, n=3)
    assert result["before"] == []
    assert len(result["after"]) == 3


def test_neighbors_reports_an_unknown_fact_id():
    result = q.neighbors(_db_with_one_notes_facts(), 4242)
    assert result == {"found": False, "fact_id": 4242}


def test_neighbors_works_without_a_position_column():
    conn = _db_with_one_notes_facts()
    conn.execute("ALTER TABLE facts DROP COLUMN position")
    conn.commit()
    result = q.neighbors(conn, 3, n=1)
    assert result["found"] is True
    assert result["total_in_note"] == 6


def test_facts_and_search_carry_the_fact_id(conn):
    assert all("id" in f for f in q.facts_for(conn, "Каладвен")["facts"])
    assert all("id" in r for r in q.search(conn, "капитан")["results"])
