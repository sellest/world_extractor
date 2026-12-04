"""Switching a world's entity types off and on, and adding simple types of its
own — from the CLI and the functions the dashboard calls."""
import json
import shutil
import sqlite3
import sys
from pathlib import Path

import pytest

from extraction_pipeline import entity_types
from extraction_pipeline.control import i18n, screens
from extraction_pipeline.config import Settings
from extraction_pipeline.providers import FakeClient
from world_index import update as wu
from world_index import world_types, worlds

FIXTURES = Path(__file__).parent / "fixtures" / "vault"


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("WORLD_REGISTRY", str(tmp_path / "worlds.json"))
    vault = tmp_path / "vault"
    shutil.copytree(FIXTURES, vault)
    worlds.add_world("Test", vault, tmp_path / "out")
    return worlds.entry_paths(worlds.load_registry()["Test"])


def _registry(world) -> entity_types.Registry:
    return entity_types.for_output(world.out)


def test_identifiers_come_from_labels_in_any_language():
    assert world_types.identifier("Храмы") == "khramy"
    assert world_types.identifier("Магические школы") == "magicheskie_shkoly"
    assert world_types.identifier("Spells & Rituals") == "spells_rituals"
    assert world_types.identifier("42 дома") == "t_42_doma"
    assert world_types.identifier("!!!") == ""


def test_switching_off_drops_the_type_and_relations_to_it_but_keeps_the_rest(world):
    world_types.set_enabled("Test", "characters", False)
    registry = _registry(world)
    assert "characters" not in registry.types and "relationships" not in registry.schemas
    # events.participants named characters: still extracted as text, no relation
    participants = next(f for f in registry["events"].fields if f.name == "participants")
    assert participants.link == () and participants.edge is None
    # a built-in prompt is untouched, so nothing already extracted is redone
    assert registry.prompt("events", Path("prompts")) == entity_types.defaults().prompt("events", Path("prompts"))
    assert [t["enabled"] for t in world_types.list_types("Test") if t["name"] == "characters"] == [False]

    world_types.set_enabled("Test", "characters", True)
    assert _registry(world).schemas == entity_types.defaults().schemas


def test_the_last_type_cannot_be_switched_off(world):
    names = list(entity_types.defaults().types)
    for name in names[:-1]:
        world_types.set_enabled("Test", name, False)
    with pytest.raises(ValueError, match="at least one"):
        world_types.set_enabled("Test", names[-1], False)
    with pytest.raises(ValueError, match="no type"):
        world_types.set_enabled("Test", "dragons", False)


def test_an_added_type_gets_a_generated_prompt_and_can_be_removed(world):
    name = world_types.add_type("Test", "Храмы", "Святилище или храм какого-либо божества", fields=[
        {"label": "Божество", "type": "text"},
        {"label": "Состояние", "type": "enum", "values": ["цел", " разрушен ", ""]},
    ])
    assert name == "khramy"
    registry = _registry(world)
    temple = registry["khramy"]
    assert temple.named and temple.label == "Храмы" and temple.prompt is None
    assert [(f.name, f.type, f.values) for f in temple.fields] == [
        ("bozhestvo", "text", ()), ("sostoyanie", "enum", ("цел", "разрушен"))]
    version, body = registry.prompt("khramy", Path("prompts"))
    assert "+" in version and "Святилище или храм" in body
    assert "added for this world" not in str(world_types.list_types("Test"))  # rows, not CLI text
    assert [t["custom"] for t in world_types.list_types("Test") if t["name"] == "khramy"] == [True]

    with pytest.raises(ValueError, match="already"):
        world_types.add_type("Test", "Храмы", "ещё раз")
    with pytest.raises(ValueError, match="default type"):
        world_types.remove_type("Test", "locations")
    world_types.remove_type("Test", "khramy")
    assert "khramy" not in _registry(world).types


