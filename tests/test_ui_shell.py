"""The dashboard's Worlds and World screens: their text in both languages, and
the world functions behind them (shared with the CLI)."""
import json
import shutil
import sqlite3
from pathlib import Path

import pytest

from extraction_pipeline.control import i18n, screens
from extraction_pipeline.control.world_run import WorldRun
from world_index import manage, worlds
from world_index import update as wu

FIXTURES = Path(__file__).parent / "fixtures" / "vault"


@pytest.fixture
def english():
    previous = i18n._language
    i18n._language = "en"
    yield
    i18n._language = previous


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("WORLD_REGISTRY", str(tmp_path / "worlds.json"))
    vault = tmp_path / "vault"
    shutil.copytree(FIXTURES, vault)
    manage.create_world("Test", vault, tmp_path / "out")
    return worlds.entry_paths(worlds.load_registry()["Test"])


def test_both_languages_have_the_same_keys():
    en = json.loads((i18n.LOCALES / "en.json").read_text(encoding="utf-8"))
    ru = json.loads((i18n.LOCALES / "ru.json").read_text(encoding="utf-8"))
    assert en.keys() == ru.keys()
    for key in en:  # the same {placeholders} in both
        assert sorted(_fields(en[key])) == sorted(_fields(ru[key])), key


def _fields(text: str) -> list[str]:
    import string
    return [name for _, name, _, _ in string.Formatter().parse(text) if name]


def test_every_update_step_has_a_name():
    assert all(f"step.{stage}" in i18n._strings["en"] for stage in wu.STEPS)


def test_switching_language_relabels_bound_elements_and_is_remembered(tmp_path):
    class Element:
        def __init__(self):
            self.text, self.props, self.is_deleted = "", {}, False

        def set_text(self, text):
            self.text = text

        def update(self):
            pass

    state = tmp_path / "ui.json"
    previous = i18n._language, i18n._bound[:], i18n._listeners[:]
    i18n._bound.clear()  # the dashboard's own elements, if a test imported it
    i18n._listeners.clear()
    try:
        i18n.set_language("en", state)
        button, field = i18n.bind(Element(), "nav.worlds"), i18n.bind(Element(), "create.name", "label")
        heard = []
        i18n.on_change(lambda: heard.append(i18n.current()), owner=button)
        i18n.set_language("ru", state)
        assert (button.text, field.props["label"]) == ("Миры", "Название мира")
        assert heard == ["ru"]

        # A closed browser tab's elements are dropped, not updated.
        button.is_deleted = True
        i18n.set_language("en", state)
        assert button.text == "Миры" and heard == ["ru"] and field.props["label"] == "World name"
        i18n.set_language("ru", state)
        assert i18n.load(state) == "ru"
        with pytest.raises(ValueError):
            i18n.set_language("de", state)
    finally:
        i18n._language, i18n._bound[:], i18n._listeners[:] = previous


def test_unknown_key_falls_back_to_english_then_to_the_key(english):
    i18n._language = "ru"
    i18n._strings["en"]["only.en"] = "English only"
    try:
        assert i18n.t("only.en") == "English only"
        assert i18n.t("no.such.key") == "no.such.key"
    finally:
        del i18n._strings["en"]["only.en"]


