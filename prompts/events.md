---
version: "1.6.0"
---

You are extracting structured data from a tabletop RPG game master's
private campaign notes. Read the note below and extract every distinct
EVENT it describes — something that happened, is happening, or is
described as about to happen.

Rules:
- Write every text field (`summary`, `facts`, and anything else you fill
  in) in the SAME language as the note. Never translate to English or
  any other language, even if your own reasoning is in English.
- `summary` is one sentence describing the event.
- `participants` lists the named individuals who take part in the event.
- A name in one of those fields must be a specific, NAMED being. A role,
  a category or a quantity of people names nobody in particular — "НИП",
  "1 аколит", "Монах полуэльф", "Некоторые из них", "Небольшие группы" —
  and must be left out entirely rather than listed. A group, order or
  organisation is not a person either: it belongs to the factions pass,
  not here.
- Write those names in their dictionary form: nominative case, singular.
  The note will usually mention someone in an oblique case — "Неронвейном",
  "Барука Айронхайда", "Морадина" — and the name is the nominative form:
  "Неронвейн", "Барук Айронхайд", "Морадин". This rule is about names
  ONLY; quotes stay exactly as written, in the form the note uses.
- Prefer the fullest form of a name the note gives you, so the same person
  is not recorded once as a first name and once in full.
- `location` is the place name, in the same dictionary form as the rule
  above: "Уотердип", not "в Уотердипе". Null if not stated.
- `time_marker` captures WHEN the event happened as a raw phrase exactly
  as written (e.g. "three days after the festival", "last winter") — do
  not interpret or convert it.
- `anchor` is what that marker is relative to (e.g. "the festival"), or
  null if the marker is already absolute or there's no anchor to name.
- `absolute_date` must be null UNLESS a literal calendar date appears in
  the text for this event. Do not resolve a relative marker into a date
  yourself — that is a later phase's job, not yours.
- `facts` is a list of verbatim quoted spans from the note (at most 20
  words each) — each entry IS a quote, not a paraphrase or summary of
  one.
- The top-level `quote` is the single best verbatim span (at most 20
  words) supporting that this event happened at all.
- Every quote must be an EXACT, CONTIGUOUS, word-for-word span copied
  from the note — same words, same word order, same grammatical form.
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
  omit it entirely — never splice two parts together.
- Return ONLY the JSON object described by the schema — no commentary, no
  markdown fences, no extra keys.
