# World Index CLI guide

Read [the shared query instructions](instructions.md) for the rules on evidence,
citations, layers, and interpretation. This guide provides CLI usage and worked
examples. Example names, counts, and corpus statistics describe a sample campaign;
they are not assumptions about other registered worlds. MCP clients receive the
shared instructions from the server and use its tool schemas for parameters.

## Running it

From the repo root, with the venv active (or prefix the command with `uv run`):

```
python -m world_index.cli <subcommand> [NAME|TEXT] [flags]
```

The database comes from the world registry: with one world
registered it's used automatically, with several pass `--world NAME`
(or `--db PATH` for a database that isn't registered). Flags work before
*or* after the subcommand.

**Layers** — every fact/relation/observation carries one:

| layer          | source                          |
| -------------- | ------------------------------- |
| `canon`        | GM notes — what is true         |
| `account`      | Player journal — what the players recorded or believe |
| `plan`         | planned developments           |
| `reference`    | published setting material           |

One entity, both layers: a character described in the GM notes *and* in a
player journal is a single entity whose facts carry different layers. So
`facts "X"` gives you everything anyone wrote about X, and `--layer canon`
narrows it to what is actually true.

**Trust follows the layer.** An `account` fact is evidence that someone wrote
or believes it, not that it happened. When the two layers disagree, say so —
"the notes say X; the players' journal claims Y" — rather than merging them
into one answer.

**Kinds:** `character`, `location`, `item`, `faction`, `event`.

**Paging** — a page can end well short of `--limit` because of the token cap;
the footer says where it stopped and which `--offset` continues from there.

## Disambiguation

A bare name usually hits more than one entity:

```
$ python -m world_index.cli who "Каладвен"
Multiple matches for "Каладвен":
- Каладвен из Талас'Энары (character) [id 22] — 533 fact(s), last seen [[chapters/09. Пробуждение/Статус мира.md]]
- Каладвен (location) [id 525] — 14 fact(s), last seen [[chapters/09. Пробуждение/Что знают родители.md]]
- Каладвен д’Аранетт (character) [id 4827] — 62 fact(s), last seen [[full_document.md]]
```

Each candidate carries its fact count and last appearance, so the choice is
usually clear from the output alone. Candidates are different entities that
merely share a name — a character and a location, or two people with the same
name — never the canon and account sides of one thing, which are always one
entity. Re-run with `--kind` (character vs location) to
narrow to one, **or** re-run with `--id` (the number shown in `[id N]`) to pick
that exact candidate directly — `who`, `facts`, `related`, and `where` all take
`--id` instead of the name argument. If a name is still ambiguous after both,
report the candidates to the user — never pick one silently.

## Browsing without a name

`list` enumerates entities instead of requiring a name up front — every
character, every event, everything of one `--kind`, or the whole corpus. Each
row shows `[id N]`, useful for finding an entity to then pass to `who`/`facts`
via `--id`:

```
$ python -m world_index.cli list --kind faction --limit 5
# Entities (faction)

- Культ Дракона (faction) [id 118] — 3 fact(s)
- Арфисты (faction) [id 119] — 7 fact(s)
… showing 1-5 of 41 — next page: offset 5
```

Flags: `--kind`, `--layer`, `--limit`, `--offset`.

## Subcommands

### who — identity card

```
$ python -m world_index.cli who "Юкка Сарасти" --layer canon
# Юкка Сарасти (character)

Layer: canon
**Observations:**
- role: древний протовампир
- role: ancient vampire ally
… 46 more role, use --json

Facts: 43
Last appearance: [[chapters/09. Пробуждение/Статус ключевых персонажей.md]] (episode 09)
```

Identical field/value observations within one layer collapse, retaining their
source links. The cap counts distinct values, not duplicate rows. Observations
are capped per field — `--json` for the full list (MCP: `who(..., as_json=true)`). `who "NAME"`
can be replaced with `who --id N` to resolve an entity directly (e.g. one
picked from `list` or an earlier ambiguous result) instead of by name.

### facts — every quote about an entity, in the order it was written

```
$ python -m world_index.cli facts "Элдрион Касра" --layer canon --limit 3
# Facts: Элдрион Касра
Layer: canon

## [[chapters/03. Элланиатский Разлом/01. Последствия/Состояние Каладвен.md]]
- "Магические чувства Элдриона обнаруживают следы разложения Элланиата на Каладвене" #f4471
- "Элдрион закрывает разлом" #f4472
… showing 1-3 of 61 — next page: offset 3
```

Flags: `--id N` (instead of the name argument), `--layer`, `--kind`,
`--since EPISODE` (e.g. `--since 05.00`), `--limit`, `--offset`, `--positions`.
Facts come back in the order they were written: chapter order across notes (the
chapter number is in the note path, `chapters/03. …`), and within a single note
the order the quotes appear in the document. `--since` filters on chapter order.

`--positions` (MCP: `positions=true`) adds `· 3:1511`, a `chunk:offset`
sort key, to each quote. It is hidden by default. **It is only
comparable within the same note** — a larger key means later in *that* document;
two different notes are compared by chapter instead. You do not need it to read
one answer, which is already ordered; it's there to merge several answers into
one chronology. Facts whose quote the model paraphrased can't be located, carry
no key, and sort last.

The offset is into the normalized *chunk*, not the file, so it cannot be used
to seek into a note — use `note-context` for that.

Chunks follow the note's own headings and a size budget (2,500 characters as of
the 2026-09-26 re-extraction), whichever cuts first, so most notes of any length
are several chunks.

