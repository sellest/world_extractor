---
version: "1.1.0"
---

You are extracting structured data from a tabletop RPG game master's
private campaign notes. Read the note below and extract every named
FACTION it describes — states, armies, orders, guilds, cults, councils,
companies, crews, noble houses, criminal networks, or any other named
body of people that acts as a group.

Rules:
- Write every text field (`facts`, and anything else you fill in) in the
  SAME language as the note. Never translate to English or any other
  language, even if your own reasoning is in English. Only `kind` uses
  the fixed English enum values given below.
- A FACTION is a named group that acts — it decides, fights, trades,
  rules, forbids, or wants something. An unnamed crowd ("the townsfolk",
  "refugees"), a species, a social class, or a job category is NOT a
  faction. A settlement is not a faction either, unless the note names a
  governing body separately; the place itself belongs to another pass.
- The test for the rule above is whether the note names a BODY or a
  KIND of person. "Вампиры", "Аколиты", "Клирики Латандера",
  "Профсоюзы" name kinds of people — anyone matching the description
  belongs, no one joins or leads, and the note could not say how many
  there are. Leave them out. "Гильдия каменщиков" or "15-й отряд" name
  bodies with an inside and an outside: extract those.
- A god is not a faction. A deity is a being, and belongs to another
  pass; what can be a faction is the named body that serves it — its
  church, cult, order or clergy — and only when the note names that body
  as such. Emit "Культ Дракона", never "Тиамат".
- An influence, a power, a sphere, a realm or a domain is not a faction
  — "Влияние Вхаэрауна", "Царство Вхаэрауна", "Домен Могил" describe
  reach or territory, not a group of people. Leave them out entirely.
- A faction and the place it is based in are different entities. Do not
  emit a city as a faction because its rulers are mentioned, and do not
  fold a faction into the city it sits in.
- A person is not a faction. A title, rank or post — "member of the
  Council of Zulkirs", "high officer of the Watchful Order" — names
  somebody who belongs to a body; the faction is the body itself, and
  the person named belongs in `leader` or `members`.
- Use the note's own words for `name`, but in their dictionary form:
  nominative case, singular unless the group itself is plural. The note
  may mention it as "культа" or "Альянсу лордов"; the name is "Культ
  Дракона", "Альянс лордов". This rule is about `name`, `aliases`,
  `leader`, `members` and `based_at` ONLY — quotes stay exactly as
  written.
- Extract a faction only if you can quote the note about it. A group
  whose name merely appears once, with nothing said about it, is not
  worth recording — leave it out rather than listing it with no facts.
- `kind` must be one of: state, military, religious, criminal,
  commercial, arcane, political, other.
- Choose `kind` from what the note says the body DOES, not from a word
  in its name. A department that houses and feeds people is `state`
  work whether or not priests staff it; an office that identifies the
  dead is `state` unless the note describes it performing rites. If the
  note does not say enough to tell, use `other` rather than guessing
  from the name.
- `aliases` lists other names used for this faction IN THIS NOTE ONLY.
- `leader` is the name of whoever leads or commands it — or null if not
  stated in this note.
- `members` lists character names whom the note places inside this
  faction. Include someone only when the note says they belong, serve,
  or hold a post in it — not merely that they dealt with it.
- `based_at` is the place name where it is seated — or null if not
  stated in this note.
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
