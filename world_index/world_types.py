"""
Changing a world's entity types: switch one off or on, add a type of your
own (with fields that link to other types), change it, try it on a few notes,
remove it again. The CLI (`world types`), the MCP server's type tools and the
dashboard's Types screen all call these.

A world starts on the default list. The first change copies it into the
world's own entity_types.yaml, and from then on that file is the world's
list: later changes to the defaults don't reach it. Every write is checked
by entity_types.parse first, so a bad change never lands on disk.

Switching a type on means it is extracted from every note on the next
update — paid calls. Switching one off costs nothing: the next update leaves
it out of the database.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

from extraction_pipeline import entity_types
from extraction_pipeline.manifest import current_chunk_paths, load_manifest
from extraction_pipeline.merge import merge_group
from extraction_pipeline.providers import make_client
from extraction_pipeline.runner import run

from . import notes_selection
from . import update as world_update

FIELD_TYPES = ("text", "list", "enum")
OCCURRENCE_TITLE = "summary"
HEADER = ("# This world's entity types. Edited by `world types` and the dashboard's Types screen;\n"
          "# the format is described in extraction_pipeline/entity_types.yaml.\n")
_TRANSLIT = dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
                     ["a", "b", "v", "g", "d", "e", "e", "zh", "z", "i", "i", "k", "l", "m", "n", "o", "p", "r",
                      "s", "t", "u", "f", "kh", "ts", "ch", "sh", "shch", "", "y", "", "e", "yu", "ya"]))


def identifier(label: str) -> str:
    """A lowercase identifier for a label in any language: "Храмы" → "khramy"."""
    text = "".join(_TRANSLIT.get(c, c) for c in label.strip().lower())
    text = re.sub(r"[^a-z0-9]+", "_", text).strip("_")
    if text and not text[0].isalpha():
        text = "t_" + text
    return text


def _own_path(name: str) -> Path:
    paths, _ = world_update.world_paths(name)
    return paths.out / entity_types.FILE_NAME


def _data(name: str) -> dict:
    own = _own_path(name)
    return yaml.safe_load((own if own.is_file() else entity_types.DEFAULTS_PATH).read_text(encoding="utf-8"))


def _save(name: str, data: dict) -> None:
    registry = entity_types.parse(data)  # raises ValueError before anything is written
    if not registry.types:
        raise ValueError("at least one type has to stay switched on")
    own = _own_path(name)
    own.parent.mkdir(parents=True, exist_ok=True)
    text = yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=100)
    own.write_bytes((HEADER + text).encode("utf-8"))


def init(name: str) -> Path:
    """Copies the defaults into the world, unchanged, if it has no list yet."""
    own = _own_path(name)
    if not own.is_file():
        _save(name, _data(name))
    return own


def list_types(name: str) -> list[dict]:
    """Every type of the world, switched off ones included, in file order."""
    data = _data(name)
    defaults = yaml.safe_load(entity_types.DEFAULTS_PATH.read_text(encoding="utf-8"))
    rows = []
    for type_name, raw in data.items():
        rows.append({
            "name": type_name, "label": raw.get("label") or type_name, "kind": raw["kind"],
            "named": raw["named"], "enabled": raw.get("enabled", True) is not False,
            "custom": type_name not in defaults, "describe": raw.get("describe"),
            "fields": list((raw.get("fields") or {}).keys()),
        })
    return rows


def set_enabled(name: str, type_name: str, enabled: bool) -> None:
    data = _data(name)
    if type_name not in data:
        raise ValueError(f"no type {type_name!r} in this world; it has {', '.join(data)}")
    if enabled:
        data[type_name].pop("enabled", None)
    else:
        data[type_name]["enabled"] = False
    _save(name, data)


def _field_spec(field: dict) -> tuple[str, dict]:
    """One field from {label or name, type, values, required, link, edge,
    describe}: `link` names the types its value refers to, and `edge` the
    relation it makes (default: the field's name)."""
    field_name = field.get("name") or identifier(field.get("label") or "")
    if not field_name:
        raise ValueError(f"field {field.get('label')!r}: give it a name with letters or digits")
    field_type = field.get("type") or "text"
    if field_type not in FIELD_TYPES:
        raise ValueError(f"field {field_name!r}: type must be one of {', '.join(FIELD_TYPES)}")
    spec: dict = {"type": field_type}
    if field_type == "enum":
        spec["values"] = [v.strip() for v in field.get("values") or [] if v.strip()]
    if field.get("required"):
        spec["required"] = True
    link = [t for t in field.get("link") or [] if t]
    if link:
        spec["link"] = link
        spec["edge"] = field.get("edge") or field_name
    if (field.get("describe") or "").strip():
        spec["describe"] = field["describe"].strip()
    return field_name, spec


def _type_spec(type_name: str, label: str, describe: str, named: bool, fields: list[dict] | None) -> dict:
    label, describe = (label or "").strip(), (describe or "").strip()
    if not label or not describe:
        raise ValueError("a type needs a name and a description of what counts as one")
    spec: dict = {"kind": type_name, "label": label, "named": named}
    if not named:
        spec.update(title=OCCURRENCE_TITLE, quote=True)
    spec["describe"] = describe
    field_specs = {}
    for field in fields or []:
        field_name, field_spec = _field_spec(field)
        if field_name in field_specs:
            raise ValueError(f"two fields are both called {field_name!r}")
        field_specs[field_name] = field_spec
    if field_specs:
        spec["fields"] = field_specs
    return spec


def _new_name(data: dict, label: str) -> str:
    type_name = identifier(label or "")
    if not type_name:
        raise ValueError(f"can't make an identifier from {label!r}; use letters or digits")
    if type_name in data or type_name in {raw["kind"] for raw in data.values()}:
        raise ValueError(f"this world already has a type {type_name!r}")
    return type_name


def add_type(name: str, label: str, describe: str, named: bool = True, fields: list[dict] | None = None) -> str:
    """Adds a type with a generated prompt. `fields` are {label or name,
    type (text, list or enum), values (for enum), required, link (types the
    value names), edge (the relation's name), describe}. Returns the type's
    name. Nothing is extracted until the next update (paid)."""
    data = _data(name)
    type_name = _new_name(data, label)
    data[type_name] = _type_spec(type_name, label, describe, named, fields)
    _save(name, data)
    return type_name


def _custom(name: str, data: dict, type_name: str) -> dict:
    if type_name not in data:
        raise ValueError(f"no type {type_name!r} in this world; it has {', '.join(data)}")
    defaults = yaml.safe_load(entity_types.DEFAULTS_PATH.read_text(encoding="utf-8"))
    if type_name in defaults:
        raise ValueError(f"{type_name!r} is a default type with a hand-written prompt; it can only be switched "
                         "off or on")
    return data[type_name]


def _changed(raw: dict, type_name: str, label, describe, named, fields) -> dict:
    current_fields = [{"name": k, **v} for k, v in (raw.get("fields") or {}).items()]
    spec = _type_spec(type_name, raw.get("label") if label is None else label,
                      raw.get("describe") if describe is None else describe,
                      raw["named"] if named is None else named, current_fields if fields is None else fields)
    if raw.get("enabled") is False:
        spec["enabled"] = False
    return spec


def change_type(name: str, type_name: str, *, label: str | None = None, describe: str | None = None,
                named: bool | None = None, fields: list[dict] | None = None) -> None:
    """Changes a type added for this world; what is left out stays. `fields`
    replaces all of its fields. Its prompt changes, so the next update
    extracts this type again from every note (paid); other types are kept."""
    data = _data(name)
    data[type_name] = _changed(_custom(name, data, type_name), type_name, label, describe, named, fields)
    _save(name, data)


def preview(name: str, prompts_dir: Path, type_name: str | None = None, *, label: str | None = None,
            describe: str | None = None, named: bool | None = None, fields: list[dict] | None = None) -> dict:
    """What a new or changed type would be, without saving it: {"name",
    "spec", "prompt"} — the YAML entry and the prompt the model would get.
    Raises ValueError with what is wrong, as saving would."""
    data = _data(name)
    if type_name is None:
        type_name = _new_name(data, label or "")
        data[type_name] = _type_spec(type_name, label or "", describe or "", True if named is None else named,
                                     fields)
    elif any(v is not None for v in (label, describe, named, fields)):
        data[type_name] = _changed(_custom(name, data, type_name), type_name, label, describe, named, fields)
    elif type_name not in data:
        raise ValueError(f"no type {type_name!r} in this world; it has {', '.join(data)}")
    spec = dict(data[type_name])
    spec.pop("enabled", None)
    registry = entity_types.parse({**data, type_name: spec})
    _, prompt = registry.prompt(type_name, prompts_dir)
    return {"name": type_name, "spec": spec, "prompt": prompt}


def details(name: str) -> str:
    """Every type of the world as YAML, switched-off ones marked: what an
    agent needs to design a new type that links to them."""
    return yaml.safe_dump(_data(name), sort_keys=False, allow_unicode=True, width=100)


def remove_type(name: str, type_name: str) -> None:
    """Removes a type added for this world. A default type can only be
    switched off."""
    data = _data(name)
    defaults = yaml.safe_load(entity_types.DEFAULTS_PATH.read_text(encoding="utf-8"))
    if type_name not in data:
        raise ValueError(f"no type {type_name!r} in this world")
    if type_name in defaults:
        raise ValueError(f"{type_name!r} is a default type: switch it off instead")
    del data[type_name]
    _save(name, data)


MAX_TRY_NOTES = 3


def try_type(name: str, type_name: str, notes: list[str], base, client=None) -> dict:
    """Extracts one type from a few notes, to see what it finds before the
    whole world pays for it. Calls the model (paid) for each part of each
    note not already extracted with this exact type. The results are cached
    like any extraction, so the next update reuses them if the type is not
    changed in between. Returns {"notes": {note: [entity, ...]}, "extracted",
    "reused", "failed"}."""
    paths, _ = world_update.world_paths(name)
    if type_name not in entity_types.for_output(paths.out).types:
        raise ValueError(f"no switched-on type {type_name!r} in this world")
    notes = [n.replace("\\", "/").strip("/") for n in notes]
    if not 0 < len(notes) <= MAX_TRY_NOTES:
        raise ValueError(f"give 1 to {MAX_TRY_NOTES} notes to try a type on")
    every = notes_selection.list_notes(paths)
    missing = [n for n in notes if n not in every]
    if missing:
        raise ValueError(f"no such note: {', '.join(missing)} (paths are relative to the notes folder)")
    selection, _ = notes_selection.current(paths, base.exclude_dirs)
    states = notes_selection.resolve(selection, every, base.exclude_dirs)
    by_layer: dict[str, list[str]] = {}
    for note in notes:
        by_layer.setdefault(states[note]["layer"], []).append(note)

    units = []
    for layer, group in by_layer.items():
        settings = base.model_copy(update={"vault_path": paths.vault, "output_path": paths.out, "layer": layer,
                                           "exclude_dirs": []})
        units += run(settings, client or make_client(settings), schemas=[type_name],
                     only_glob=[world_update.literal_glob(n) for n in group]).units
    chunks = current_chunk_paths(paths.process, type_name, load_manifest(paths.process) or {"schemas": {}})
    found = {}
    for note in notes:
        stem = note[:-3] if note.endswith(".md") else note
        envelopes = [json.loads(p.read_text(encoding="utf-8")) for p in chunks.get(stem, [])]
        found[note] = merge_group(envelopes)["entities"] if envelopes else []
    reused = sum(1 for u in units if u.skipped_cached)
    failed = sum(1 for u in units if u.quarantined)
    return {"notes": found, "extracted": len(units) - reused - failed, "reused": reused, "failed": failed}


def trial_text(result: dict) -> str:
    """try_type's result as text: each note, then each entity with its
    fields and quotes."""
    lines = [f"{result['extracted']} parts sent to the model, {result['reused']} reused"
             + (f", {result['failed']} failed" if result["failed"] else "")]
    for note, entities in result["notes"].items():
        lines += ["", f"## {note}"] + ([] if entities else ["(nothing found)"])
        for entity in entities:
            title = entity.get("name") or entity.get(OCCURRENCE_TITLE) or "?"
            aliases = [a for a in entity.get("aliases") or [] if a]
            lines.append(f"- {title}" + (f" (also: {', '.join(aliases)})" if aliases else ""))
            for key, value in entity.items():
                if key in ("name", "aliases", "facts", "quote", OCCURRENCE_TITLE) or value in (None, "", []):
                    continue
                lines.append(f"    {key}: {', '.join(map(str, value)) if isinstance(value, list) else value}")
            for quote in ([entity["quote"]] if entity.get("quote") else []) + list(entity.get("facts") or []):
                if isinstance(quote, dict):
                    unchecked = "" if quote.get("verified", True) else " (not found word for word in the note)"
                    lines.append(f"    «{quote.get('quote') or quote.get('text')}»{unchecked}")
                else:
                    lines.append(f"    «{quote}»")
    return "\n".join(lines)