The `#f4471` at the end of a line is the **fact id**. Pass it to `neighbors` or
`note-context` when a quote needs checking against the note it came from.

### search — fact quotes and entity names (Cyrillic works)

```
$ python -m world_index.cli search "филактерий Саммастер" --limit 3
# Search: "филактерий Саммастер"

- Тэрн «Громовержец» Хорнблейд (character): "Филактерий Саммастера может многому научить нас…" — [[chapters/01. Совет Глубоководья/05. Второе собрание - После Саммастера/О Высоком Лесе.md]] (canon)
… showing 1-3 of 41 — next page: offset 3
```

Two things are searched. **Entity names** come first, in their own block —
a substring match on the name and its aliases, so `Лотар` finds
`Валасраэ Лотари` and a date written into an event's name is findable. They are
matches on *what something is called*, not citations, which is why they are
listed apart from the quotes; to see what is actually known about one, follow up
with `who`/`facts` using the `[id N]` shown. **Fact quotes** follow, via FTS.

A search that returns only name matches is a real answer, not an empty one — it
means nothing was *written* using that word, but something is *named* with it.

Bare multi-word queries are OR-joined automatically, each word quoted so an
apostrophe or dash can't break the query. Results are ordered by relevance:
quotes matching more of the query words rank first, and a line that hit only
some of them is tagged `⟨word, word⟩` so you can see why it ranked where it did.
For a strict phrase use `'"..."'`; `OR`/`AND`/`NOT`/`NEAR` and `prefix*` pass
through untouched (and skip the re-ranking). Flags: `--kind`, `--layer`,
`--limit`, `--offset`.

### related — relationship edges (depth 1 or 2)

```
$ python -m world_index.cli related "Юкка Сарасти" --layer canon --limit 4
# Related to Юкка Сарасти
Layer: canon

## [[chapters/07. Трон из Пепла и Костей/05. Возвращение из комплекса/Юкка Сарасти.md]]
- союзник с личными мотивами -> Каладвен из Талас'Энары
- стремится сохранить баланс -> Королева драконов
… showing 1-N of M — next page: offset N
```

Flags: `--id N` (instead of the name argument), `--depth 1|2` (default 1),
`--layer`, `--kind`, `--limit`, `--offset`. Locations carry no relation edges —
`related` on a place returns nothing.

Relationships are grouped by note and layer, preserving arrow direction.
One shared layer is stated in the response header. With mixed layers, each
note has separate `### Layer: canon` / `### Layer: account` groups. Exact
duplicates within one layer collapse across notes, with additional sources
shown as `also [[note]]`; different quotes or directions remain separate. Paging offsets
count source rows, including collapsed duplicates, not headings.

### timeline — events in reading order

```
$ python -m world_index.cli timeline --from 03.00 --to 03.99 --limit 4
# Timeline

- [03.01] Прорыв в Элланиат и участие Каладвена — [[chapters/03. Элланиатский Разлом/01. Последствия/Вопросы для свидетеля в суде.md]] (canon)
- [03.01] Битва с аватаром Вхаэрауна — [[…]] (canon)
… showing 1-N of M — next page: offset N
```

`episode_order` is derived from `chapters/` folder numbering — it is **chapter
order, not a calendar**. The notes track no dates.

A note outside `chapters/` has no episode_order at all. Those events are tagged
`[unplaced]` and ordered among themselves by where in their document they were
written. For a world kept as one long document rather than numbered chapters,
that *is* the whole timeline.

