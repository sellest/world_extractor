"""
D4 — output rendering. Pure ``query-result dict -> Markdown str`` functions,
shared by the CLI (``world_index.cli``) and the MCP server
(``world_index.mcp_server``) so both speak the exact same output contract:

* every fact line carries a ``[[note]]`` link and a layer tag,
* nothing is paraphrased or merged across layers,
* output is capped at ~1500 tokens with an explicit truncation line,
* an empty result is the plain text ``no matches``.
"""
from __future__ import annotations

TOKEN_BUDGET = 1500
CHARS_PER_TOKEN = 4  # rough estimate; only used to decide when to truncate, not billed anywhere
OBSERVATIONS_PER_FIELD = 5  # `who` shows this many rows per field before pointing at the full dump

NO_MATCHES = "no matches"


def _layer_tag(layer: str) -> str:
    return f"({layer})"


def _note_link(note_path: str) -> str:
    return f"[[{note_path}]]"


def _position_key(row: dict) -> str:
    """Where in its own note a quote was written, as `chunk:offset`.

    Sits against the [[note]] citation because that's the scope it's valid
    in: two facts from the SAME note compare by this, facts from different
    notes compare by episode_order. Results already arrive in order, so
    this is for the caller who has to merge two separate answers into one
    chronology — the one case ordering alone can't serve.
    """
    position = row.get("position")
    if position is None:
        return ""
    return f" · {row.get('chunk_index') or 0}:{position}"


def _fact_line(fact: dict, quiet: bool) -> str:
    link = f"{_note_link(fact['note_path'])} {_layer_tag(fact['layer'])}{_position_key(fact)}"
    if quiet:
        return f"- {link}"
    return f"- \"{fact['quote']}\" — {link}"


def _fact_ref(fact: dict) -> str:
    """The fact's id, in the form `note_context` and `neighbors` take.

    A quote can be read and still be misunderstood — the note around it says
    what kind of text it is — so every rendered quote has to be re-askable.
    The id is the only handle for that: nothing else in a fact line can be
    turned back into one. Absent on a database built before ids were
    selected, where it renders as nothing at all.
    """
    fact_id = fact.get("id")
    return f" #f{fact_id}" if fact_id is not None else ""


def _dedup_facts(facts: list[dict], line_of) -> list[str]:
    """`_dedup` for lines that carry a fact id.

    The id is appended AFTER the dedup key is taken, never inside it: the
    extraction routinely emits the same entity+quote twice, and those two
    rows have different ids, so deduping on the finished line would stop
    collapsing them and every such pair would print twice.
    """
    seen: set[str] = set()
    out: list[str] = []
    for fact in facts:
        line = line_of(fact)
        if line in seen:
            continue
        seen.add(line)
        out.append(line + _fact_ref(fact))
    return out


def _dedup(items: list[str]) -> list[str]:
    """Drop repeat lines, keep order. The extraction often emits the same
    entity+quote twice in a row; collapsing identical rendered lines clears
    most of that without touching near-duplicates."""
    seen: set[str] = set()
    out: list[str] = []
    for it in items:
        if it not in seen:
            seen.add(it)
            out.append(it)
    return out


def _budget_lines(lines: list[str], already_truncated: bool, total: int | None = None, offset: int = 0) -> list[str]:
    """Enforces D4.1's ~1500-token cap on top of whatever the row limit
    already did — a handful of long quotes can blow the budget well under
    the limit. When `total` is known the truncation line reports it, so the
    reader can tell "3 more" from "300 more"."""
    kept: list[str] = []
    used = 0
    hit_budget = False
    for line in lines:
        cost = len(line) // CHARS_PER_TOKEN + 1
        if used + cost > TOKEN_BUDGET:
            hit_budget = True
            break
        kept.append(line)
        used += cost
    if hit_budget or already_truncated:
        if total is not None:
            shown = max(len(kept) - 2, 0)  # every list renderer opens with a title + blank line
            end = offset + shown
            where = f"{offset + 1}-{end} of {total}"
            # Not "use --limit": when the budget is what cut the page,
            # a bigger limit changes nothing and only offset can reach the rest.
            kept.append(f"… showing {where} — next page: offset {end}" if end < total else f"… showing {where}")
        else:
            more = len(lines) - len(kept) if hit_budget else None
            kept.append(f"… {more if more else 'more'} more result(s), use --limit" if more else "… more results, use --limit")
    return kept