def test_overview_of_an_unbuilt_and_a_built_world(world, english):
    overview = manage.world_overview("Test")
    assert not overview["built"] and overview["notes"] == str(world.vault)
    assert screens.overview_lines(overview) == ["Not built yet"]
    assert screens.world_chip(overview) == ("Not built yet", "grey-7") and screens.overview_stats(overview) == []

    world.db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(world.db)
    conn.executescript("CREATE TABLE entities (id INTEGER, inferred INTEGER); CREATE TABLE facts (id INTEGER);"
                       "INSERT INTO entities VALUES (1, 0), (2, 1); INSERT INTO facts VALUES (1), (2), (3);")
    conn.close()
    overview = manage.world_overview("Test")
    assert (overview["entities"], overview["facts"], overview["corrections"]) == (1, 3, 0)
    assert screens.overview_lines(overview) == ["1 entities, 3 facts"]
    assert screens.world_chip(overview) == ("Built", "positive")
    assert screens.overview_stats(overview) == [("category", "1 entities, 3 facts")]

    conn = sqlite3.connect(world.db)
    conn.executescript("DROP TABLE facts")
    conn.close()
    overview = manage.world_overview("Test")
    assert overview["db_error"] and screens.overview_lines(overview) == [i18n.t("worlds.outdated")]
    assert screens.world_chip(overview) == ("Outdated", "warning") and screens.overview_stats(overview) == []


def test_create_world_refuses_a_bad_name_folder_or_duplicate(world, tmp_path):
    with pytest.raises(ValueError, match="name"):
        manage.create_world("  ", world.vault, tmp_path / "x")
    with pytest.raises(ValueError, match="no notes folder"):
        manage.create_world("Other", tmp_path / "missing", tmp_path / "x")
    with pytest.raises(ValueError, match="exists"):
        manage.create_world("Test", world.vault, tmp_path / "x")
    manage.create_world("Test", world.vault, tmp_path / "x", replace=True)
    assert worlds.entry_paths(worlds.load_registry()["Test"]).out == (tmp_path / "x").resolve()


def test_connect_adds_the_world_server_and_keeps_other_servers(tmp_path):
    config = tmp_path / "claude_desktop_config.json"
    config.write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}}), encoding="utf-8")
    assert not manage.is_connected("claude", config)
    assert manage.connect("claude", config) == config
    assert manage.is_connected("claude", config)
    assert set(json.loads(config.read_text(encoding="utf-8"))["mcpServers"]) == {"other", "world"}
    with pytest.raises(ValueError):
        manage.connect("emacs", config)


def test_progress_reads_the_checkpoint_and_the_unit_count(world, tmp_path, english):
    runner = WorldRun(tmp_path / "state")
    assert runner.progress(world)["fraction"] == 0
    world.process.mkdir(parents=True, exist_ok=True)
    wu.state_path(world).write_text(json.dumps({"status": "running", "step": 0, "stage": "Extract notes",
                                                "summary": {}}), encoding="utf-8")
    runner.status_path.parent.mkdir(parents=True)
    runner.status_path.write_text(json.dumps({"done": 5, "total": 10}), encoding="utf-8")
    view = runner.progress(world)
    assert view["fraction"] == pytest.approx(0.5 / len(wu.STEPS))
    assert screens.progress_text(view) == "Step 1 of 5: Extract notes — 5/10 parts"

    wu.state_path(world).write_text(json.dumps({"status": "completed", "next_step": 5,
                                                "summary": {"Merge notes": "3 note/type groups"}}),
                                    encoding="utf-8")
    view = runner.progress(world)
    assert view["fraction"] == 1.0 and not view["running"]
    assert screens.summary_text(view["summary"]) == "Merge notes: 3 note/type groups"


def test_estimate_text(english):
    text = screens.estimate_text({"notes": 4, "units": 9, "to_extract": 2, "characters": 3500,
                                  "prompt_characters": 3500, "model": "m"})
    assert text.startswith("2 of 9 parts of 4 notes need the model (about 2 000 input tokens, m)")


def test_the_world_screen_runs_the_remembered_choice(tmp_path):
    runner = WorldRun(tmp_path / "state")
    screen = runner.command("Test", Path("config.yaml"), [], None, [])
    assert "--layer" not in screen and "--only" not in screen
    scoped = runner.command("Test", Path("config.yaml"), ["player"], "account", [])
    assert scoped[scoped.index("--layer") + 1] == "account" and scoped[scoped.index("--only") + 1] == "player"


