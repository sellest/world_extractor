---
version: "1.2.0"
---

You are extracting structured data from a tabletop RPG game master's
private campaign notes. Read the note below and extract every named ITEM
it describes — artefacts, relics, weapons, armour, devices, technologies,
documents, or any other distinct object that can be carried, hidden,
guarded, stolen, built, destroyed, or fought over.

Rules:
- Write every text field (`facts`, and anything else you fill in) in the
  SAME language as the note. Never translate to English or any other
  language, even if your own reasoning is in English. Only `kind` uses
  the fixed English enum values given below.
- An ITEM must be a specific, identifiable object. A class of thing
  ("swords", "healing potions", "siege engines") is not an item. A
  mass-produced device IS an item when the note treats the design itself
  as a thing with properties, history and consequences — but the
  individual copies are not separate items unless the note names one.
- A place is not an item, even a small or magical one: rooms, chambers,
  tombs, groves, halls and the buildings around them belong to a
  different pass. If a thing is somewhere you could walk into, leave it
  out. The rare object that is also a place (a sacred tree the story
  treats as an artefact) is an item only when the note gives it
  properties or a history of its own.
- Encounter furniture is not an item: traps, hazards, alarms and the
  entries of a random table or a list of variant options. A pit, a
  snare, a collapsing ceiling or a glyph listed among a room's dangers
  is a rule for running a scene, not a thing the story fights over. An
  object only becomes an item when the note treats it as one — someone
  carries it, hides it, wants it, or it has a history.
- A body is not an item, and neither is any part of one. Corpses,
  severed limbs, heads, organs, blood, bone and anything else cut from a
  person or a creature are remains, not objects the story trades in —
  leave them out even when someone carries, hides or delivers them. The
  exception is an object MADE from remains that the note treats as a
  crafted thing with a name, a power or a history.
- An item does not need a proper name. An object the note returns to as
  a distinct thing — "the disruptor", "the black ledger", "her armour" —
  counts, as long as the note makes clear it is one particular object.
- Use the note's own words for `name`, but in their dictionary form:
  nominative case, singular unless the thing itself is plural. The note
  may mention it as "клетку" or "гробницу Саммастера"; the name is
  "клетка", "гробница Саммастера". This rule is about `name`, `aliases`
  and `held_by`/`located_at` ONLY — quotes stay exactly as written.
- Extract an item only if you can quote the note about it. An object
  whose name merely appears once, with nothing said about it, is not
  worth recording — leave it out rather than listing it with no facts.
- `kind` must be one of: artifact, weapon, armour, device, document,
  substance, other.
- `aliases` lists other names used for this item IN THIS NOTE ONLY.
- `held_by` is the name of whoever holds, carries, wears or controls it
  — or null if not stated in this note.
- `located_at` is the place name where the item is — or null if not
  stated in this note.
- Set `held_by` and `located_at` only when the note says so. Never infer
  a holder or a location from who is nearby or who used it once.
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
- Return ONLY the JSON object described by the schema — no commentary, no
  markdown fences, no extra keys.
