"""Designing a type of the world's own: fields that link to other types,
previewing the prompt, changing it, trying it on a few notes — through the
functions, the CLI and the MCP tools an agent uses."""
import json
import shutil
import sys
from pathlib import Path

import pytest

from extraction_pipeline import entity_types
from extraction_pipeline.config import Settings
from extraction_pipeline.providers import FakeClient
from world_index import manage
from world_index import mcp_server as s
from world_index import world_types, worlds

FIXTURES = Path(__file__).parent / "fixtures" / "vault"
PROMPTS = Path(__file__).parent.parent / "prompts"
TEMPLE_FIELDS = [
    {"label": "Божество", "describe": "Кому служит храм.", "link": ["characters"], "edge": "serves"},
    {"label": "Жрецы", "type": "list", "link": ["characters", "factions"]},
    {"label": "Состояние", "type": "enum", "values": ["цел", "разрушен"], "required": True},
]
TEMPLE = json.dumps({"entities": [{"name": "Храм Зари", "aliases": [], "bozhestvo": "Baron Vex", "zhretsy": [],
                                   "sostoyanie": "цел", "facts": ["Baron Vex smiled warmly"]}]})


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("WORLD_REGISTRY", str(tmp_path / "worlds.json"))
    monkeypatch.setattr(s, "_active_world", None)
    vault = tmp_path / "vault"
    shutil.copytree(FIXTURES, vault)
    worlds.add_world("Test", vault, tmp_path / "out")
    monkeypatch.setattr(manage, "default_settings", _settings)
    return worlds.entry_paths(worlds.load_registry()["Test"])


def _settings() -> Settings:
    return Settings.model_validate(dict(
        vault_path=".", output_path=".", model="test-model", max_chunk_chars=400, min_note_chars=50,
        prompts_dir=PROMPTS))


def test_fields_link_to_other_types_and_say_what_they_hold(world):
    name = world_types.add_type("Test", "Храмы", "Здание храма, не вера и не жречество", fields=TEMPLE_FIELDS)
    temples = entity_types.for_output(world.out)[name]
    fields = {f.name: f for f in temples.fields}
    assert fields["bozhestvo"].link == ("characters",) and fields["bozhestvo"].edge == "serves"
    assert fields["zhretsy"].edge == "zhretsy" and fields["sostoyanie"].required
    _, prompt = entity_types.for_output(world.out).prompt(name, PROMPTS)
    assert "the exact name(s) of characters as written in the note (null if not stated). Кому служит храм." in prompt

    with pytest.raises(ValueError, match="links to 'nowhere'"):
        world_types.add_type("Test", "Корабли", "Корабль", fields=[{"label": "Капитан", "link": ["nowhere"]}])


def test_a_field_without_a_description_keeps_its_prompt():
    # describe is optional and left out of the spec, so the prompts (and
    # caches) of types made before it existed do not change.
    spec = entity_types.FieldSpec(name="role", type="text")
    assert spec.spec() == {"type": "text"}


def test_preview_saves_nothing_and_says_what_is_wrong(world):
    shown = world_types.preview("Test", PROMPTS, label="Храмы", describe="Здание храма", fields=TEMPLE_FIELDS)
    assert shown["name"] == "khramy" and shown["spec"]["fields"]["bozhestvo"]["edge"] == "serves"
    assert "Здание храма" in shown["prompt"]
    assert not (world.out / entity_types.FILE_NAME).exists()
    with pytest.raises(ValueError, match="enum needs"):
        world_types.preview("Test", PROMPTS, label="Храмы", describe="x", fields=[{"label": "a", "type": "enum"}])


def test_only_the_worlds_own_types_can_be_changed(world):
    name = world_types.add_type("Test", "Храмы", "Здание храма", fields=TEMPLE_FIELDS)
    world_types.set_enabled("Test", name, False)
    world_types.change_type("Test", name, describe="Храм или святилище", fields=TEMPLE_FIELDS[:1])
    raw = [t for t in world_types.list_types("Test") if t["name"] == name][0]
    assert raw["describe"] == "Храм или святилище" and raw["fields"] == ["bozhestvo"] and not raw["enabled"]
    with pytest.raises(ValueError, match="default type"):
        world_types.change_type("Test", "characters", describe="people")


