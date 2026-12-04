"""The entity type registry: the built-in types must send the model exactly
the schemas the old hand-written classes did (otherwise every cached
extraction is redone, for money), and a world's own type must reach the
database without code changes."""
import json
import re
import sqlite3
from pathlib import Path

import pytest
import yaml

from extraction_pipeline import entity_types
from extraction_pipeline.combine_entities import combine_all
from extraction_pipeline.prompt_loader import load_prompt
from world_index.build import build

FIXTURES = Path(__file__).parent / "fixtures" / "schemas"
PROMPTS = Path(__file__).parent.parent / "prompts"


@pytest.mark.parametrize("schema", entity_types.defaults().schemas)
def test_a_built_in_type_sends_the_same_json_schema_as_before(schema):
    expected = json.loads((FIXTURES / f"{schema}.json").read_text(encoding="utf-8"))
    assert entity_types.defaults().result_model(schema).model_json_schema() == expected


def test_built_in_types_keep_their_hand_written_prompts():
    registry = entity_types.defaults()
    for schema in registry.schemas:
        assert registry.prompt(schema, PROMPTS) == load_prompt(PROMPTS / f"{schema}.md")


# ---------------- a world's own types ----------------

WORLD_TYPES = """\
locations:
  kind: location
  named: true
  prompt: locations.md
  fields:
    type: {type: enum, values: [settlement, building, region, plane, other]}
    parent_location: {type: text}
deities:
  kind: deity
  label: Gods
  named: true
  describe: A god, demigod or other power that is worshipped.
  fields:
    domain: {type: text}
    temples: {type: list, link: [locations], edge: worshipped_at}
"""


def _world(tmp_path: Path, types: str = WORLD_TYPES) -> Path:
    out = tmp_path / "out"
    out.mkdir()
    (out / entity_types.FILE_NAME).write_text(types, encoding="utf-8")
    return out


def test_a_world_file_replaces_the_default_types(tmp_path):
    registry = entity_types.for_output(_world(tmp_path))
    assert registry.schemas == ["locations", "deities"]  # no characters, so no relationships pass
    assert registry.kinds == ["location", "deity"]
    assert "temples" in registry.reference_fields()


def test_a_custom_type_gets_a_model_and_a_generated_prompt(tmp_path):
    registry = entity_types.for_output(_world(tmp_path))
    model = registry.result_model("deities")
    parsed = model.model_validate({"entities": [
        {"name": "Ilmara", "aliases": [], "domain": "harvest", "temples": ["Brindle"], "facts": []}]})
    assert parsed.entities[0].temples == ["Brindle"]
    with pytest.raises(Exception):
        model.model_validate({"entities": [{"name": "X", "surprise": 1}]})

    version, body = registry.prompt("deities", PROMPTS)
    assert version.startswith(load_prompt(PROMPTS / entity_types.CUSTOM_PROMPT)[0] + "+")
    assert "Gods" in body and "worshipped" in body and "`temples`" in body
    assert "{{" not in body


def test_editing_a_custom_type_changes_only_its_prompt_version(tmp_path):
    before = entity_types.parse(yaml.safe_load(WORLD_TYPES))
    after = entity_types.parse(yaml.safe_load(
        WORLD_TYPES.replace("domain: {type: text}", "domain: {type: text}\n    rival: {type: text}")))
    assert before.prompt("deities", PROMPTS)[0] != after.prompt("deities", PROMPTS)[0]
    assert before.prompt("locations", PROMPTS) == after.prompt("locations", PROMPTS)


def _merged(merged: Path, schema: str, note_path: str, entities: list[dict]) -> None:
    out = merged / schema / f"{Path(note_path).stem}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"note_path": note_path, "layer": "canon", "schema": schema,
                               "entities": entities}), encoding="utf-8")