def _candidates_lines(candidates: list[dict], name: str) -> list[str]:
    lines = [f"Multiple matches for \"{name}\":"]
    for c in candidates:
        meta = f"{c['fact_count']} fact(s)"
        la = c.get("last_appearance")
        if la:
            meta += f", last seen {_note_link(la['note_path'])}"
        lines.append(f"- {c['canonical_name']} ({c['kind']}) [id {c['id']}] — {meta}")
    return lines


def _early(result: dict, name: str | None) -> str | None:
    """The not-found / ambiguous text for the name-resolving commands, or
    ``None`` when ``result`` is a hit the caller should render itself."""
    if not result.get("found"):
        return NO_MATCHES
    if result.get("ambiguous"):
        return "\n".join(_candidates_lines(result["candidates"], name or ""))
    return None


def render_who(result: dict, name: str) -> str:
    early = _early(result, name)
    if early is not None:
        return early
    e = result["entity"]
    header = [f"# {e['canonical_name']} ({e['kind']})", ""]
    trailer = [f"Facts: {result['fact_count']}"]
    if result["last_appearance"]:
        la = result["last_appearance"]
        order = f" (episode {la['episode_order']})" if la["episode_order"] else ""
        trailer.append(f"Last appearance: {_note_link(la['note_path'])}{order}")

    lines = list(header)
    observations = result["observations"]
    if observations:
        lines.append("**Observations:**")
        # A heavily-merged entity accumulates dozens of near-duplicate rows
        # for one field (Каладвен has 51 `role` strings — "персонаж",
        # "персонажи", "главный персонаж"…). Show a handful per field and
        # send the reader to the full dump; keep a token-budget backstop in
        # case an entity has many distinct fields.
        per_field: dict[str, list[dict]] = {}
        for o in observations:
            per_field.setdefault(o["field"], []).append(o)
        spent = sum(len(x) // CHARS_PER_TOKEN + 1 for x in header + trailer)
        truncated = False
        for field, obs in per_field.items():
            for o in obs[:OBSERVATIONS_PER_FIELD]:
                suffix = f" — {_note_link(o['note_path'])}" if o["note_path"] else ""
                line = f"- {field}: {o['value']} {_layer_tag(o['layer'])}{suffix}"
                cost = len(line) // CHARS_PER_TOKEN + 1
                if spent + cost > TOKEN_BUDGET:
                    truncated = True
                    break
                lines.append(line)
                spent += cost
            if truncated:
                break
            if len(obs) > OBSERVATIONS_PER_FIELD:
                lines.append(f"… {len(obs) - OBSERVATIONS_PER_FIELD} more {field}, use --json")
        if truncated:
            lines.append("… more observations, use --json")
        lines.append("")
    lines += trailer
    return "\n".join(lines)


def render_facts(result: dict, name: str, *, quiet: bool = False) -> str:
    early = _early(result, name)
    if early is not None:
        return early
    items = _dedup_facts(result["facts"], lambda f: _fact_line(f, quiet))
    lines = [f"# Facts: {result['entity']['canonical_name']}", "", *items]
    return "\n".join(_budget_lines(lines, result["truncated"], result.get("total"), result.get("offset", 0)))


def _entity_matches(result: dict) -> list[str]:
    """Entities whose NAME matched, listed before the quote hits and kept
    visibly separate from them — these are not citations."""
    entities = result.get("entities") or []
    if not entities:
        return []
    lines = [f"**Entities whose name matches** ({len(entities)}):"]
    lines += [
        f"- {e['canonical_name']} ({e['kind']}) [id {e['id']}] — {e['fact_count']} fact(s)"
        for e in entities
    ]
    return lines + [""]


def render_search(result: dict, text: str, *, quiet: bool = False) -> str:
    if not result["results"] and not result.get("entities"):
        return NO_MATCHES
    all_terms = result.get("query_terms") or []

    def line_of(r: dict) -> str:
        link = f"{_note_link(r['note_path'])} {_layer_tag(r['layer'])}"
        prefix = f"{r['canonical_name']} ({r['kind']}): "
        matched = r.get("matched") or []
        # only worth showing when it explains the ranking — i.e. a partial hit
        hint = f"  ⟨{', '.join(matched)}⟩" if matched and len(matched) < len(all_terms) else ""
        body = f"\"{r['quote']}\" — {link}" if not quiet else link
        return f"- {prefix}{body}{hint}"

    items = _dedup_facts(result["results"], line_of)
    lines = [f"# Search: \"{text}\"", "", *_entity_matches(result), *items]
    return "\n".join(_budget_lines(lines, result["truncated"], result.get("total"), result.get("offset", 0)))


def render_list(result: dict, kind: str | None = None) -> str:
    if not result["results"]:
        return NO_MATCHES
    items = [
        f"- {r['canonical_name']} ({r['kind']}) [id {r['id']}] — {r['fact_count']} fact(s)"
        for r in result["results"]
    ]
    title = "# Entities" + (f" ({kind})" if kind else "")
    lines = [title, "", *_dedup(items)]
    return "\n".join(_budget_lines(lines, result["truncated"], result.get("total"), result.get("offset", 0)))


def render_related(result: dict, name: str) -> str:
    early = _early(result, name)
    if early is not None:
        return early
    if not result["results"]:
        return NO_MATCHES
    items = []
    for r in result["results"]:
        arrow = "->" if r["direction"] == "from" else "<-"
        link = f"{_note_link(r['note_path'])} {_layer_tag(r['layer'])}"
        items.append(f"- {r['nature']} {arrow} {r['other_name']} — {link}")
    lines = [f"# Related to {result['entity']['canonical_name']}", "", *_dedup(items)]
    return "\n".join(_budget_lines(lines, result["truncated"], result.get("total"), result.get("offset", 0)))


def render_threads(result: dict) -> str:
    if not result["results"]:
        return NO_MATCHES
    items = []
    for r in result["results"]:
        link = f"{_note_link(r['note_path'])} {_layer_tag(r['layer'])}" if r["note_path"] else ""
        # Only shown at all when explicitly asked for — and then marked,
        # because the quote behind it isn't in the note it cites.
        mark = " [unverified]" if r.get("verified") == 0 else ""
        items.append(f"- {r['canonical_name']} [{r['status'] or 'unknown'}]{mark} — {link}")
    lines = ["# Threads", "", *_dedup(items)]
    return "\n".join(_budget_lines(lines, result["truncated"], result.get("total"), result.get("offset", 0)))


def render_timeline(result: dict, name: str | None = None) -> str:
    early = _early(result, name)
    if early is not None:
        return early
    if not result["results"]:
        return NO_MATCHES
    items = []
    for r in result["results"]:
        link = f"{_note_link(r['note_path'])} {_layer_tag(r['layer'])}" if r["note_path"] else ""
        # An unplaced event comes from a note with no chapter numbering:
        # its order within its own document is known, its place in the
        # story isn't, and the marker says so rather than printing "None".
        marker = r["episode_order"] if r.get("placed", True) else "unplaced"
        items.append(f"- [{marker}] {r['canonical_name']} — {link}{_position_key(r)}")
    lines = ["# Timeline", "", *_dedup(items)]
    return "\n".join(_budget_lines(lines, result["truncated"], result.get("total"), result.get("offset", 0)))


def render_where(result: dict, name: str) -> str:
    early = _early(result, name)
    if early is not None:
        return early
    if not result["notes"]:
        return NO_MATCHES
    items = [f"- {_note_link(n['note_path'])} — {n['mentions']} mention(s)" for n in result["notes"]]
    lines = [f"# Where: {result['entity']['canonical_name']}", "", *_dedup(items)]
    return "\n".join(_budget_lines(lines, result["truncated"], result.get("total"), result.get("offset", 0)))


def _heading_trail(heading_path: list[str]) -> str:
    """The chain of headings the quote sits under.

    Printed on its own line for every entry, including the empty case, because
    this is the field the whole feature exists for: "Потенциальные сценарии"
    is what separates a planned scenario from a recorded event, and a missing
    line would read as an absent answer rather than "this note has no headings".
    """
    return " > ".join(heading_path) if heading_path else "(no enclosing heading)"


def _context_entry_lines(entry: dict) -> list[str]:
    fact_id = entry["fact_id"]
    if entry.get("error"):
        attempted = entry.get("attempted_path")
        where = f" — tried {attempted}" if attempted else ""
        path = f" [[{entry['path']}]]" if entry.get("path") else ""
        return [f"## fact {fact_id}: {entry['error']}{path}{where}", ""]

    lines = [f"## fact {fact_id} — {_note_link(entry['path'])} {_layer_tag(entry['layer'])}"]
    frontmatter = entry.get("frontmatter") or {}
    if frontmatter:
        lines.append("Frontmatter: " + ", ".join(f"{k}: {v}" for k, v in frontmatter.items()))
    if entry.get("frontmatter_error"):
        lines.append(f"Frontmatter could not be parsed: {entry['frontmatter_error']}")

    if not entry.get("quote_found"):
        # Which of the two this is changes what the reader should conclude, so
        # it is spelled out rather than left as a bare "not found".
        if entry.get("was_verified"):
            lines.append("The quote is NOT in this note any more — it was verbatim when the "
                         "database was built, so the note has been edited since and this fact "
                         "is no longer evidenced. Showing the start of the note instead.")
        else:
            lines.append("This fact was never a verbatim quote — the wording is the extractor's, "
                         "not the note's, so there is nothing to locate. Showing the start of "
                         "the note instead.")
    elif entry.get("match_count", 0) > 1:
        lines.append(f"The quote occurs {entry['match_count']} times in this note; every "
                     f"occurrence is below, none of them chosen over the others.")

    regions = entry.get("regions")
    if regions:
        for i, region in enumerate(regions, 1):
            lines += ["", f"### occurrence {i} — {_heading_trail(region['heading_path'])}",
                      f"({region['mode']})", "", region["text"]]
            if region["truncated"]:
                lines.append("… cut at the entry limit")
    else:
        lines += [f"Heading path: {_heading_trail(entry.get('heading_path') or [])}",
                  f"({entry.get('mode', 'section')})", ""]
        if entry.get("text"):
            lines.append(entry["text"])
        elif entry.get("truncated"):
            lines.append("… text withheld: the response budget was reached before this entry. "
                         "Ask for this id on its own.")
        if entry.get("text") and entry.get("truncated"):
            lines.append("… cut at the entry limit")
    return lines + [""]


def render_note_context(result: dict) -> str:
    """Note that this deliberately does NOT go through `_budget_lines`. Its
    budget is applied upstream in note_context.gather, in characters of note
    text (24,000 by default) rather than the ~1500-token cap the list
    renderers share — the whole point of the tool is to return more text than
    those, and a second cap here would silently cut what the first one
    already sized."""
    entries = result["entries"]
    lines = [f"# Note context ({len(entries)} fact(s))", ""]
    for entry in entries:
        lines += _context_entry_lines(entry)

    footer = []
    if result.get("duplicates_removed"):
        footer.append(f"{result['duplicates_removed']} duplicate id(s) were requested once.")
    if result.get("dropped"):
        footer.append(f"{result['dropped']} entr(ies) came back without text — the response "
                      f"budget ran out. Re-ask for those ids on their own.")
    return "\n".join(lines + footer).rstrip() + "\n"


def render_read_note(result: dict) -> str:
    end = result["offset"] + result["returned_chars"]
    lines = [f"# {result['path']}"]
    frontmatter = result.get("frontmatter") or {}
    if frontmatter:
        lines.append("Frontmatter: " + ", ".join(f"{k}: {v}" for k, v in frontmatter.items()))
    if result.get("frontmatter_error"):
        lines.append(f"Frontmatter could not be parsed: {result['frontmatter_error']}")
    lines += [f"Characters {result['offset']}–{end} of {result['total_chars']}", "", result["text"]]
    if end < result["total_chars"]:
        lines += ["", f"… {result['total_chars'] - end} character(s) left — next page: offset {end}"]
    return "\n".join(lines)


def render_neighbors(result: dict) -> str:
    if not result.get("found"):
        return f"no fact with id {result['fact_id']}"
    target = result["fact"]
    header = (
        f"{_note_link(result['note_path'])} {_layer_tag(target['layer'])}"
        f" — {result['total_in_note']} fact(s) extracted from this note"
    )
    lines = [f"# Around fact {target['id']}", "", header, ""]

    def line(row: dict, is_target: bool) -> str:
        # The target is marked rather than merely positioned in the middle:
        # at the start or end of a note there is nothing on one side, and an
        # unmarked list would leave the caller counting to find its own fact.
        marker = "**>**" if is_target else "-"
        return (f"{marker} {row['canonical_name']} ({row['kind']}): \"{row['quote']}\""
                f"{_position_key(row)}{_fact_ref(row)}")

    lines += [line(r, False) for r in result["before"]]
    lines.append(line(target, True))
    lines += [line(r, False) for r in result["after"]]
    return "\n".join(_budget_lines(lines, False))


def render_unexecuted(result: dict, name: str | None = None) -> str:
    early = _early(result, name)
    if early is not None:
        return early
    if not result["results"]:
        return NO_MATCHES
    items = [f"- {r['canonical_name']}: \"{r['quote']}\" — {_note_link(r['note_path'])}" for r in result["results"]]
    lines = ["# Unexecuted plans", "", *_dedup(items)]
    return "\n".join(_budget_lines(lines, result["truncated"], result.get("total"), result.get("offset", 0)))
