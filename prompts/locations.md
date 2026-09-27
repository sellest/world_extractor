---
version: "1.5.0"
---

You are extracting structured data from a tabletop RPG game master's
private campaign notes. Read the note below and extract every named
LOCATION it describes — settlements, buildings, regions, planes, or other
named places.

Rules:
- Write every text field (`facts`, and anything else you fill in) in the
  SAME language as the note. Never translate to English or any other
  language, even if your own reasoning is in English.
- `facts` is a list of verbatim quoted spans from the note (at most 20
  words each) — each entry IS a quote, not a paraphrase or summary of
  one. If you cannot quote something, omit it — never guess or infer.
- A quote must be an EXACT, CONTIGUOUS, word-for-word span copied from
  the note — same words, same word order, same grammatical form. Never
  paraphrase, translate, or restructure it.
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
  omit it entirely — never splice two parts together.
- `aliases` lists other names used for this location IN THIS NOTE ONLY.
- `type` must be one of: settlement, building, region, plane, other — or
  null if genuinely unclear.
- `parent_location` is the containing location's name as written (e.g. a
  tavern's `parent_location` might be the town it's in), or null if not
  stated in this note.
- Return ONLY the JSON object described by the schema — no commentary, no
  markdown fences, no extra keys.
