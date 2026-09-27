"""
D3 — query layer. Pure functions over a sqlite3.Connection: no
formatting, no I/O beyond the DB. cli.py turns these into Markdown.

Name resolution is exact-normalized-alias-match only (see
CAMPAIGN_INDEX_SPEC.md's non-goals: no fuzzy matching, no embeddings).
`search` is the one full-text, substring-style lookup — everything else
resolves a name or it doesn't.
"""
from __future__ import annotations

import sqlite3

from .build import normalize_name


_FTS_OPERATORS = {"OR", "AND", "NOT", "NEAR"}


def _fts_token(tok: str) -> str:
    """One bareword as an FTS5 string literal: `"tok"`, with an embedded `"`
    doubled and a trailing `*` kept outside the quotes as a prefix match.
    Quoting is what makes an apostrophe (Талас'Энары), a hyphen or a colon
    a plain character instead of an FTS5 syntax error."""
    prefix = tok.endswith("*")
    body = tok[:-1] if prefix else tok
    return '"' + body.replace('"', '""') + '"' + ("*" if prefix else "")


def _query_terms(text: str) -> list[str]:
    """The bare words `_fts_query` would OR together — lowercased, trailing
    `*` dropped — or `[]` when the caller used explicit FTS syntax we
    shouldn't second-guess. Used to re-rank OR results by how many of the
    words a quote actually contains."""
    stripped = text.strip()
    if '"' in stripped or any(t in _FTS_OPERATORS for t in stripped.split()):
        return []
    return [(t[:-1] if t.endswith("*") else t).lower() for t in stripped.split()]


def _fts_query(text: str, *, force_escape: bool = False) -> str:
    """Turn a user string into an FTS5 MATCH expression.

    Bare space-separated words are ANDed by FTS5, so "what do we know about
    X Y Z" quietly returns nothing unless every word shares a quote — we
    OR-join them instead, each word quoted so punctuation can't crash the
    parser. A caller who reached for real FTS syntax (a "quoted phrase" or
    an OR/AND/NOT/NEAR operator) gets it passed through untouched — unless
    `force_escape`, the retry path for when that raw expression was itself
    a syntax error."""
    stripped = text.strip()
    if not force_escape and ('"' in stripped or any(t in _FTS_OPERATORS for t in stripped.split())):
        return stripped
    tokens = stripped.split()
    if not tokens:
        return '""'
    return " OR ".join(_fts_token(t) for t in tokens)


def resolve_name(
    conn: sqlite3.Connection, name: str, kind: str | None = None, layer: str | None = None,
) -> list[sqlite3.Row]:
    """Every entity whose alias set contains this name, exact match after
    normalization. More than one row back means the name is ambiguous —
    callers must surface all candidates, never guess.

    `layer` narrows to entities that actually appear in that layer (via a
    fact, observation or relation tagged with it). Because each journal
    builds its own entities, this is what tells the canon-layer "Элдрион
    Касра" apart from the account-layer one when the bare name hits both."""
    key = normalize_name(name)
    sql = (
        "SELECT DISTINCT e.id, e.canonical_name, e.kind FROM entities e "
        "JOIN aliases a ON a.entity_id = e.id WHERE a.normalized = ?"
    )
    params: list = [key]
    if kind:
        sql += " AND e.kind = ?"
        params.append(kind)
    if layer:
        sql += _APPEARS_IN_LAYER
        params += [layer, layer, layer, layer]
    return conn.execute(sql, params).fetchall()


def resolve_by_id(conn: sqlite3.Connection, entity_id: int, kind: str | None = None) -> sqlite3.Row | None:
    """Direct primary-key lookup — the counterpart to resolve_name for
    picking one specific candidate out of an ambiguous result. who/facts/
    related/where/timeline's disambiguation output prints `[id N]` next to
    every candidate; pass that back as `id` to skip re-resolving the name
    (and its ambiguity) entirely."""
    sql = "SELECT id, canonical_name, kind FROM entities WHERE id = ?"
    params: list = [entity_id]
    if kind:
        sql += " AND kind = ?"
        params.append(kind)
    return conn.execute(sql, params).fetchone()


