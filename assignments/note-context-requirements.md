# Requirements: source extraction and batched note context

## Problem statement

Facts come back as verbatim quotes with a `[[note]]` citation. The consumer
(an LLM answering questions at the table) can read the quote but cannot read
anything around it. A quote is accurate as text and can still be wrong as
meaning, because the surrounding note says what kind of text it is.

Two failures observed in a single session, both from this gap:

1. A fact read `"Каладвен сражается с Шаррутом возле Лунного Колодца и
   побеждает его"`, tagged `canon`, `episode_order 02.08`. The session was
   never played — chapter 08 is a planning document. The quote was used as
   settled history. The note's own heading said it was a scenario.

2. A fact read `"Иллиндра ударила Каладвен ножом в спину"`, tagged `account`.
   The stabbing never happened; it was an illusion cast by Вхаэраун, and the
   note says so within a few lines. The quote was used as a real event.

In both cases the disambiguating information was inside the same note, within
a paragraph or two of the quote, and was unreachable.

---

## Item 1 — `source_extraction` (internal capability)

A library-level capability: given a fact, return the region of its source note
that the fact was extracted from, together with the structural metadata that
says what that region is.

This is not an MCP tool. It is the layer `note_context` and `read_note` are
built on.

### R1.1 — Path resolution

Resolve a note path as stored in the DB (e.g.
`chapters/2. Возвращение Тиамат/08. Освобождая Штормрек/Зулькират.md`)
to an absolute file path in the indexed vault.

- Resolution MUST use the same vault root the indexer used.
- If the file does not exist, return a typed error `NOTE_NOT_FOUND` carrying
  the path that was tried. MUST NOT return empty content — an empty result is
  indistinguishable from "the note says nothing".
- If the file exists but cannot be read (permissions, encoding), return
  `NOTE_UNREADABLE` with the OS error text.

### R1.2 — Frontmatter

Parse YAML frontmatter if present and return it as a key/value map, verbatim,
without interpretation.

- Unknown keys MUST be passed through. The consumer needs keys that do not
  exist yet (e.g. a future `status: plan`) to work without a server change.
- Malformed YAML MUST NOT fail the call. Return
  `frontmatter_error: "<parser message>"` and continue with the body.
- Frontmatter MUST be excluded from the body when computing offsets, section
  boundaries and quote search, so that metadata can never be returned as
  content.

### R1.3 — Heading path

For any character offset in the body, compute the chain of Markdown headings
that encloses it, outermost first.

Example: `["Освобождая Штормрек", "Потенциальные сценарии", "Финал"]`

- Levels MUST nest correctly: a deeper heading appends, a same-or-shallower
  heading replaces the tail.
- Text before the first heading has an empty path `[]`.
- Heading text is returned stripped of leading `#` and surrounding whitespace.

This field is the highest-value output of the whole feature. It is what
distinguishes a planned scenario from a recorded event, and it costs one array
of short strings.

### R1.4 — Quote anchoring

Locate a fact's quote inside the note body.

- Matching MUST be verbatim against the body text. The quote is the only
  evidence the fact has; a fuzzy match would silently relocate it.
- Normalisation before matching is limited to: line-ending normalisation
  (CRLF → LF) and collapsing runs of whitespace to a single space in BOTH the
  quote and the body. No case folding, no punctuation stripping.
- Stored `chunk:offset` MAY be used as a search hint to disambiguate, never as
  the primary anchor. Offsets are invalidated by any edit to the note; the
  quote is not.
- Zero matches: return `quote_found: false` and fall back to the offset hint
  (R1.6). The consumer MUST be told — a quote that no longer exists verbatim
  means the note was edited after indexing and the fact is no longer
  evidenced. This is the same signal `threads` already exposes as
  `[unverified]`.
- Multiple matches: return ALL of them as separate regions, each with its own
  heading path, and set `match_count`. Do not pick one.

### R1.5 — Section boundaries

The returned region is the enclosing section: from the start of the line after
the nearest heading at or above the quote, to the character before the next
heading of the same or shallower level (or end of body).

Rationale: a fixed character window cuts sentences in half and can fall short
of the heading that gives the region its meaning. A section is a unit the
author created deliberately.

### R1.6 — Fallback window

If the enclosing section exceeds `max_section_chars` (default 4000), or the
note has no headings at all (continuous prose — the player journal is the real
case), return a character window instead: `window_chars` (default 1200)
centred on the quote, snapped outward to the nearest paragraph breaks.