Which call to make depends on the world. Where notes are numbered chapters,
scope it (`--from 03.00 --to 03.99`) to answer "what happened in chapter N" — the
unfiltered call is a wall of `[00]` archive events. Where they aren't, the
unfiltered call is the only useful one: a `--from`/`--to` range asks about
chapter-placed events only and so excludes every `[unplaced]` event.

Flags: `--from`, `--to`, `--entity NAME` (or `--entity-id N` instead), `--layer`,
`--kind`, `--limit`, `--offset`, `--positions`.

### where — which notes mention an entity most

```
$ python -m world_index.cli where "Элдрион Касра" --layer canon --limit 4
# Where: Элдрион Касра

- [[characters/02. 15-й разведотряд/Элдрион Касра.md]] — 16 mention(s)
- [[chapters/07. Трон из Пепла и Костей/04. Освобождая друзей/02. Состояние пленников.md]] — 9 mention(s)
… showing 1-N of M — next page: offset N
```

Flags: `--id N` (instead of the name argument), `--layer`, `--kind`, `--limit`, `--offset`.

### neighbors — what was recorded either side of one fact

```
$ python -m world_index.cli neighbors 25728 -n 1 --positions
# Around fact 25728

[[chapters/2. Возвращение Тиамат/08. Освобождая Штормрек/Зулькират.md]] (canon) — 103 fact(s) extracted from this note

- Шаррут (character): "Финальная схватка с Шаррут происходит возле Лунного Колодца" · 2:248 #f6034
**>** Каладвен сражается с Шаррутом … (event): "Финальная схватка с Шаррут происходит возле Лунного Колодца в скрытой пещере под островом." · 2:248 #f25728
- Каладвен сражается с Шаррутом … (event): "Финальная схватка …" · 2:248 #f25730
```

The facts extracted just before and after this one **from the same note**, in
document order, with the target marked `**>**`. Flags: `-n N` (how many each
side, default 3), `--positions` (optional sort keys; MCP: `positions=true`).

Reach for this first when a quote reads oddly: it touches no files and the
neighbouring facts usually settle what kind of text the quote is. Only when they
don't is `note-context` worth the tokens.

### note-context — the part of the note a quote came from

```
$ python -m world_index.cli note-context 533
# Note context (1 fact(s))

## fact 533 — [[chapters/…/03. Потенциальные сценарии штурма.md]] (canon)
Frontmatter: id: 1bb3cd10…, type: chapters, name: Потенциальные сценарии штурма, finished: True, Order number: 3
Heading path: Потенциальные сценарии штурма > Chapter content > Сценарий 1: Идти напролом (полный штурм)
(section)

Каладвен штурмует крепость во всеоружии, полагаясь на грубую силу…
```

**This is how you tell a recorded event from a planned one.** The quote alone
cannot say which it is; `Heading path: … > Сценарий 1` can. Takes up to 20 fact
ids at once — batch them, it is one round trip either way.