def test_connection_status_tells_missing_outdated_and_ok_apart(tmp_path):
    config = tmp_path / "claude_desktop_config.json"
    assert manage.connection_status("claude", config) == "missing"
    manage.connect("claude", config)
    assert manage.connection_status("claude", config) == "ok"
    data = json.loads(config.read_text(encoding="utf-8"))
    data["mcpServers"]["world"]["command"] = "C:/old/install/python.exe"  # the project moved since
    config.write_text(json.dumps(data), encoding="utf-8")
    assert manage.connection_status("claude", config) == "outdated" and manage.is_connected("claude", config)
    config.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError, match="can't read"):
        manage.connection_status("claude", config)


def test_cli_connect_check_names_each_app(monkeypatch, capsys, tmp_path):
    import sys

    from extraction_pipeline.control import mcp_setup
    from world_index import cli

    monkeypatch.setattr(mcp_setup, "default_config_path", lambda client="claude": tmp_path / f"{client}.cfg")
    monkeypatch.setattr(sys, "argv", ["world", "connect", "--check"])
    with pytest.raises(SystemExit) as exit_info:
        cli.main()
    assert exit_info.value.code == 0
    assert capsys.readouterr().out.splitlines() == ["Claude Desktop: missing", "ChatGPT desktop / Codex: missing"]


def test_cli_key_model_and_check(monkeypatch, capsys, tmp_path):
    import io
    import sys

    from extraction_pipeline import api_keys, config
    from extraction_pipeline.control import mcp_setup
    from world_index import cli

    monkeypatch.setenv("WORLD_REGISTRY", str(tmp_path / "worlds.json"))
    monkeypatch.setenv("WORLD_API_KEYS", str(tmp_path / "keys.json"))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(mcp_setup, "default_config_path", lambda client="claude": tmp_path / f"{client}.cfg")
    local = tmp_path / "config.local.yaml"
    local.write_text((Path(config.__file__).with_name("config.yaml")).read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(manage, "default_config_path", lambda: local)
    monkeypatch.setattr(manage, "ensure_local_config", lambda: local)

    def run(*argv, stdin=""):
        monkeypatch.setattr(sys, "argv", ["world", *argv])
        monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
        with pytest.raises(SystemExit) as exit_info:
            cli.main()
        captured = capsys.readouterr()
        return exit_info.value.code, captured.out + captured.err

    code, out = run("check")
    assert code == 1 and "[!!] ChatGPT key: none" in out and "[!!] worlds: none" in out
    code, out = run("key", "--provider", "openai", "--name", "home", stdin="sk-secret-test\n")
    assert code == 0 and "sk-secret-test" not in out and api_keys.key_for("openai") == "sk-secret-test"
    code, out = run("key", "--list", "--provider", "openai")
    assert out.strip() == "ChatGPT keys: home; in use: home"
    code, out = run("model", "--provider", "openai", "--model", "some-model")
    assert code == 0 and 'model: "some-model"' in local.read_text(encoding="utf-8")
    code, out = run("model")
    assert out.strip() == "openai/some-model"
    code, out = run("check")
    assert "[ok] ChatGPT key: home" in out and "[ok] model: openai/some-model" in out


def test_stop_now_stops_at_the_step_the_update_is_on(world, tmp_path):
    class Process:
        terminated = False

        def poll(self):
            return None

        def terminate(self):
            self.terminated = True

    runner = WorldRun(tmp_path / "state")
    runner.name, runner.process = "Test", Process()
    world.process.mkdir(parents=True, exist_ok=True)
    wu.state_path(world).write_text(json.dumps({"status": "running", "step": 0}), encoding="utf-8")
    runner.stop_now()
    assert runner.process.terminated and not runner.stop_path.exists()  # extraction: at once, the rest is cached

    runner.process = Process()
    wu.state_path(world).write_text(json.dumps({"status": "running", "step": 3}), encoding="utf-8")
    runner.stop_now()
    assert not runner.process.terminated and runner.stop_path.exists()  # a later step finishes first
