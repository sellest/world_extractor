"""Forgotten Realms wiki lookup.

Every test here is offline. The wikitext fixtures are trimmed from real
articles (Zhentarim, Xanathar), keeping the constructs that actually broke
earlier drafts: refs nested inside infobox values, `{{Cite book}}` inside
`<ref>`, `<br />`-separated multi-values, File links with links in the
caption, and a reference section worth dropping.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from world_index import lore_wiki as lw
from world_index import render

# A faithful miniature of a real article: hatnote, infobox with refs and
# <br/> multi-values, prose with citations, then citation apparatus.
ZHENT = """{{Distinguish|Zhentilar}}
{{Organization
| image          = 5e Zhentarim Symbol.png
| caption        = The banner of the Zhentarim circa [[1489 DR]].
| name           = Zhentarim
| alt_spelling   =
| aliases        = Black Network<ref name="FRCS3e-p281" /><br /> Keepers<ref name="ab">{{Cite book/Azure Bonds|205}}</ref>
| base           = [[Darkhold]]<ref name="SCAG-p78" /> <br/> {{former}} <br /> [[Zhentil Keep]], [[Moonsea]]
}}
The '''Zhentarim''' {{Pronounce|zen|TAA|rim}} also known as the '''Black
Network''', was a mercenary company in [[Faerûn]].<ref name="CaD">{{Cite book/Cloak & Dagger|32}}</ref>

[[File:Zhent banner.png|thumb|The banner, flown over [[Darkhold]].]]

==Aims & Goals==
They sought to dominate the [[Moonsea]].<ref name="C&D-p36" />

===Methods===
Manipulation, or [[extinction]].

==References==
{{Refs}}
* Nonsense that is not lore.

