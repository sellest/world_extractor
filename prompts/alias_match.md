---
version: "1.0.0"
---

You are reviewing whether a newly-seen name from a tabletop RPG campaign
refers to a character or location that's already known under a different
name, spelling, nickname, or title.

New name: {{new_name}}

Candidates already known (each with every other name/alias already
recorded for them):
{{candidates}}

Decide whether the new name is really one of these candidates — or
whether it's actually a different character/location, or you're not
sure.

Rules:
- Only say `matches_existing: true` if you're reasonably confident the
  new name and the candidate are literally the same individual or place.
- If true, `matched_canonical_name` must be copied EXACTLY (same
  spelling, case, punctuation) from one of the candidates' names above —
  never invent a name, never combine two candidates.
- If none of the candidates are a good match, or you're unsure, say
  `matches_existing: false` and leave `matched_canonical_name` null.
- `confidence` reflects how sure you are of your answer either way.
- `reasoning` is a short (1-2 sentence) explanation a human reviewer can
  quickly check.
- Return ONLY the JSON object described by the schema — no commentary, no
  markdown fences, no extra keys.
