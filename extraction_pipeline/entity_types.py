"""
The entity types extraction looks for, defined once as data.

Each type used to be spelled out in six places: a Pydantic schema, a prompt,
the config's schema list, the database loader, the database's CHECK on
`kind`, and the MCP server's list of kinds. Adding one meant editing all of
them. Now a type is a few lines of YAML (see entity_types.yaml), and every
stage reads the registry built from it.

A world can replace the default list with its own `entity_types.yaml` in its
output folder. The `relationships` pass is not a type: it pairs up the
characters a chunk names, so it stays a fixed pass that runs after them.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, create_model

from .prompt_loader import load_prompt

DEFAULTS_PATH = Path(__file__).with_name("entity_types.yaml")
FILE_NAME = "entity_types.yaml"
# combine_entities.py writes the registry it used here, inside result/, so a
# database build reads the same types the result was made with.
SNAPSHOT_NAME = "entity_types.json"
CUSTOM_PROMPT = "custom_entity.md"

RELATIONSHIPS = "relationships"
# Keys the model fills in on every named or occurrence entity; a field may
# not reuse them.
_RESERVED = {"name", "aliases", "facts", "quote", "from", "to", "nature", "entities"}
_IDENTIFIER = re.compile(r"^[a-z][a-z0-9_]*$")
_FIELD_TYPES = ("text", "list", "enum")


@dataclass(frozen=True)
class FieldSpec:
    name: str
    type: str
    values: tuple[str, ...] = ()
    required: bool = False
    link: tuple[str, ...] = ()
    edge: str | None = None
    observe: bool = True
    describe: str | None = None

    @property
    def is_list(self) -> bool:
        return self.type == "list"

    def spec(self) -> dict:
        """The field as YAML would write it: only what differs from the defaults."""
        data: dict[str, Any] = {"type": self.type}
        if self.values:
            data["values"] = list(self.values)
        if self.required:
            data["required"] = True
        if self.link:
            data["link"] = list(self.link)
            data["edge"] = self.edge
        if not self.observe:
            data["observe"] = False
        if self.describe:
            data["describe"] = self.describe
        return data

    @property
    def stored_as_observation(self) -> bool:
        """Single values are kept as observations; a list is only ever a
        set of edges."""
        return not self.is_list and self.observe


@dataclass(frozen=True)
class EntityType:
    name: str
    kind: str
    label: str
    named: bool
    fields: tuple[FieldSpec, ...]
    title: str | None = None
    quote: bool = False
    facts: bool = True
    prompt: str | None = None
    describe: str | None = None

    @property
    def title_field(self) -> str:
        """The field the entity is called by: `name`, or an occurrence's
        one-line summary."""
        return "name" if self.named else self.title

    @property
    def links(self) -> tuple[FieldSpec, ...]:
        return tuple(f for f in self.fields if f.link)

    def spec(self) -> dict:
        """The type as plain data: what the snapshot stores and the generated
        prompt's version hashes."""
        data: dict[str, Any] = {"kind": self.kind, "label": self.label, "named": self.named}
        for key in ("title", "prompt", "describe"):
            if getattr(self, key) is not None:
                data[key] = getattr(self, key)
        if not self.named:
            data["quote"] = self.quote
        data["facts"] = self.facts
        data["fields"] = {f.name: f.spec() for f in self.fields}
        return data