def test_a_custom_type_reaches_the_database(tmp_path, monkeypatch):
    out = _world(tmp_path)
    merged = out / "process" / "merged"
    fact = {"quote": "the harvest goddess", "verified": True, "note_path": "gods.md", "chunk_index": 0}
    _merged(merged, "locations", "gods.md", [
        {"name": "Brindle", "aliases": [], "type": "settlement", "parent_location": None, "facts": []}])
    _merged(merged, "deities", "gods.md", [
        {"name": "Ilmara", "aliases": [], "domain": "harvest", "temples": ["Brindle"], "facts": [fact]}])
    groups = out / "process" / "name_groups.json"
    groups.write_text(json.dumps({"groups": []}), encoding="utf-8")

    combine_all(merged, groups, out / "result")
    snapshot = json.loads((out / "result" / entity_types.SNAPSHOT_NAME).read_text(encoding="utf-8"))
    assert list(snapshot) == ["locations", "deities"]

    db = out / "world.db"
    conn = sqlite3.connect(db)
    build(conn, [(out / "result", "canon")])
    conn.commit()

    kinds = dict(conn.execute("SELECT canonical_name, kind FROM entities"))
    assert kinds == {"Brindle": "location", "Ilmara": "deity"}
    assert conn.execute("SELECT field, value FROM observations o JOIN entities e ON e.id = o.entity_id "
                        "WHERE e.canonical_name = 'Ilmara'").fetchall() == [("domain", "harvest")]
    assert conn.execute(
        "SELECT a.canonical_name, r.nature, b.canonical_name FROM relations r "
        "JOIN entities a ON a.id = r.from_entity_id JOIN entities b ON b.id = r.to_entity_id"
    ).fetchall() == [("Ilmara", "worshipped_at", "Brindle")]
    assert conn.execute("SELECT COUNT(*) FROM facts").fetchone()[0] == 1
    conn.close()

    mcp_server = pytest.importorskip("world_index.mcp_server")
    monkeypatch.setenv("WORLD_REGISTRY", str(tmp_path / "worlds.json"))
    monkeypatch.setenv("WORLD_DB", str(db))
    monkeypatch.setattr(mcp_server, "_conns", {})
    monkeypatch.setattr(mcp_server, "_generations", {})
    monkeypatch.setattr(mcp_server, "_active_world", None)
    try:
        assert mcp_server._bad_enum(None, "deity") is None
        assert mcp_server._bad_enum(None, "character").startswith("invalid kind 'character'")
    finally:
        for c in mcp_server._conns.values():
            c.close()


# ---------------- mistakes in a hand-written file ----------------

def _type(**overrides) -> dict:
    base = {"kind": "deity", "named": True, "describe": "A god."}
    base.update(overrides)
    return {"deities": {k: v for k, v in base.items() if v is not None}}


@pytest.mark.parametrize("data, message", [
    ({}, "expected a mapping"),
    ({"Deities": _type()["deities"]}, "lowercase letters"),
    ({"relationships": _type()["deities"]}, "lowercase letters"),
    (_type(colour="red"), "unknown keys"),
    (_type(kind="Deity"), "`kind` must be"),
    (_type(named="yes"), "`named` must be"),
    (_type(title="summary"), "`title` is only for named: false"),
    (_type(named=False), "needs a `title`"),
    (_type(quote=True), "`quote` is only for named: false"),
    (_type(describe=None), "give `describe`"),
    (_type(fields=["domain"]), "`fields` must be a mapping"),
    (_type(fields={"name": {"type": "text"}}), "lowercase identifier that isn't"),
    (_type(fields={"domain": {"type": "number"}}), "`type` must be one of"),
    (_type(fields={"domain": {"type": "enum"}}), "an enum needs"),
    (_type(fields={"domain": {"type": "text", "values": ["a"]}}), "`values` is only for"),
    (_type(fields={"home": {"type": "text", "link": ["deities"]}}), "needs an `edge`"),
    (_type(fields={"home": {"type": "text", "edge": "lives_in"}}), "`edge` is only for"),
    (_type(fields={"home": {"type": "text", "link": ["places"], "edge": "lives_in"}}), "not a named type"),
    (_type(fields={"tags": {"type": "list", "required": True}}), "a list can't be required"),
    ({**_type(), "gods": _type()["deities"]}, "kind used by more than one type: deity"),
])
def test_a_bad_type_definition_is_explained(data, message):
    with pytest.raises(ValueError, match=re.escape(message)):
        entity_types.parse(data)


def test_a_bad_world_file_names_itself(tmp_path):
    out = _world(tmp_path, "deities: [oops\n")
    with pytest.raises(ValueError, match="not valid YAML"):
        entity_types.for_output(out)