==External links==
* [https://example.com Some link]
"""


# --- infobox ---------------------------------------------------------------

def test_infobox_is_found_past_the_hatnote():
    """{{Distinguish|Zhentilar}} sits above the infobox and is also a
    top-level template — the >=3-field test is what tells them apart."""
    fields, _ = lw.parse_infobox(ZHENT)
    assert fields["name"] == "Zhentarim"
    assert "1489 DR" in fields["caption"]


def test_infobox_values_lose_refs_and_keep_link_text():
    fields, _ = lw.parse_infobox(ZHENT)
    assert fields["aliases"] == "Black Network\nKeepers"
    assert "<ref" not in fields["aliases"] and "Cite book" not in fields["aliases"]


def test_multi_values_split_on_br_and_keep_the_former_marker():
    """"former base" and "base" are different facts, so {{former}} survives
    as text while every other template in the value is stripped."""
    fields, _ = lw.parse_infobox(ZHENT)
    assert fields["base"].splitlines() == ["Darkhold", "(former)", "Zhentil Keep, Moonsea"]


def test_empty_and_file_name_fields_are_dropped():
    fields, _ = lw.parse_infobox(ZHENT)
    assert "alt spelling" not in fields   # present in source but empty
    assert "image" not in fields          # a file name, not a fact


def test_infobox_is_removed_from_the_returned_body():
    _, body = lw.parse_infobox(ZHENT)
    assert "5e Zhentarim Symbol.png" not in body
    assert "mercenary company" in body


def test_a_page_with_no_infobox_returns_the_whole_body():
    fields, body = lw.parse_infobox("{{Distinguish|X}}\nJust prose here.")
    assert fields == {}
    assert "Just prose here." in body


# --- prose -----------------------------------------------------------------

def test_markdown_has_no_wiki_markup_left():
    _, body = lw.parse_infobox(ZHENT)
    md = lw.wikitext_to_markdown(body)
    for junk in ("{{", "}}", "[[", "]]", "<ref", "<br", "'''"):
        assert junk not in md, junk


def test_links_become_their_label_and_media_disappears():
    md = lw.wikitext_to_markdown(lw.parse_infobox(ZHENT)[1])
    assert "Faerûn" in md
    assert "Zhent banner.png" not in md
    assert "thumb" not in md


def test_nested_templates_are_stripped_whole():
    """A non-greedy regex stops at the first `}}` and leaves a stray one —
    which is why _strip_balanced counts depth."""
    md = lw.wikitext_to_markdown("Text {{Cite book/{{Inner|a}}|3}} after.")
    assert md == "Text after."


def test_unbalanced_braces_keep_the_rest_of_the_text():
    """A truncated template must not swallow the article after it."""
    assert "keep me" in lw.wikitext_to_markdown("start {{Broken|x keep me")


def test_headings_shift_one_level_below_the_title():
    md = lw.wikitext_to_markdown(lw.parse_infobox(ZHENT)[1])
    assert "### Aims & Goals" in md      # == => ###, and &amp; is decoded
    assert "#### Methods" in md


def test_citation_sections_and_their_bodies_are_dropped():
    md = lw.wikitext_to_markdown(lw.parse_infobox(ZHENT)[1])
    assert "References" not in md
    assert "Nonsense that is not lore" not in md
    assert "External links" not in md


def test_a_dropped_section_ends_at_the_next_same_level_heading():
    md = lw.wikitext_to_markdown(
        "==References==\ncruft\n==History==\nkept prose\n")
    assert "cruft" not in md
    assert "### History" in md and "kept prose" in md


def test_bold_and_italic_become_markdown():
    md = lw.wikitext_to_markdown("The '''Zhentarim''' were ''feared''.")
    assert md == "The **Zhentarim** were *feared*."


def test_bold_spanning_a_soft_wrap_is_converted():
    """Real articles wrap mid-emphasis; `.` without DOTALL silently missed it
    and left the quotes in the output."""
    md = lw.wikitext_to_markdown("known as the '''Black\nNetwork''', a company.")
    assert "'''" not in md
    assert "**Black\nNetwork**" in md


def test_emphasis_does_not_span_a_paragraph_break():
    """One unpaired marker must not italicise the rest of the article."""
    md = lw.wikitext_to_markdown("a '''stray marker\n\nA new paragraph''' here.")
    assert md.startswith("a '''stray marker")


def test_whitespace_is_moved_out_of_the_emphasis_span():
    """`the''' Keep of the Far Hills'''` is real wiki text, and `**` against a
    word does not render — the asterisks would show up literally."""
    md = lw.wikitext_to_markdown("called the''' Keep of the Far Hills''', west.")
    assert md == "called the **Keep of the Far Hills**, west."


def test_a_template_removed_mid_sentence_leaves_no_double_space():
    md = lw.wikitext_to_markdown("They ruled {{Cite book/X|4}} the Moonsea .")
    assert md == "They ruled the Moonsea."


def test_empty_parens_left_by_a_stripped_template_are_removed():
    md = lw.wikitext_to_markdown(lw.parse_infobox(ZHENT)[1])
    assert "**Zhentarim** also known as" in " ".join(md.split())


def test_split_params_ignores_pipes_inside_nesting():
    assert lw._split_params("Tpl|a=[[X|Y]]|b={{T|z}}") == \
        ["Tpl", "a=[[X|Y]]", "b={{T|z}}"]


def test_first_sentence_skips_headings_and_truncates_on_a_word():
    md = "## Heading\n\nA short lead. And more after it."
    assert lw.first_sentence(md) == "A short lead."
    long = "x " * 200
    assert lw.first_sentence(long, limit=20).endswith("…")
    assert len(lw.first_sentence(long, limit=20)) <= 21


def test_first_sentence_of_an_empty_body_is_empty():
    assert lw.first_sentence("## Only a heading") == ""


# --- API plumbing, with the network stubbed out ----------------------------

class FakeSession:
    """Stands in for lore_wiki.Session: same two attributes the module uses."""

    def __init__(self, replies):
        self.replies, self.calls, self.wikitext = replies, [], {}

    def get(self, params):
        self.calls.append(params)
        return self.replies.pop(0)


def _revisions(pages, redirects=(), normalized=()):
    return {"query": {
        "pages": [{"title": t, "revisions": [{"slots": {"main": {"content": c}}}]}
                  for t, c in pages],
        "redirects": [{"from": f, "to": t} for f, t in redirects],
        "normalized": [{"from": f, "to": t} for f, t in normalized],
    }}


def test_search_annotates_hits_with_a_synthesized_summary():
    """The wiki returns no snippets, so search must open the hits itself —
    and must do it in ONE extra request, not one per hit."""
    session = FakeSession([
        {"query": {"search": [
            {"title": "Zhentarim", "pageid": 1736, "wordcount": 7143},
            {"title": "Darkhold", "pageid": 10, "wordcount": 900},
        ]}},
        _revisions([("Zhentarim", ZHENT), ("Darkhold", "A '''fortress'''. Held.")]),
    ])
    result = lw.search("Zhentarim", session=session)
    assert [h["title"] for h in result["hits"]] == ["Zhentarim", "Darkhold"]
    assert "mercenary company" in result["hits"][0]["summary"]
    assert result["hits"][1]["summary"] == "A **fortress**."
    assert len(session.calls) == 2
    assert session.calls[1]["titles"] == "Zhentarim|Darkhold"


def test_search_reports_more_without_claiming_a_total():
    session = FakeSession([{"query": {"search": [{"title": "A", "pageid": 1, "wordcount": 5}]},
                            "continue": {"sroffset": 1}},
                           _revisions([("A", "Prose.")])])
    result = lw.search("a", session=session)
    assert result["more"] is True
    assert "total" not in result


def test_search_can_skip_the_summary_request():
    session = FakeSession([{"query": {"search": [{"title": "A", "pageid": 1, "wordcount": 5}]}}])
    assert lw.search("a", summaries=False, session=session)["hits"][0]["summary"] == ""
    assert len(session.calls) == 1


def test_search_rejects_an_empty_query():
    with pytest.raises(ValueError):
        lw.search("   ")


def test_page_follows_a_redirect_and_says_so():
    session = FakeSession([_revisions([("Zhentarim", ZHENT)],
                                      redirects=[("Black Network", "Zhentarim")])])
    result = lw.page("Black Network", session=session)
    assert result["title"] == "Zhentarim"
    assert result["redirected_from"] == "Black Network"
    assert result["url"].endswith("/wiki/Zhentarim")


def test_page_reports_a_missing_title_rather_than_raising():
    session = FakeSession([{"query": {"pages": [{"title": "Nope", "missing": True}]}}])
    assert lw.page("Nope", session=session)["missing"] is True


def test_page_caches_so_a_second_read_makes_no_request():
    session = FakeSession([_revisions([("Zhentarim", ZHENT)])])
    first = lw.page("Zhentarim", session=session)
    second = lw.page("Zhentarim", offset=10, session=session)
    assert len(session.calls) == 1
    assert second["text"] == first["text"][10:]


def test_page_paging_is_contiguous_and_reports_the_remainder():
    session = FakeSession([_revisions([("Zhentarim", ZHENT)])])
    head = lw.page("Zhentarim", offset=0, limit=40, session=session)
    tail = lw.page("Zhentarim", offset=40, limit=40, session=session)
    assert head["returned_chars"] == 40
    assert head["total_chars"] > 40
    full = lw.page("Zhentarim", session=session)
    assert head["text"] + tail["text"] == full["text"][:80]


def test_a_title_that_is_all_digits_is_resolved_as_a_pageid():
    session = FakeSession([
        {"query": {"pages": [{"pageid": 1736, "title": "Zhentarim"}]}},
        _revisions([("Zhentarim", ZHENT)]),
    ])
    assert lw.page("1736", session=session)["title"] == "Zhentarim"


def test_a_network_failure_becomes_a_wiki_error(monkeypatch):
    """Fails at the http layer, not at Session.get — overriding get() would
    skip the very translation this is meant to prove."""
    import requests

    session = lw.Session()

    def boom(*args, **kwargs):
        raise requests.ConnectionError("no route to host")

    monkeypatch.setattr(session.http, "get", boom)
    with pytest.raises(lw.WikiError, match="unreachable"):
        lw.search("x", session=session)


def test_a_non_json_reply_becomes_a_wiki_error(monkeypatch):
    class NotJson:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            raise ValueError("Expecting value")

    session = lw.Session()
    monkeypatch.setattr(session.http, "get", lambda *a, **k: NotJson())
    with pytest.raises(lw.WikiError, match="not JSON"):
        lw.search("x", session=session)


# --- rendering -------------------------------------------------------------

def test_render_search_lists_titles_with_their_summaries():
    out = render.render_lore_search({
        "query": "Zhentarim", "offset": 0, "more": False,
        "hits": [{"title": "Zhentarim", "pageid": 1, "wordcount": 7143,
                  "summary": "A mercenary company."}]})
    assert "**Zhentarim** (7143 words)" in out
    assert "A mercenary company." in out


def test_render_search_says_a_total_is_unknown_when_more_exist():
    out = render.render_lore_search({
        "query": "x", "offset": 0, "more": True,
        "hits": [{"title": "A", "pageid": 1, "wordcount": 1, "summary": ""}]})
    assert "next page: offset 1" in out
    assert "no result total" in out


def test_render_search_with_no_hits_matches_the_shared_empty_answer():
    assert render.render_lore_search(
        {"query": "x", "hits": [], "offset": 0, "more": False}) == render.NO_MATCHES


def test_render_page_shows_the_url_infobox_and_prose():
    session = FakeSession([_revisions([("Zhentarim", ZHENT)])])
    out = render.render_lore_page(lw.page("Zhentarim", session=session))
    assert out.startswith("# Zhentarim")
    assert "forgottenrealms.fandom.com/wiki/Zhentarim" in out
    assert "- name: Zhentarim" in out
    assert "mercenary company" in out


def test_render_page_flattens_a_multi_value_field_onto_one_line():
    """A newline inside a field would read as a new bullet and split one fact
    into three."""
    out = render.render_lore_page({
        "title": "Z", "redirected_from": None, "url": "u", "text": "t",
        "infobox": {"base": "Darkhold\n(former)\nZhentil Keep"},
        "offset": 0, "total_chars": 1, "returned_chars": 1})
    assert "- base: Darkhold / (former) / Zhentil Keep" in out


def test_render_page_reports_a_missing_page_plainly():
    assert "no wiki page titled" in render.render_lore_page(
        {"title": "Nope", "missing": True})


def test_render_page_offers_the_next_offset_when_truncated():
    out = render.render_lore_page({
        "title": "Z", "redirected_from": None, "url": "u", "infobox": {},
        "text": "abc", "offset": 0, "total_chars": 100, "returned_chars": 3})
    assert "97 character(s) left — next page: offset 3" in out


def test_the_mcp_tools_are_registered_and_need_no_world():
    """lore_* read the wiki, not a database — an accidental world= argument
    would imply the results belong to that world."""
    import inspect

    from world_index import mcp_server

    for fn in (mcp_server.lore_search, mcp_server.lore_page):
        assert "world" not in inspect.signature(fn).parameters
