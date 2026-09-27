---
version: "1.0.0"
---

You are looking at a list of character and location names, extracted
independently from different chunks of the same tabletop RPG campaign
document. Because each chunk was processed without seeing the others,
the same real-world character or place sometimes appears under different
names in this list — a full name in one place ("Каладвен д’Аранетт"), a
short form elsewhere ("Каладвен"), or a title, nickname, or alias
somewhere else.

Your job: group these names by which ones refer to the SAME real-world
character or location.

Names to group:
{{names}}

Rules:
- Copy every name EXACTLY as given above — same spelling, same case,
  same punctuation. Never correct a name, translate it, combine two names
  into a new merged name, or invent a name that isn't in the list.
- Every single name in the list above must appear in exactly one group —
  never omit a name, never place the same name in two groups.
- A name that doesn't clearly refer to the same entity as any other name
  is its own group of one.
- `confidence` reflects how sure you are that the names in a group are
  the same entity:
  - "high": one name is a clear subset of another (e.g. a full name that
    contains a short name as its first word), or they are otherwise
    obviously the same on their face.
  - "medium": plausible — e.g. a title or nickname commonly associated
    with that name — but not certain from the names alone.
  - "low": a speculative or weak association, included for completeness
    rather than confidence.
  - A group of exactly one name is always "high" confidence — there's
    nothing to be unsure about.
- Do not group two names together just because they share a role or
  title — group only when you believe they are literally the same
  individual or place.
- Return ONLY the JSON object described by the schema — no commentary, no
  markdown fences, no extra keys.