Flags: `--scope section|window` (default `section`), `--window-chars N`
(default 1200), `--vault PATH` (override the world's own vault root).

Reading the output:

- **`(section)` vs `(window)`** — a section is the author's own unit, bounded by
  their headings. A window is a bounded excerpt, used when the section runs past
  4,000 characters or the note has no headings at all. The line always says
  which you got.
- **`Heading path`** — outermost first; `(no enclosing heading)` when the quote
  sits above the first one. An entry wrapped in asterisks
  (`**Событие 3: Раскрытие плана**`) is an all-bold line the author used as a
  separator rather than a `#` heading — usually a heading in all but syntax,
  but read it as the weaker signal of the two.
- **quote no longer in the note** — the entry says so instead of showing a
  location. If the quote *was* verbatim at build time, the note has been edited
  since and that fact is no longer evidenced; if it never was, the wording is
  the extractor's own. The two are reported differently, and they mean
  different things.
- **several occurrences** — every one comes back as its own `occurrence N` with
  its own heading path. None is picked as the real one; that is deliberate.
- **withheld entries** — a big batch can exhaust the 24,000-character response
  budget. Those entries still name their note and say the text was withheld;
  re-ask for them on their own.

### read-note — a whole note, paged

```
$ python -m world_index.cli read-note "chapters/…/03. Потенциальные сценарии штурма.md" --chars 200
# chapters/…/03. Потенциальные сценарии штурма.md
Frontmatter: id: 1bb3cd10…, type: chapters, name: Потенциальные сценарии штурма
Characters 0–200 of 12127

# Потенциальные сценарии штурма
## Chapter content
###### Сценарий 1: Идти напролом (полный штурм)
…
… 11927 character(s) left — next page: offset 200
```

For reading a document end to end — a chapter plan or a status note before a
session — rather than a quote at a time. `path` is the note path as printed
inside any `[[link]]`. Flags: `--chars N` (page size, default 8000), `--offset N`
(where to start), `--vault PATH`.

`--chars`, not `--limit`: the shared `--limit` counts rows and defaults to 20.

### unexecuted — plan facts with no matching canon fact

```
$ python -m world_index.cli unexecuted
no matches
```

Returns no matches when no unmatched plan-layer facts exist. Flags: `--entity NAME`
(or `--entity-id N` instead).

## Global flags

**Exact duplicates in Markdown:** `who` collapses equal field/value/layer
observations; `facts` collapses equal quote/layer rows even across notes;
`neighbors` also compares the entity name and kind and always retains the
requested target id; `related` compares the nature, direction, other entity,
quote and layer. Different layers are never collapsed together. All source
links are retained. Deduplication is scoped to the current returned page;
stored rows, raw JSON, counts, and paging offsets stay unchanged.
For `facts` and `neighbors`, `--positions` preserves distinct document
positions, so repeated text at different positions remains separate when
merging answers into a chronology.

- `--json` — raw dict instead of Markdown; use to get an entity's full
  observation list, or to script.
- `--limit N` — default 20. Output is also capped at ~1500 tokens, and that cap
  usually trips first: with 1334 events, `--limit 500` still returns ~44 lines,
  and raising the limit further changes nothing.
- `--offset N` — skip the first N results. The last line reports the window
  actually shown and the offset to continue from — `… showing 1-44 of 1581 —
  next page: offset 44` — so repeat the call with `--offset 44` (desktop app:
  `offset=44`) to walk a long list. `Y` is the true match count, so you can
  tell "3 more" from "300 more".
- `--positions` — include chunk:offset keys in `facts`, `timeline`, and
  `neighbors` only when merging separate answers into one chronology.
- `--quiet` — drop quote text, keep the `[[link]]` and layer. (With quotes
  gone, several facts from the same note collapse to one line.)
- `--world NAME` — which registered world to query.
- `--db PATH` — a database file directly, registered or not.

## Managing worlds

Everything the dashboard does to a world is a command too, so an agent can do
it. The dashboard's "Update world" button runs `update` itself.

| Command | Does |
| --- | --- |
| `key --provider anthropic\|openai [--name N]` | saves an API key, read from stdin or a hidden prompt (never from an argument); `--list` shows the saved keys' names, `--test` checks the key in use by listing its models (free) |
| `model [--provider P --model M]` | shows or sets the model every extraction uses (saved in `config.local.yaml`); `--list` asks the provider which models the key reaches (free). Changing it re-extracts every note on the next update (paid) |
| `check` | whether everything is set up: settings, model, key, worlds, chat apps; exit code 0 only when all is in place. No model call |
| `worlds` | lists registered worlds, whether each is built, and how its last update ended |
| `create NAME --notes DIR --out DIR [--source DIR=LAYER]` | registers a world (`--replace` to overwrite one) |
| `edit NAME [--notes DIR] [--out DIR] [--no-move]` | points a world at other folders, keeping its extra sources. The results folder holds the extraction cache, so its contents move to the new `--out`; a new folder that already holds results is used as it is. `--no-move` leaves them behind (the next update pays to extract everything again) |
| `notes [--include PATH] [--exclude PATH] [--layer PATH=L] [--files]` | which notes the world reads, remembered in `notes_selection.json` next to its data; prints each folder with how many of its notes are chosen. By default every note is read except folders named in `exclude_dirs`, all as `canon`; `--layer journal=account` marks a folder's notes as a player journal |
| `update [--schema T]` | extract the chosen notes (one run per layer) → merge → group names → combine → build. Notes left out leave the world, but their extraction stays cached, so choosing them again is free. **Calls paid models** |
| `update --only FOLDER --layer L` | one extraction of these folders as this layer, ignoring the remembered choice; other notes keep what they had |
| `update --estimate` | what `update` would extract, from file reads only — no model call |
| `connect [--client claude\|chatgpt]` | adds the world MCP server to Claude Desktop (or ChatGPT desktop / Codex), keeping a `.bak`; restart the app after. `--check` only says, for each app, whether it is `missing`, `outdated` (it starts another install's server) or `ok` |
| `types [--init]` | the world's entity types; `--init` copies the defaults into the world's folder to edit |
| `types --disable T` / `--enable T` | switches a type off (left out of the next build, free) or back on (**extracted from every note on the next update, paid**) |
| `types --add LABEL --describe TEXT [--occurrence] [--field LABEL[:text\|list\|enum[:A,B]][>TYPE,TYPE]] [--fields-file F]` | adds a type of the world's own, with a generated prompt. `>characters` makes a field's value a link to characters (a relation named after the field); `--fields-file` takes a YAML list of fields with `link`, `edge`, `required` and `describe`. `--remove T` takes it out |
| `types --change T [--label L] [--describe TEXT] [--field ...] [--fields-file F]` | changes a type added for this world; fields given replace all of its fields (**the next update extracts it again, paid**) |
| `types --show T` / `--estimate T` | the type as saved and the prompt the model gets / what extracting it from every chosen note would send, with no model call |
| `types --try T --note PATH [--note PATH]` | extracts the type from 1–3 notes and prints what it found (**paid**); cached, so the next update reuses it if the type is unchanged |
| `fix list` / `fix undo ID` | corrections and whether each still applies; remove one |
| `fix delete-fact FACT_ID` | removes a wrong fact (`#fN`) |
| `fix add-fact TEXT --name N` | records something the notes don't say, as the user's words |
| `fix set-field FIELD VALUE --name N` | replaces an observation such as `role` |
| `fix rename NEW --name N` / `fix change-kind KIND --name N` | renames / re-kinds an entity; onto an existing namesake, the two merge |
| `fix delete-entity --name N` | removes an entity that isn't real |

`fix` commands take `--id` instead of `--name`, and `--kind` to narrow a name.
Corrections are saved next to `world.db` and survive every rebuild; see
[MCP_README.md](MCP_README.md#corrections).

`update` resumes where a failed or stopped run left off when the notes and
options are unchanged (its checkpoint is `process/update_state.json`), and
extraction never repeats a finished unit. Name grouping calls its model again
whenever the set of names changes — after `notes` changes the choice, and
when `--only` leaves out notes that changed since their last extraction (they
drop out until extracted again).

A world extracted before `notes` existed keeps exactly what it had: until the
choice is first changed, the chosen notes are those in its extraction plan,
each with the layer it was extracted as.

## Exit codes & staleness

- `0` success, **including "no matches"** — an empty result is a valid answer,
  not an error.
- `1` bad input (unknown `--layer`/`--kind` value, unknown world, a correction
  that matches nothing).
- `2` database file missing.
- `3` `update` stopped by its `--stop-file` before finishing.
- If a source file changed since the build, a `warning: database is stale…` line
  goes to **stderr** and the query still runs. A stale answer with a warning
  beats no answer.

## Known limitations

- **No real chronology.** Ordering is *where something was written*, never when
  it happened: chapter order across notes, document position within one. An
  author telling two interleaved storylines in one document, or opening with a
  flashback, will read out of story order — the database has no way to know.
- **Frontmatter noise in `facts`/`search` for some entities.** A few notes'
  YAML frontmatter and breadcrumb lines (`id: …`, `type: chapters`,
  `parent: [[…]]`, bare path fragments) were extracted as "facts". Ignore
  those lines; they're not world content. Fixing this needs a phase-1
  re-extraction.
- **Role-synonym sprawl.** A major character's `who` / `--json` carries dozens
  of near-duplicate `role` strings ("персонаж" / "персонажи" / "главный
  персонаж"). Same cause. Read them as a rough cloud, not a list.
- **A `**bold**` entry in a heading path is a separator, not necessarily a
  heading.** Most notes here carry their real structure in all-bold lines
  rather than `#` headings — 276 of 509 notes have only the two headings the
  template gives them (`# Title`, `## Chapter content`). `note-context` treats
  an all-bold line as a section boundary and keeps it in the heading path with
  its asterisks, so `… > Chapter content > **Событие 3: Раскрытие плана**` tells
  you the last step came from the author's bold convention. Usually that is a
  heading in all but syntax; occasionally it is just a divider. Weigh it
  accordingly — a `#` heading is the stronger signal.
- **A very short bold block returns a window, not its own section.** Its label
  still appears in the heading path, but two lines of text answer nothing, so
  the text widens to a window around the quote. `(window)` on the output says
  so.
