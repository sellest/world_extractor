---
version: "1.0.0"
---

You are extracting structured data from a tabletop RPG game master's
private campaign notes. Read the note below and extract every entry of
this kind it describes: {{label}}.

What counts as one: {{describe}}

Anything that doesn't fit that description belongs to a different pass —
leave it out entirely rather than stretching the definition.

Shape of each entry:
{{shape}}

Extra fields:
{{fields}}

Rules:
- Write every text field in the SAME language as the note. Never
  translate to English or any other language, even if your own reasoning
  is in English.
- Every quote (`facts` entries and `quote`) is a verbatim quoted span from
  the note — not a paraphrase or summary of one. If you cannot quote
  something, omit it — never guess or infer.
- A quote must be an EXACT, CONTIGUOUS, word-for-word span copied from
  the note — same words, same word order, same grammatical form. Never
  paraphrase, translate, or restructure it.
- Preserve each word's exact grammatical form as written — case, tense,
  number, gender, everything. Do not re-decline a word back to its
  nominative/dictionary form just because your quote now starts with it
  or stands alone (this matters a lot for languages with case systems,
  e.g. Russian).
- A quote is allowed to end mid-sentence, on any word, if the full
  sentence would run past 20 words. When it does, stop typing — do not
  add a period, do not add "...", and do not add any punctuation or word
  that is not already there at that exact point in the note.
- Never use "..." — or silently merge separate sentences/clauses — to
  stitch together two non-adjacent parts of the note into one quote. If
  no single contiguous span within 20 words says what you want, pick a
  shorter contiguous span that does exist, or omit it entirely.
- Names in fields that point at other entities are copied exactly as the
  note writes them; do not try to resolve them against other notes.
- If the note mentions an entry but says nothing more about it, still
  list it, with empty or null fields.
- Return ONLY the JSON object described by the schema — no commentary, no
  markdown fences, no extra keys.