def test_trying_a_type_extracts_a_few_notes_and_the_update_reuses_them(world):
    name = world_types.add_type("Test", "Храмы", "Здание храма", fields=TEMPLE_FIELDS)
    result = world_types.try_type("Test", name, ["normal.md"], _settings(), client=FakeClient([TEMPLE] * 5))
    text = world_types.trial_text(result)
    assert text.startswith("1 parts sent to the model, 0 reused")
    assert "- Храм Зари" in text and "bozhestvo: Baron Vex" in text and "«Baron Vex smiled warmly»" in text
    again = world_types.try_type("Test", name, ["normal.md"], _settings(), client=FakeClient([]))
    assert (again["extracted"], again["reused"]) == (0, 1)

    with pytest.raises(ValueError, match="give 1 to 3 notes"):
        world_types.try_type("Test", name, ["a.md", "b.md", "c.md", "d.md"], _settings())
    with pytest.raises(ValueError, match="no such note: missing.md"):
        world_types.try_type("Test", name, ["missing.md"], _settings())


def _cli(monkeypatch, capsys, *argv):
    from world_index import cli

    monkeypatch.setattr(sys, "argv", ["world", *argv])
    with pytest.raises(SystemExit) as exit_info:
        cli.main()
    out = capsys.readouterr()
    return exit_info.value.code, out.out, out.err


def test_cli_adds_with_links_changes_and_shows(world, monkeypatch, capsys, tmp_path):
    code, out, _ = _cli(monkeypatch, capsys, "types", "--world", "Test", "--add", "Храмы", "--describe",
                        "Здание храма", "--field", "Жрецы:list>characters,factions")
    assert code == 0 and "added khramy" in out
    assert entity_types.for_output(world.out)["khramy"].fields[0].link == ("characters", "factions")

    fields = tmp_path / "fields.yaml"
    fields.write_text("- {label: Божество, link: [characters], edge: serves, describe: Кому служит}\n",
                      encoding="utf-8")
    code, out, _ = _cli(monkeypatch, capsys, "types", "--world", "Test", "--change", "khramy",
                        "--fields-file", str(fields))
    assert code == 0 and "changed khramy" in out and "bozhestvo" in out and "zhretsy" not in out

    monkeypatch.setattr(manage, "_settings", lambda args=None: _settings())
    code, out, _ = _cli(monkeypatch, capsys, "types", "--world", "Test", "--show", "khramy")
    assert code == 0 and "edge: serves" in out and "Кому служит" in out
    code, out, _ = _cli(monkeypatch, capsys, "types", "--world", "Test", "--estimate", "khramy")
    assert code == 0 and "units to extract" in out


def test_mcp_tools_design_a_type_without_a_built_world(world, monkeypatch):
    assert "try_type" in s.type_guide()
    assert "characters:" in s.list_types()
    preview = s.preview_type(label="Храмы", describe="Здание храма", fields=TEMPLE_FIELDS)
    assert "edge: serves" in preview and "--- prompt ---" in preview
    assert s.preview_type(label="Храмы", describe="").startswith("not valid:")
    assert s.add_type("Храмы", "Здание храма", fields=TEMPLE_FIELDS).startswith("saved type 'khramy'")
    assert s.add_type("Храмы", "ещё раз").startswith("not saved:")
    assert s.update_type("characters", describe="x").startswith("not saved:")
    assert "units to extract" in s.estimate_type("khramy")

    monkeypatch.setattr(world_types, "make_client", lambda _settings: FakeClient([TEMPLE] * 5))
    assert "- Храм Зари" in s.try_type("khramy", ["normal.md"])
    assert s.set_type_enabled("khramy", False) == "switched 'khramy' off"
    assert s.remove_type("khramy") == "removed 'khramy'"
