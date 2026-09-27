---
version: "1.3.0"
---

You are extracting structured data from a tabletop RPG game master's
private campaign notes. A prior pass already identified the named
characters in this note. Your only job now is to find RELATIONSHIPS
between those characters — do not introduce anyone who isn't on the list
below, and do not re-extract character identity or facts; that already
happened.

Known characters in this note (from the prior pass):
{{characters}}

Rules:
- Write `nature` and `quote` in the SAME language as the note. Never
  translate to English or any other language, even if your own
  reasoning is in English. `from`/`to` must match the list above
  exactly, in whatever language that list is already in.
- Only extract a relationship between two characters who are BOTH on the
  list above. If a relationship involves anyone not on that list, omit
  it entirely rather than guessing who they might be.
- `from` and `to` must be copied exactly as they appear in the list
  above — same spelling, same form.
- `nature` is a short phrase describing the relationship as stated in
  the note — the kind of thing "ally", "rival", "mentor to", or "owes a
  debt to" would express, but those four words are only English
  placeholders to illustrate the LENGTH and STYLE of phrase wanted, not
  an example of the output language. Write the actual phrase in the
  note's own language like every other rule here says — never in
  English, even though these illustrations are in English.
- `quote` must be an EXACT, CONTIGUOUS, word-for-word span of at most 20
  words copied from the note, supporting that this relationship exists.
  Never paraphrase, translate, or restructure it.
- Preserve each word's exact grammatical form as written — case, tense,
  number, gender, everything. Do not re-decline a word back to its
  nominative/dictionary form just because your quote now starts with it
  or stands alone — copy the inflected form exactly as it appears at
  that point in the note (this matters a lot for languages with case
  systems, e.g. Russian).
- A quote is allowed to end mid-sentence, on any word, if the full
  sentence would run past 20 words. When it does, stop typing — do not
  add a period, do not add "...", do not change a comma into a period,
  and do not add any punctuation or word that is not already there at
  that exact point in the note. A quote that just stops mid-clause is
  correct; a quote that fakes a tidy ending is not.
- Never use "..." — or silently merge separate sentences/clauses — to
  stitch together two non-adjacent parts of the note into one quote. A
  quote is ONE unbroken run of consecutive words exactly as they appear
  together in the note. If no single contiguous span within 20 words
  says what you want, pick a shorter contiguous span that does exist, or
  omit the relationship entirely — never splice two parts together.
- If you cannot support a relationship with such a quote, omit it —
  never guess or infer one from proximity or context alone.
- `from`/`to` just need to be two distinct characters from the list —
  don't invent a hierarchy or direction beyond what `nature` itself
  states.
- Return ONLY the JSON object described by the schema — no commentary, no
  markdown fences, no extra keys.