def test_an_occurrence_type_and_bad_input(world):
    world_types.add_type("Test", "Ritual", "A ritual performed in the story", named=False)
    ritual = _registry(world)["ritual"]
    assert not ritual.named and ritual.title == "summary" and ritual.quote
    with pytest.raises(ValueError, match="description"):
        world_types.add_type("Test", "Oaths", "  ")
    with pytest.raises(ValueError, match="enum"):  # entity_types.parse refuses an enum without values
        world_types.add_type("Test", "Oaths", "An oath", fields=[{"label": "Kind", "type": "enum", "values": []}])
    assert "oaths" not in _registry(world).types  # nothing written


def test_a_switched_off_type_stays_out_of_an_update(world, monkeypatch):
    def group(_merged, out, _settings, _fields=None):
        out.write_text(json.dumps({"groups": []}), encoding="utf-8")
        return {"groups": []}

    monkeypatch.setattr(wu.group_names, "ensure_frontier_groups", group)
    for name in entity_types.defaults().types:
        if name != "characters":
            world_types.set_enabled("Test", name, False)
    response = json.dumps({"entities": [{"name": "Baron Vex", "aliases": [], "role": "baron",
                                         "facts": ["Baron Vex smiled warmly"]}]})
    settings = Settings.model_validate(dict(
        vault_path=".", output_path=".", model="test-model", max_chunk_chars=400, min_note_chars=50,
        prompts_dir=Path(__file__).parent.parent / "prompts"))
    client = FakeClient([response] * 40)
    wu.update("Test", settings, client=client)
    conn = sqlite3.connect(world.db)
    assert {k for (k,) in conn.execute("SELECT DISTINCT kind FROM entities")} <= {"character"}
    conn.close()

    # The Entities tab reads the same database, read-only.
    assert screens.entity_kinds(world.db) == ["character"]
    found = screens.find_entities(world.db, "vex")
    assert [r["canonical_name"] for r in found] == ["Baron Vex"]
    assert screens.find_entities(world.db, "", "character") == screens.find_entities(world.db, "")
    card = screens.entity_card(world.db, found[0]["id"])
    assert "Baron Vex" in card and "smiled warmly" in card


def test_a_type_line_says_what_kind_of_type_it_is():
    previous = i18n._language
    i18n._language = "en"
    try:
        row = {"named": False, "fields": ["deity"], "custom": True}
        assert screens.type_line(row) == "separate occurrences · fields: deity · added for this world"
        assert screens.type_line({"named": True, "fields": [], "custom": False}) == "named things"
        assert screens.type_label({"name": "events", "label": "Events", "custom": False}) == "Events"
        i18n._language = "ru"
        assert screens.type_label({"name": "events", "label": "Events", "custom": False}) == "События"
        assert screens.type_label({"name": "khramy", "label": "Храмы", "custom": True}) == "Храмы"
    finally:
        i18n._language = previous


def _cli(monkeypatch, capsys, *argv):
    from world_index import cli

    monkeypatch.setattr(sys, "argv", ["world", *argv])
    with pytest.raises(SystemExit) as exit_info:
        cli.main()
    out = capsys.readouterr()
    return exit_info.value.code, out.out, out.err


def test_cli_switches_adds_and_removes(world, monkeypatch, capsys):
    code, out, _ = _cli(monkeypatch, capsys, "types", "--world", "Test", "--disable", "items")
    assert code == 0 and "- items [off]" in out
    code, out, _ = _cli(monkeypatch, capsys, "types", "--world", "Test", "--add", "Храмы",
                        "--describe", "Храм божества", "--field", "Божество", "--field", "Состояние:enum:цел,разрушен")
    assert code == 0 and "added khramy" in out and "- khramy (kind khramy, named): bozhestvo, sostoyanie (added" in out
    code, out, _ = _cli(monkeypatch, capsys, "types", "--world", "Test", "--remove", "khramy")
    assert code == 0 and "khramy" not in out.split("removed khramy", 1)[1]
    code, _, err = _cli(monkeypatch, capsys, "types", "--world", "Test", "--remove", "items")
    assert code == 1 and "switch it off" in err
