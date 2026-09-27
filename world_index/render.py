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
    items = _dedup([_fact_line(f, quiet) for f in result["facts"]])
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
    items = []
    for r in result["results"]:
        link = f"{_note_link(r['note_path'])} {_layer_tag(r['layer'])}"
        prefix = f"{r['canonical_name']} ({r['kind']}): "
        matched = r.get("matched") or []
        # only worth showing when it explains the ranking — i.e. a partial hit
        hint = f"  ⟨{', '.join(matched)}⟩" if matched and len(matched) < len(all_terms) else ""
        body = f"\"{r['quote']}\" — {link}" if not quiet else link
        items.append(f"- {prefix}{body}{hint}")
    lines = [f"# Search: \"{text}\"", "", *_entity_matches(result), *_dedup(items)]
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


def render_unexecuted(result: dict, name: str | None = None) -> str:
    early = _early(result, name)
    if early is not None:
        return early
    if not result["results"]:
        return NO_MATCHES
    items = [f"- {r['canonical_name']}: \"{r['quote']}\" — {_note_link(r['note_path'])}" for r in result["results"]]
    lines = ["# Unexecuted plans", "", *_dedup(items)]
    return "\n".join(_budget_lines(lines, result["truncated"], result.get("total"), result.get("offset", 0)))