class Registry:
    def __init__(self, types: dict[str, EntityType]):
        self.types = types

    def __contains__(self, name: str) -> bool:
        return name in self.types

    def __getitem__(self, name: str) -> EntityType:
        return self.types[name]

    @property
    def named(self) -> list[EntityType]:
        return [t for t in self.types.values() if t.named]

    @property
    def occurrences(self) -> list[EntityType]:
        return [t for t in self.types.values() if not t.named]

    @property
    def kinds(self) -> list[str]:
        return [t.kind for t in self.types.values()]

    @property
    def schemas(self) -> list[str]:
        """Every extraction pass, in order: the types, then relationships
        when there are characters for it to pair up."""
        names = list(self.types)
        return names + [RELATIONSHIPS] if "characters" in self.types else names

    def reference_fields(self) -> tuple[str, ...]:
        """Fields whose values name another entity. Name grouping has to see
        them: the database invents an entity for any such name it can't
        match, so a name that only ever appears here still needs grouping."""
        fields = ["from", "to"]
        for entity_type in self.types.values():
            fields += [f.name for f in entity_type.links if f.name not in fields]
        return tuple(fields)

    def result_model(self, schema: str) -> type[BaseModel]:
        if schema == RELATIONSHIPS:
            from .schemas.relationships import RelationshipExtractionResult
            return RelationshipExtractionResult
        return _result_model(self.types[schema])

    def prompt(self, schema: str, prompts_dir: Path) -> tuple[str, str]:
        """(version, body) of the prompt for one pass. A generated prompt's
        version carries a hash of its type, so editing one type re-extracts
        only that type."""
        if schema == RELATIONSHIPS:
            return load_prompt(prompts_dir / f"{RELATIONSHIPS}.md")
        entity_type = self.types[schema]
        if entity_type.prompt:
            return load_prompt(prompts_dir / entity_type.prompt)
        version, template = load_prompt(prompts_dir / CUSTOM_PROMPT)
        digest = hashlib.sha256(json.dumps(entity_type.spec(), sort_keys=True, ensure_ascii=False)
                                .encode("utf-8")).hexdigest()[:8]
        return f"{version}+{digest}", _render_prompt(template, entity_type)

    def snapshot(self) -> dict:
        return {name: t.spec() for name, t in self.types.items()}


def parse(data: dict) -> Registry:
    """A registry from the YAML's data, or a ValueError naming what is wrong
    with it — the file is written by hand, so its mistakes have to be said
    in words, not as a traceback mid-run."""
    if not isinstance(data, dict) or not data:
        raise ValueError("entity types: expected a mapping of type names to their definitions")
    types: dict[str, EntityType] = {}
    for name, raw in data.items():
        types[name] = _parse_type(name, raw)

    kinds = [t.kind for t in types.values()]
    duplicates = sorted({k for k in kinds if kinds.count(k) > 1})
    if duplicates:
        raise ValueError(f"entity types: kind used by more than one type: {', '.join(duplicates)}")
    for entity_type in types.values():
        for spec in entity_type.links:
            for target in spec.link:
                if target not in types or not types[target].named:
                    raise ValueError(
                        f"entity type {entity_type.name!r}: field {spec.name!r} links to {target!r}, "
                        "which is not a named type in this list")
    disabled = {name for name, raw in data.items() if raw.get("enabled", True) is False}
    return Registry({name: _without_links_to(t, disabled) for name, t in types.items() if name not in disabled})


def _without_links_to(entity_type: EntityType, disabled: set[str]) -> EntityType:
    """A field linking only to switched-off types keeps its text, without
    the relation."""
    if not disabled or not any(set(f.link) & disabled for f in entity_type.fields):
        return entity_type
    fields = []
    for spec in entity_type.fields:
        link = tuple(t for t in spec.link if t not in disabled)
        fields.append(replace(spec, link=link, edge=spec.edge if link else None))
    return replace(entity_type, fields=tuple(fields))


