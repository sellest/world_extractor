# Designing an entity type

A world's entity types decide what extraction pulls out of its notes:
characters, locations, items, factions, events, and any type the user adds.
Each type is one more model pass over every chosen note, so adding or
changing one costs money on the next "Update world". Work with the user step
by step and save nothing they have not agreed to.

## 1. Understand what the user wants

Ask what they want to keep track of and what they will ask about it later,
for example "which temples are there, whom they serve and who runs them".
Two different questions usually mean two different types, or one type and a
field.

Then decide the type's shape:

- **Named** (`named: true`): a thing with a name that appears again across
  notes and should be merged into one entity, such as a temple, a ship or a
  deity.
- **Occurrence** (`named: false`): each mention is its own entry with a
  one-line summary, such as a prophecy spoken or a debt incurred. Use this
  only when the same thing is not expected to come back under a name.

## 2. Look at the notes first

Call `list_types` to see the existing types and their fields. Do not add a
type that duplicates one of them. If the existing type has the wrong
boundary, say so.

Then find two or three notes where the new type actually appears, with
`search` (and `read_note` for context). The notes show how things are
written, which fields are really there, and give you notes to try the type
on later.

## 3. Write the type

- **label**: the name the user sees, in their language (`Храмы`).
- **describe**: what counts as one, and what does not. This is the main
  instruction the model gets. Be concrete, and name the near misses that
  belong to another type ("a temple building, not the faith or the clergy:
  those are factions").
- **fields**: only what the user will ask about. Each one is:
  - `label` or `name`;
  - `type`: `text` (one short value), `list` (several values), or `enum`
    (one of `values`);
  - `describe`: what the field holds, in one sentence;
  - `required: true`: only if every entry always has it;
  - `link: [types]`: the value names entities of these types. This makes a
    relation in the database, named by `edge` (default: the field's name),
    from this entity to the one named. Name the edge so it reads left to
    right: a temple `serves` a deity, an item is `held_by` a character.

Links go from the new type to existing types. Do not change a default type
(characters, locations, items, factions, events) to point at the new one:
their prompts are written by hand, so a new field there would never be
filled in. Put the link on the new type instead, for example temples
`clergy → characters`, not characters `temple → temples`. Relations between
two characters come from the separate `relationships` pass.

## 4. Show it before saving

Call `preview_type` with the draft. It checks the draft and returns the YAML
entry and the exact prompt the model will get. Show the user the label,
what counts as one, and the fields with their links. Fix whatever they
object to.

## 5. Save, then try it

- `add_type` saves the new type. This is free: nothing is extracted until
  the next update or a trial.
- `estimate_type` says how much a full extraction of the type would send,
  with no model call. Tell the user.
- `try_type` extracts the type from 1–3 notes and shows what it found. **It
  calls the paid model.** Before each call, say which notes it will use and
  wait for the user's yes. Choose the notes from step 2.
- Read the trial with the user:
  - something missing or wrongly included: sharpen `describe`;
  - a field always empty: drop it or describe it better;
  - a link naming the wrong thing: fix the field's `link` or `describe`.
  Then call `update_type` and try again if they want to. A changed type
  re-extracts on the next trial, so every attempt costs money.

## 6. Hand over

Tell the user that the type is saved and that the next "Update world" in
the dashboard (or `world update`) extracts it from every chosen note, at
about the cost `estimate_type` gave. Never call any update yourself. To stop
extracting a type, use `set_type_enabled` (free). `remove_type` deletes a
type added for this world.
