"""
Changing a world's entity types: switch one off or on, add a simple type of
your own, remove it again. The CLI (`world types`) and the dashboard's Types
screen both call these.

A world starts on the default list. The first change copies it into the
world's own entity_types.yaml, and from then on that file is the world's
list: later changes to the defaults don't reach it. Every write is checked
by entity_types.parse first, so a bad change never lands on disk.

Switching a type on means it is extracted from every note on the next
update — paid calls. Switching one off costs nothing: the next update leaves
it out of the database.
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml

from extraction_pipeline import entity_types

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


def add_type(name: str, label: str, describe: str, named: bool = True, fields: list[dict] | None = None) -> str:
    """Adds a type with a generated prompt. `fields` are {label, type,
    values} with type text, list or enum (enum needs values). Returns the
    type's name."""
    label, describe = label.strip(), describe.strip()
    if not label or not describe:
        raise ValueError("a type needs a name and a description of what counts as one")
    type_name = identifier(label)
    if not type_name:
        raise ValueError(f"can't make an identifier from {label!r}; use letters or digits")
    data = _data(name)
    if type_name in data or type_name in {raw["kind"] for raw in data.values()}:
        raise ValueError(f"this world already has a type {type_name!r}")
    spec: dict = {"kind": type_name, "label": label, "named": named}
    if not named:
        spec.update(title=OCCURRENCE_TITLE, quote=True)
    spec["describe"] = describe
    field_specs = {}
    for field in fields or []:
        field_name = identifier(field.get("label", ""))
        if not field_name:
            raise ValueError(f"field {field.get('label')!r}: give it a name with letters or digits")
        if field_name in field_specs:
            raise ValueError(f"two fields are both called {field_name!r}")
        field_type = field.get("type", "text")
        if field_type not in FIELD_TYPES:
            raise ValueError(f"field {field_name!r}: type must be one of {', '.join(FIELD_TYPES)}")
        field_spec: dict = {"type": field_type}
        if field_type == "enum":
            values = [v.strip() for v in field.get("values") or [] if v.strip()]
            field_spec["values"] = values
        field_specs[field_name] = field_spec
    if field_specs:
        spec["fields"] = field_specs
    data[type_name] = spec
    _save(name, data)
    return type_name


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