def _parse_type(name: str, raw: Any) -> EntityType:
    where = f"entity type {name!r}"
    if not isinstance(name, str) or not _IDENTIFIER.match(name) or name == RELATIONSHIPS:
        raise ValueError(f"{where}: use lowercase letters, digits and _ (and not {RELATIONSHIPS!r})")
    if not isinstance(raw, dict):
        raise ValueError(f"{where}: expected a mapping")
    unknown = set(raw) - {"kind", "label", "named", "title", "quote", "facts", "prompt", "describe", "fields",
                          "enabled"}
    if unknown:
        raise ValueError(f"{where}: unknown keys {sorted(unknown)}")
    if not isinstance(raw.get("enabled", True), bool):
        raise ValueError(f"{where}: `enabled` must be true or false")
    kind = raw.get("kind")
    if not isinstance(kind, str) or not _IDENTIFIER.match(kind):
        raise ValueError(f"{where}: `kind` must be a lowercase identifier")
    named = raw.get("named")
    if not isinstance(named, bool):
        raise ValueError(f"{where}: `named` must be true or false")
    title = raw.get("title")
    if named and title is not None:
        raise ValueError(f"{where}: `title` is only for named: false (a named type is called by `name`)")
    if not named and (not isinstance(title, str) or not _IDENTIFIER.match(title) or title in _RESERVED):
        raise ValueError(f"{where}: named: false needs a `title` field name for its one-line summary")
    if named and "quote" in raw:
        raise ValueError(f"{where}: `quote` is only for named: false")
    if not raw.get("prompt") and not raw.get("describe"):
        raise ValueError(f"{where}: give `describe` (what counts as one) or a hand-written `prompt`")

    fields_raw = raw.get("fields") or {}
    if not isinstance(fields_raw, dict):
        raise ValueError(f"{where}: `fields` must be a mapping of field names")
    fields = tuple(_parse_field(where, field_name, spec, title) for field_name, spec in fields_raw.items())
    return EntityType(
        name=name, kind=kind, label=str(raw.get("label") or name.replace("_", " ").capitalize()),
        named=named, fields=fields, title=title, quote=bool(raw.get("quote", False)),
        facts=bool(raw.get("facts", True)), prompt=raw.get("prompt"), describe=raw.get("describe"),
    )


def _parse_field(where: str, name: str, raw: Any, title: str | None) -> FieldSpec:
    where = f"{where}, field {name!r}"
    if not isinstance(name, str) or not _IDENTIFIER.match(name) or name in _RESERVED or name == title:
        raise ValueError(f"{where}: use a lowercase identifier that isn't one of {sorted(_RESERVED)}")
    if not isinstance(raw, dict):
        raise ValueError(f"{where}: expected a mapping such as {{type: text}}")
    unknown = set(raw) - {"type", "values", "required", "link", "edge", "observe", "describe"}
    if unknown:
        raise ValueError(f"{where}: unknown keys {sorted(unknown)}")
    field_type = raw.get("type")
    if field_type not in _FIELD_TYPES:
        raise ValueError(f"{where}: `type` must be one of {', '.join(_FIELD_TYPES)}")
    values = tuple(raw.get("values") or ())
    if field_type == "enum" and (not values or not all(isinstance(v, str) for v in values)):
        raise ValueError(f"{where}: an enum needs a list of `values`")
    if field_type != "enum" and values:
        raise ValueError(f"{where}: `values` is only for type: enum")
    link = tuple(raw.get("link") or ())
    edge = raw.get("edge")
    if link and field_type == "enum":
        raise ValueError(f"{where}: an enum can't link to other entities")
    if link and not (isinstance(edge, str) and edge):
        raise ValueError(f"{where}: a `link` field needs an `edge` name for the relation")
    if edge and not link:
        raise ValueError(f"{where}: `edge` is only for a `link` field")
    if raw.get("required") and field_type == "list":
        raise ValueError(f"{where}: a list can't be required (it can always be empty)")
    describe = raw.get("describe")
    if describe is not None and not isinstance(describe, str):
        raise ValueError(f"{where}: `describe` must be text")
    return FieldSpec(name=name, type=field_type, values=values, required=bool(raw.get("required", False)),
                     link=link, edge=edge, observe=bool(raw.get("observe", True)), describe=describe or None)


def load(path: Path) -> Registry:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        raise ValueError(f"{path}: not valid YAML: {e}") from e
    try:
        return parse(data)
    except ValueError as e:
        raise ValueError(f"{path}: {e}") from e