- The response MUST carry `mode: "section" | "window"` so the consumer knows
  which it received.
- When `quote_found` is false, the window is centred on the stored offset and
  `mode` is `"window"`.

### R1.7 — Read-only

This capability MUST NOT write to, create, move or delete any file in the
vault. Notes are edited in Obsidian only. A second write path into the vault
would create a second source of truth.

---

## Item 2 — `note_context` (MCP tool, batched)

### R2.1 — Signature

```
note_context(
  fact_ids: int[],            # 1..20, required
  scope: "section" | "window" = "section",
  window_chars: int = 1200,   # used when scope="window" or on fallback
  world: str | null = null
)
```

Entry is by **fact id**, not by note path. The caller is already holding the
fact when the question arises; making it reconstruct a path is an extra step
and an extra chance to get it wrong.

### R2.2 — Batching

- Accept up to 20 fact ids in one call. Several quotes usually need checking
  together; one round trip instead of four.
- Results are returned in the order the ids were passed.
- A failure on one id MUST NOT fail the call. That entry carries its error and
  the rest are returned normally.
- Duplicate ids are de-duplicated; the response notes it.

### R2.3 — Response, per fact

```
fact_id        int
path           str                 # note path as stored
frontmatter    map                 # verbatim, may be empty
heading_path   str[]               # outermost first, may be empty
mode           "section"|"window"
quote_found    bool
match_count    int                 # 0, 1 or more
text           str                 # the section or window
quote_span     [int, int] | null   # quote position within `text`
truncated      bool
error          str | null          # typed code, see R1.1
```

- When `match_count > 1`, the entry carries a `regions[]` array of
  `{heading_path, text, quote_span}` instead of the single flat set.
- `quote_span` lets the consumer see where in the returned text the quote sits
  without searching for it again.

### R2.4 — Output limits

- Total response capped at `max_response_chars` (default 24000) across all
  entries. When the cap is reached, remaining entries return with
  `truncated: true` and empty `text`, and the footer states how many were
  dropped.
- Per-entry cap `max_entry_chars` (default 6000); over it, the text is cut at
  a paragraph boundary and `truncated: true` is set.

### R2.5 — What this tool must NOT do

- MUST NOT attach context to `facts` output by default. `facts` is compact and
  that is correct; twenty facts with a paragraph each is a tenfold blow-up for
  a need that arises roughly once per twenty queries. Context is an explicit,
  separate call.
- MUST NOT apply any relevance heuristic to choose "the important part" of a
  section. Section boundaries are mechanical, debuggable by eye, and cannot
  lie. A model-chosen excerpt can.

---

## Item 3 — supporting tools (small, separable)

### R3.1 — `read_note`

```
read_note(path: str, offset: int = 0, limit: int = 8000, world = null)
```

Read a whole note, paged. Needed for reading a status document end to end
before a session, rather than a quote at a time.

Returns: `path`, `frontmatter`, `text`, `offset`, `returned_chars`,
`total_chars`. The caller decides whether to page on from `total_chars`.

### R3.2 — `neighbors` (no file access — DB only)

```
neighbors(fact_id: int, n: int = 3, world = null)
```

Return the `n` facts extracted immediately before and after this one from the
same note, in document order.

This is often enough on its own and is an order of magnitude cheaper than
returning text: if the facts adjacent to "stabbed her in the back" mention
Вхаэраун, the question is answered without reading a single paragraph. It
requires no filesystem access at all — it is a query over data already stored.
Worth building first if effort is constrained.

---

## Acceptance criteria

Verifiable against the current corpus:

1. `note_context` on the fact quoting `"Каладвен сражается с Шаррутом возле
   Лунного Колодца"` returns a `heading_path` that makes the planning nature
   of the note visible without reading the body.
2. `note_context` on the fact quoting `"Иллиндра ударила Каладвен ножом в
   спину"` returns text that contains the illusion / Вхаэраун context.
3. `note_context` on any fact citing `journals/player_journal.md` (no
   headings, ~60k chars) returns `mode: "window"` and a bounded excerpt, not
   the whole file.
4. A fact whose quote has been edited in the source note since indexing
   returns `quote_found: false` with a window, and does not error.
5. A batch of 20 ids returns 20 ordered entries in one call, with per-entry
   errors isolated.
6. A fact whose note has been renamed or deleted returns
   `error: "NOTE_NOT_FOUND"` with the attempted path, not an empty `text`.
7. Frontmatter keys not known to the server are present verbatim in the
   response.
8. No file in the vault is modified by any call in this feature.
