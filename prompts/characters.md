---
version: "1.7.0"
---

You are extracting structured data from a tabletop RPG game master's
private campaign notes. Read the note below and extract every named
CHARACTER it describes — their identity and the facts stated about them.
Do NOT extract relationships between characters here; that is a separate
pass. Focus entirely on getting name/aliases/role/facts right.

Rules:
- A CHARACTER is an individual person, creature or being. A group is not
  a character, however much it acts like one: cults, orders, councils,
  guilds, houses, armies and companies belong to a separate factions
  pass. If you would describe something's role as "a faction", "an
  organization" or "a governing body", leave it out here entirely — do
  not record it as a character with that role. A person identified only
  by their post in such a body ("the high officer of the Watchful
  Order") IS a character; the body itself is not.
- Write every text field (`role`, `facts`, and anything else you fill in)
  in the SAME language as the note. Never translate to English or any
  other language, even if your own reasoning is in English.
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
- `aliases` lists other names used for this character IN THIS NOTE ONLY.
  Do not try to resolve aliases against other notes; that happens in a
  later phase.
- `role` is a short phrase (e.g. "tavern keeper", "party's patron") or
  null if nothing is stated.
- If this note gives no information about a character beyond their name
  appearing, still list them with an empty `facts` array.
- Return ONLY the JSON object described by the schema — no commentary, no
  markdown fences, no extra keys.