def defaults() -> Registry:
    return load(DEFAULTS_PATH)


def for_output(out: Path) -> Registry:
    """The registry of the world whose output folder is `out`: its own
    entity_types.yaml if it has one, otherwise the defaults."""
    own = Path(out) / FILE_NAME
    return load(own) if own.is_file() else defaults()


def for_result(result_dir: Path) -> Registry:
    """The registry a result/ folder was combined with, for building the
    database. A folder combined before snapshots existed used the defaults."""
    snapshot = Path(result_dir) / SNAPSHOT_NAME
    if not snapshot.is_file():
        return defaults()
    return parse(json.loads(snapshot.read_text(encoding="utf-8")))


def _class_name(kind: str) -> str:
    return "".join(part.capitalize() for part in kind.split("_"))


def _annotation(spec: FieldSpec):
    if spec.type == "list":
        return list[str], []
    base = Literal[spec.values] if spec.type == "enum" else str
    return (base, ...) if spec.required else (base | None, None)


_MODELS: dict[str, type[BaseModel]] = {}


def _result_model(entity_type: EntityType) -> type[BaseModel]:
    """The schema the model fills in for one type. Field order is the
    prompt's order and is part of the JSON schema sent with each call, so it
    follows the YAML: name/aliases first for a named type, the title first
    for an occurrence, then the declared fields, then facts and quote."""
    key = json.dumps(entity_type.spec(), sort_keys=True)
    if key in _MODELS:
        return _MODELS[key]
    fields: dict[str, Any] = {}
    if entity_type.named:
        fields["name"] = (str, ...)
        fields["aliases"] = (list[str], [])
    else:
        fields[entity_type.title] = (str, ...)
    for spec in entity_type.fields:
        fields[spec.name] = _annotation(spec)
    if entity_type.facts:
        fields["facts"] = (list[str], [])
    if not entity_type.named and entity_type.quote:
        fields["quote"] = (str, ...)

    config = ConfigDict(extra="forbid")
    name = _class_name(entity_type.kind)
    entity_model = create_model(f"{name}Entity", __config__=config, **fields)
    result = create_model(f"{name}ExtractionResult", __config__=config,
                          entities=(list[entity_model], []))
    _MODELS[key] = result
    return result


def _describe_field(spec: FieldSpec) -> str:
    if spec.type == "enum":
        what = "one of " + ", ".join(f'"{v}"' for v in spec.values)
    elif spec.type == "list":
        what = "a list of short text values"
    else:
        what = "a short text value"
    if spec.link:
        what += " — the exact name(s) of " + " or ".join(spec.link) + " as written in the note"
    need = "always fill it in" if spec.required else ("empty list if not stated" if spec.is_list
                                                     else "null if not stated")
    meaning = f" {spec.describe.strip()}" if spec.describe else ""
    return f"- `{spec.name}`: {what} ({need}).{meaning}"


def _render_prompt(template: str, entity_type: EntityType) -> str:
    if entity_type.named:
        shape = ("- `name` is the name the note uses; `aliases` lists other names used for it IN THIS NOTE "
                 "ONLY.")
    else:
        shape = (f"- `{entity_type.title}` is a one-line summary in your own words, in the note's language. "
                 "Each occurrence is a separate entry.")
    if entity_type.facts:
        shape += "\n- `facts` is a list of verbatim quoted spans from the note (at most 20 words each)."
    if not entity_type.named and entity_type.quote:
        shape += "\n- `quote` is the one verbatim span from the note (at most 20 words) that supports it."
    fields = "\n".join(_describe_field(f) for f in entity_type.fields) or "- (no extra fields)"
    return (template.replace("{{label}}", entity_type.label)
            .replace("{{describe}}", entity_type.describe or "")
            .replace("{{shape}}", shape)
            .replace("{{fields}}", fields))