def _position_column(conn: sqlite3.Connection) -> str:
    """`position`, or a NULL stand-in for a database built before the
    column existed.

    Recording where in a note a fact was written is additive: an older
    database simply doesn't know, and must still answer. Selecting the
    column unconditionally turned every query against one into
    "no such column: position" — a crash, for a feature that has nothing
    to say about that data.
    """
    columns = {row[1] for row in conn.execute("PRAGMA table_info(facts)")}
    return "position" if "position" in columns else "NULL AS position"


def _has_verified(conn: sqlite3.Connection, table: str = "facts") -> bool:
    """Whether this database records whether a quote was found verbatim.
    Databases built before it simply don't know, and must still answer."""
    return "verified" in {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def _has_inferred(conn: sqlite3.Connection) -> bool:
    """Whether this database marks entities that exist only because
    something referenced them. Databases built before it don't, and must
    still answer — they simply show everything, as they always did."""
    return "inferred" in {row[1] for row in conn.execute("PRAGMA table_info(entities)")}


def _exclude_inferred(conn: sqlite3.Connection, include: bool, alias: str = "e") -> str:
    """A WHERE fragment (leading AND) hiding reference-only entities.

    An entity nothing was extracted about carries no facts, and there are
    thousands of them — inflected forms of a name the relationships pass
    wrote differently, plus everyone that pass mentioned and the characters
    pass never covered. They're real enough to keep as edge endpoints, but
    they drown out enumeration, so they're out unless asked for."""
    if include or not _has_inferred(conn):
        return ""
    return f" AND {alias}.inferred = 0"


def _verified_expr(conn: sqlite3.Connection, alias: str = "") -> str:
    """An expression yielding the verified flag — a literal 1 on a
    database built before the column existed, so it composes inside
    MIN()/SELECT the same way either way."""
    prefix = f"{alias}." if alias else ""
    return f"{prefix}verified" if _has_verified(conn) else "1"


def _resolve(
    conn: sqlite3.Connection, name: str | None, id: int | None, kind: str | None, layer: str | None,
) -> list[sqlite3.Row]:
    """Shared entry point for every name-resolving query below: `id`, when
    given, always wins over `name` and can never come back ambiguous (it's
    a primary key) — that's what makes it useful for finishing a
    disambiguation instead of re-triggering one."""
    if id is not None:
        row = resolve_by_id(conn, id, kind=kind)
        return [row] if row else []
    if name is None:
        raise ValueError("one of name or id is required")
    return resolve_name(conn, name, kind=kind, layer=layer)


def _last_appearance(conn: sqlite3.Connection, entity_id: int) -> dict | None:
    row = conn.execute(
        "SELECT note_path, episode_order FROM facts WHERE entity_id = ? "
        "ORDER BY episode_order IS NULL, episode_order DESC LIMIT 1",
        (entity_id,),
    ).fetchone()
    return dict(row) if row else None


def _ambiguous(conn: sqlite3.Connection, candidates: list[sqlite3.Row]) -> dict:
    """Ambiguous-name payload — each candidate carries a fact count and its
    last appearance so the caller can tell the entities apart instead of
    guessing between bare ids."""
    return {
        "found": True, "ambiguous": True,
        "candidates": [
            {
                **dict(c),
                "fact_count": conn.execute(
                    "SELECT COUNT(*) FROM facts WHERE entity_id = ?", (c["id"],)
                ).fetchone()[0],
                "last_appearance": _last_appearance(conn, c["id"]),
            }
            for c in candidates
        ],
    }


def who(
    conn: sqlite3.Connection, name: str | None = None, id: int | None = None,
    layer: str | None = None, kind: str | None = None,
) -> dict:
    candidates = _resolve(conn, name, id, kind, layer)
    if not candidates:
        return {"found": False}
    if len(candidates) > 1:
        return _ambiguous(conn, candidates)

    entity = candidates[0]
    observations = conn.execute(
        "SELECT field, value, layer, note_path FROM observations WHERE entity_id = ? ORDER BY field", (entity["id"],)
    ).fetchall()
    fact_count = conn.execute("SELECT COUNT(*) FROM facts WHERE entity_id = ?", (entity["id"],)).fetchone()[0]
    return {
        "found": True, "ambiguous": False,
        "entity": dict(entity),
        "observations": [dict(o) for o in observations],
        "fact_count": fact_count,
        "last_appearance": _last_appearance(conn, entity["id"]),
    }


def _page(rows: list, limit: int, offset: int) -> tuple[list, bool]:
    """One page of rows, and whether anything follows it. Paging exists
    because render.py's token budget can end a page well short of `limit`:
    without an offset the rest of a long list would be unreachable no
    matter how high the limit went."""
    return rows[offset:offset + limit], len(rows) > offset + limit


def facts_for(
    conn: sqlite3.Connection, name: str | None = None, id: int | None = None,
    layer: str | None = None, limit: int = 20, since: str | None = None,
    kind: str | None = None, offset: int = 0,
) -> dict:
    candidates = _resolve(conn, name, id, kind, layer)
    if not candidates:
        return {"found": False}
    if len(candidates) > 1:
        return _ambiguous(conn, candidates)

    entity = candidates[0]
    # `id` is selected so the renderer can print it: it is what note_context
    # and neighbors are addressed by, and nothing else in the output can be
    # turned back into one.
    sql = (f"SELECT id, quote, note_path, chunk_index, {_position_column(conn)}, layer, episode_order, "
           "COUNT(*) OVER() AS _total FROM facts WHERE entity_id = ?")
    params: list = [entity["id"]]
    if layer:
        sql += " AND layer = ?"
        params.append(layer)
    if since:
        sql += " AND episode_order >= ?"
        params.append(since)
    # Within one note every fact shares an episode_order, so chunk order
    # and then position within the chunk are what put them in the order
    # they were written. NULLs last: an unverified quote has no position.
    sql += (" ORDER BY episode_order IS NULL, episode_order, note_path, "
            "chunk_index, position IS NULL, position LIMIT ? OFFSET ?")
    params.append(limit + 1)  # +1: cheap way to know if there's more than `limit`
    params.append(offset)
    rows = conn.execute(sql, params).fetchall()
    total = rows[0]["_total"] if rows else 0
    facts = [{k: r[k] for k in r.keys() if k != "_total"} for r in rows[:limit]]
    return {
        "found": True, "ambiguous": False, "entity": dict(entity),
        "facts": facts, "truncated": len(rows) > limit, "total": total, "offset": offset,
    }


# An entity "appears in" a layer if anything tagged with that layer points
# at it. Spelled out once: resolve_name and search_names both need it.
_APPEARS_IN_LAYER = (
    " AND e.id IN ("
    "SELECT entity_id FROM facts WHERE layer = ? "
    "UNION SELECT entity_id FROM observations WHERE layer = ? "
    "UNION SELECT from_entity_id FROM relations WHERE layer = ? "
    "UNION SELECT to_entity_id FROM relations WHERE layer = ?)"
)


# Every column `neighbors` reports, for the target fact and its neighbours
# alike. The entity name is joined in because it is what makes a neighbour
# readable: a bare quote from the note next door says little about who it
# was extracted about.
def _fact_row_sql(conn: sqlite3.Connection) -> str:
    return (
        f"SELECT f.id, f.quote, f.note_path, f.chunk_index, {_position_column(conn)}, "
        "       f.layer, f.episode_order, e.canonical_name, e.kind "
        "FROM facts f JOIN entities e ON e.id = f.entity_id "
    )


def neighbors(conn: sqlite3.Connection, fact_id: int, n: int = 3) -> dict:
    """The `n` facts extracted immediately before and after this one from the
    same note, in document order.

    Often enough on its own, and an order of magnitude cheaper than returning
    text: if the facts either side of "stabbed her in the back" mention an
    illusion, the question the quote raised is answered without opening a
    file. Touches no filesystem at all — this is a query over data already
    stored.

    Document order within one note is (chunk_index, position): every fact
    from a note shares an episode_order, so nothing else orders them. `id`
    is the final tiebreak, which matters more than it looks — an unverified
    quote has no position at all, and without it those facts would shuffle
    between calls and the target could not be located in its own sequence.
    """
    row_sql = _fact_row_sql(conn)
    target = conn.execute(row_sql + "WHERE f.id = ?", (fact_id,)).fetchone()
    if target is None:
        return {"found": False, "fact_id": fact_id}

    rows = conn.execute(
        row_sql + "WHERE f.note_path = ? "
        "ORDER BY f.chunk_index, position IS NULL, position, f.id",
        (target["note_path"],),
    ).fetchall()
    ordered = [dict(r) for r in rows]
    idx = next(i for i, r in enumerate(ordered) if r["id"] == fact_id)
    return {
        "found": True,
        "fact": dict(target),
        "note_path": target["note_path"],
        "before": ordered[max(0, idx - n):idx],
        "after": ordered[idx + 1:idx + 1 + n],
        "total_in_note": len(ordered),
    }


def search_names(
    conn: sqlite3.Connection, terms: list[str], kind: str | None = None,
    layer: str | None = None, limit: int = 20, include_inferred: bool = False,
) -> list[dict]:
    """Entities whose own name or one of their aliases contains a query term.

    The FTS index covers fact quotes only, so a name that never appears
    verbatim inside a quote is unreachable by search — "Лотар" would miss
    "Валасраэ Лотари" entirely, and a date written into an event's name is
    invisible. This is a plain substring match, not FTS: it matches inside
    a word, which is what a partial name needs.

    It runs against aliases.normalized — lowercased in Python at build
    time — because SQLite's own lower() and LIKE fold ASCII only, and would
    silently be case-sensitive for Cyrillic.
    """
    terms = [normalize_name(t).rstrip("*") for t in terms]
    terms = [t for t in terms if t]
    if not terms:
        return []

    where = " OR ".join("a.normalized LIKE ?" for _ in terms)
    sql = (
        "SELECT DISTINCT e.id, e.canonical_name, e.kind, "
        "       (SELECT COUNT(*) FROM facts WHERE entity_id = e.id) AS fact_count "
        f"FROM entities e JOIN aliases a ON a.entity_id = e.id WHERE ({where})"
    )
    params: list = [f"%{t}%" for t in terms]
    sql += _exclude_inferred(conn, include_inferred)
    if kind:
        sql += " AND e.kind = ?"
        params.append(kind)
    if layer:
        sql += _APPEARS_IN_LAYER
        params += [layer, layer, layer, layer]

    rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
    for row in rows:
        name = normalize_name(row["canonical_name"])
        row["matched"] = [t for t in terms if t in name]
    # Most query words matched first; among equals the shortest name, which
    # is the one the query came closest to being all of.
    rows.sort(key=lambda r: (-len(r["matched"]), len(r["canonical_name"])))
    return rows[:limit]


def search(conn: sqlite3.Connection, text: str, kind: str | None = None, layer: str | None = None,
           limit: int = 20, offset: int = 0, include_inferred: bool = False) -> dict:
    sql = (
        "SELECT f.id, f.quote, f.note_path, f.layer, f.episode_order, e.canonical_name, e.kind, "
        "       COUNT(*) OVER() AS _total "
        "FROM facts_fts JOIN facts f ON f.id = facts_fts.rowid JOIN entities e ON e.id = f.entity_id "
        "WHERE facts_fts MATCH ?"
    )
    tail = ""
    tail_params: list = []
    if kind:
        tail += " AND e.kind = ?"
        tail_params.append(kind)
    if layer:
        tail += " AND f.layer = ?"
        tail_params.append(layer)
    tail += " ORDER BY rank LIMIT ?"

    terms = _query_terms(text)
    rerank = len(terms) > 1
    # For an OR query, bm25 alone lets a quote that hits one common word many
    # times outrank one that hits three of the four words — so pull a wide
    # bm25 pool and re-sort it by how many distinct query words each quote
    # contains. A single-term (or explicit-syntax) query keeps plain bm25.
    fetch = max(limit * 20, 500) if rerank else limit + offset + 1

    def run(match_expr: str) -> list[sqlite3.Row]:
        return conn.execute(sql + tail, [match_expr, *tail_params, fetch]).fetchall()

    try:
        rows = run(_fts_query(text))
    except sqlite3.OperationalError:
        # a raw "quoted"/operator expression was itself invalid FTS5 —
        # fall back to the escaped bag-of-words form so a stray quote or
        # dash never crashes the query
        rows = run(_fts_query(text, force_escape=True))

    total = rows[0]["_total"] if rows else 0
    results = [{k: r[k] for k in r.keys() if k != "_total"} for r in rows]
    if rerank:
        for res in results:
            q = res["quote"].lower()
            res["matched"] = [t for t in terms if t in q]
        results.sort(key=lambda res: -len(res["matched"]))  # stable: bm25 order within a tier
    page, more = _page(results, limit, offset)
    return {"results": page, "truncated": more or total > len(results), "total": total, "offset": offset,
            "query_terms": terms,
            # Reported alongside the quote hits, not merged into them: an
            # entity match is "this thing is called that", a quote match is
            # "someone wrote that". Conflating them would cite a name as if
            # it were a source.
            "entities": search_names(conn, terms, kind=kind, layer=layer, limit=limit,
                                     include_inferred=include_inferred)}


def related(
    conn: sqlite3.Connection, name: str | None = None, id: int | None = None, depth: int = 1,
    limit: int = 20, layer: str | None = None, kind: str | None = None, offset: int = 0,
) -> dict:
    depth = min(depth, 2)  # spec: depth 2 permitted but capped
    candidates = _resolve(conn, name, id, kind, layer)
    if not candidates:
        return {"found": False}
    if len(candidates) > 1:
        return _ambiguous(conn, candidates)

    entity = candidates[0]

    def one_hop(entity_ids: list[int]) -> list[sqlite3.Row]:
        placeholders = ",".join("?" * len(entity_ids))
        return conn.execute(
            f"SELECT r.nature, r.quote, r.note_path, r.layer, "
            f"       CASE WHEN r.from_entity_id IN ({placeholders}) THEN r.to_entity_id ELSE r.from_entity_id END AS other_id, "
            f"       CASE WHEN r.from_entity_id IN ({placeholders}) THEN 'from' ELSE 'to' END AS direction "
            f"FROM relations r WHERE r.from_entity_id IN ({placeholders}) OR r.to_entity_id IN ({placeholders})",
            entity_ids * 4,
        ).fetchall()

    hop1 = one_hop([entity["id"]])
    rows = list(hop1)
    if depth == 2:
        seen_ids = {entity["id"]} | {r["other_id"] for r in hop1}
        hop2_ids = [i for i in {r["other_id"] for r in hop1} if i not in {entity["id"]}]
        if hop2_ids:
            hop2 = [r for r in one_hop(hop2_ids) if r["other_id"] not in seen_ids]
            rows.extend(hop2)

    names = {
        row["id"]: row["canonical_name"]
        for row in conn.execute(
            f"SELECT id, canonical_name FROM entities WHERE id IN ({','.join('?' * len({r['other_id'] for r in rows}))})",
            list({r["other_id"] for r in rows}),
        ).fetchall()
    } if rows else {}

    results = [
        {"other_name": names.get(r["other_id"], "?"), "nature": r["nature"], "direction": r["direction"],
         "quote": r["quote"], "note_path": r["note_path"], "layer": r["layer"]}
        for r in rows
    ]
    page, more = _page(results, limit, offset)
    return {"found": True, "ambiguous": False, "entity": dict(entity),
            "results": page, "truncated": more, "total": len(results), "offset": offset}


def threads(conn: sqlite3.Connection, status: str | None = None, stale_since: str | None = None,
            limit: int = 20, offset: int = 0, include_unverified: bool = False) -> dict:
    """Open questions, plot hooks and debts.

    A thread's quote IS its evidence — "this is unresolved" with a quote
    that isn't in the note it cites says nothing. So by default a thread
    whose quote failed verbatim verification is left out; pass
    `include_unverified` to see them (they stay in the database either
    way, and are marked as unverified when shown)."""
    verified = _verified_expr(conn, "f")
    sql = (
        "SELECT e.id, e.canonical_name, "
        "       (SELECT value FROM observations WHERE entity_id = e.id AND field = 'status') AS status, "
        "       (SELECT f.note_path FROM facts f WHERE f.entity_id = e.id ORDER BY f.episode_order IS NULL, f.episode_order LIMIT 1) AS note_path, "
        "       (SELECT f.episode_order FROM facts f WHERE f.entity_id = e.id ORDER BY f.episode_order IS NULL, f.episode_order LIMIT 1) AS episode_order, "
        "       (SELECT f.layer FROM facts f WHERE f.entity_id = e.id LIMIT 1) AS layer, "
        f"       (SELECT MIN({verified}) FROM facts f WHERE f.entity_id = e.id) AS verified "
        "FROM entities e WHERE e.kind = 'thread'"
    )
    rows = conn.execute(sql).fetchall()
    filtered = [dict(r) for r in rows]
    if not include_unverified:
        # MIN over the thread's facts: a thread with no verified quote at
        # all is the one being dropped, not one that merely has a weak
        # second citation.
        filtered = [r for r in filtered if r["verified"] != 0]
    if status:
        filtered = [r for r in filtered if r["status"] == status]
    if stale_since:
        filtered = [r for r in filtered if (r["episode_order"] or "") <= stale_since]
    filtered.sort(key=lambda r: (r["episode_order"] is not None, r["episode_order"]))
    page, more = _page(filtered, limit, offset)
    return {"results": page, "truncated": more, "total": len(filtered), "offset": offset}


def _written_order(row: dict) -> tuple:
    """Placed events first by chapter, then — for facts sharing one note,
    which is every fact a single document produced — by chunk and by where
    in the chunk the quote was written."""
    return (
        not row["placed"],
        row["episode_order"] or "",
        row["note_path"] or "",
        row["chunk_index"] if row["chunk_index"] is not None else -1,
        row["position"] if row["position"] is not None else -1,
    )


def timeline(
    conn: sqlite3.Connection, from_: str | None = None, to: str | None = None, entity: str | None = None,
    entity_id: int | None = None, limit: int = 50, layer: str | None = None, kind: str | None = None,
    offset: int = 0,
) -> dict:
    entity_filter_id = None
    if entity or entity_id is not None:
        candidates = _resolve(conn, entity, entity_id, kind, layer)
        if not candidates:
            return {"found": False}
        if len(candidates) > 1:
            return _ambiguous(conn, candidates)
        entity_filter_id = candidates[0]["id"]

    # One subquery, not four: every column describes the SAME earliest
    # fact, so picking each independently could mix one fact's note with
    # another's position.
    earliest = (
        f"SELECT note_path, episode_order, chunk_index, {_position_column(conn)}, layer FROM facts "
        "WHERE entity_id = e.id "
        "ORDER BY episode_order IS NULL, episode_order, note_path, "
        "         chunk_index, position IS NULL, position LIMIT 1"
    )
    sql = (
        "SELECT DISTINCT e.id, e.canonical_name, "
        f"       (SELECT note_path FROM ({earliest})) AS note_path, "
        f"       (SELECT episode_order FROM ({earliest})) AS episode_order, "
        f"       (SELECT chunk_index FROM ({earliest})) AS chunk_index, "
        f"       (SELECT position FROM ({earliest})) AS position, "
        f"       (SELECT layer FROM ({earliest})) AS layer "
        "FROM entities e WHERE e.kind = 'event'"
    )
    if entity_filter_id is not None:
        sql += " AND e.id IN (SELECT from_entity_id FROM relations WHERE to_entity_id = :eid UNION SELECT to_entity_id FROM relations WHERE from_entity_id = :eid)"
    rows = conn.execute(sql, {"eid": entity_filter_id}).fetchall()
    filtered = [dict(r) for r in rows]

    # A note outside the numbered chapters has no episode_order, which
    # used to mean it vanished from the timeline entirely — the whole
    # story, for anyone who doesn't number their folders. Such events are
    # kept, ordered among themselves by note and by where in the note they
    # were written, and reported as unplaced so nothing claims to know
    # where they belong.
    for row in filtered:
        row["placed"] = row["episode_order"] is not None
    if from_ or to:
        # An explicit range is a question about placed events only.
        filtered = [r for r in filtered if r["placed"]]
        if from_:
            filtered = [r for r in filtered if r["episode_order"] >= from_]
        if to:
            filtered = [r for r in filtered if r["episode_order"] <= to]

    filtered.sort(key=_written_order)
    page, more = _page(filtered, limit, offset)
    return {"found": True, "ambiguous": False, "results": page,
            "truncated": more, "total": len(filtered), "offset": offset}


def where(
    conn: sqlite3.Connection, name: str | None = None, id: int | None = None,
    limit: int = 20, layer: str | None = None, kind: str | None = None, offset: int = 0,
) -> dict:
    candidates = _resolve(conn, name, id, kind, layer)
    if not candidates:
        return {"found": False}
    if len(candidates) > 1:
        return _ambiguous(conn, candidates)

    entity = candidates[0]
    rows = conn.execute(
        "SELECT note_path, COUNT(*) AS mentions FROM facts WHERE entity_id = ? GROUP BY note_path "
        "ORDER BY mentions DESC",
        (entity["id"],),
    ).fetchall()
    notes = [dict(r) for r in rows]
    page, more = _page(notes, limit, offset)
    return {"found": True, "ambiguous": False, "entity": dict(entity),
            "notes": page, "truncated": more, "total": len(notes), "offset": offset}


def unexecuted(conn: sqlite3.Connection, entity: str | None = None, entity_id: int | None = None,
               limit: int = 20, offset: int = 0) -> dict:
    """plan facts with no corresponding canon/account fact for the
    same entity. Always empty in practice right now — nothing in this
    corpus is tagged `plan` (see CAMPAIGN_INDEX_SPEC.md's layer mapping
    decision) — implemented for real so it degrades to a clean "no
    matches" rather than being missing entirely."""
    entity_filter_id = None
    if entity or entity_id is not None:
        candidates = _resolve(conn, entity, entity_id, None, None)
        if not candidates:
            return {"found": False}
        if len(candidates) > 1:
            return _ambiguous(conn, candidates)
        entity_filter_id = candidates[0]["id"]

    sql = (
        "SELECT DISTINCT e.id, e.canonical_name, f.quote, f.note_path FROM facts f "
        "JOIN entities e ON e.id = f.entity_id WHERE f.layer = 'plan' "
        "AND f.entity_id NOT IN (SELECT entity_id FROM facts WHERE layer IN ('canon', 'account'))"
    )
    params: list = []
    if entity_filter_id is not None:
        sql += " AND e.id = ?"
        params.append(entity_filter_id)
    rows = conn.execute(sql, params).fetchall()
    results = [dict(r) for r in rows]
    page, more = _page(results, limit, offset)
    return {"found": True, "ambiguous": False, "results": page,
            "truncated": more, "total": len(results), "offset": offset}


def list_entities(
    conn: sqlite3.Connection, kind: str | None = None, layer: str | None = None, limit: int = 100,
    offset: int = 0, include_inferred: bool = False,
) -> dict:
    """Every entity, optionally filtered by kind and/or layer — for
    enumerating what exists (every character name, every event, …) without
    already knowing a name to look up. Reads straight from `entities`
    rather than going through resolve_name/aliases, so it works
    regardless of a kind's own alias handling. Each row's `id` can be
    passed as `id`/`entity_id` to who/facts/related/where/timeline to
    resolve it directly."""
    sql = (
        "SELECT e.id, e.canonical_name, e.kind, "
        "       (SELECT COUNT(*) FROM facts WHERE entity_id = e.id) AS fact_count "
        "FROM entities e"
    )
    where_clauses: list[str] = []
    params: list = []
    if kind:
        where_clauses.append("e.kind = ?")
        params.append(kind)
    if layer:
        where_clauses.append(
            "e.id IN ("
            "SELECT entity_id FROM facts WHERE layer = ? "
            "UNION SELECT entity_id FROM observations WHERE layer = ? "
            "UNION SELECT from_entity_id FROM relations WHERE layer = ? "
            "UNION SELECT to_entity_id FROM relations WHERE layer = ?)"
        )
        params += [layer, layer, layer, layer]
    if where_clauses:
        sql += " WHERE " + " AND ".join(where_clauses)
    inferred_clause = _exclude_inferred(conn, include_inferred)
    if inferred_clause:
        sql += (" WHERE" + inferred_clause[4:]) if not where_clauses else inferred_clause
    sql += " ORDER BY e.canonical_name COLLATE NOCASE"
    rows = conn.execute(sql, params).fetchall()
    results = [dict(r) for r in rows]
    page, more = _page(results, limit, offset)
    return {"results": page, "truncated": more, "total": len(results), "offset": offset}
