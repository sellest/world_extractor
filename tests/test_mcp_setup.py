import json
from pathlib import Path

import pytest
import tomlkit

from extraction_pipeline.control import mcp_setup as ms


# ---------------- default_config_path ----------------

def test_default_config_path_windows(monkeypatch):
    monkeypatch.setattr(ms.sys, "platform", "win32")
    monkeypatch.setenv("APPDATA", r"C:\Users\someone\AppData\Roaming")
    path = ms.default_config_path()
    assert path == Path(r"C:\Users\someone\AppData\Roaming") / "Claude" / "claude_desktop_config.json"


def test_default_config_path_macos(monkeypatch):
    monkeypatch.setattr(ms.sys, "platform", "darwin")
    path = ms.default_config_path()
    assert path == Path.home() / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"


# ---------------- build_world_server_entry ----------------

def test_build_world_server_entry_with_db_path():
    entry = ms.build_world_server_entry(
        Path("D:/world.db"), python_exe=Path("D:/venv/python.exe"), repo_root=Path("D:/repo"),
    )
    assert entry == {
        "command": str(Path("D:/venv/python.exe")),
        "args": ["-m", "world_index.mcp_server"],
        "cwd": str(Path("D:/repo")),
        "env": {"PYTHONPATH": str(Path("D:/repo")), "WORLD_DB": str(Path("D:/world.db"))},
    }


def test_build_world_server_entry_always_sets_pythonpath():
    entry = ms.build_world_server_entry(None, python_exe=Path("D:/venv/python.exe"), repo_root=Path("D:/repo"))
    assert entry["env"] == {"PYTHONPATH": str(Path("D:/repo"))}
    assert "WORLD_DB" not in entry["env"]


# ---------------- read_config / merge_world_server ----------------

def test_read_config_returns_empty_dict_when_missing(tmp_path):
    assert ms.read_config(tmp_path / "nope.json") == {}


def test_read_config_reads_existing_file(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"a": 1}), encoding="utf-8")
    assert ms.read_config(path) == {"a": 1}


def test_merge_world_server_preserves_unrelated_content():
    config = {"someOtherSetting": True, "mcpServers": {"other": {"command": "x"}}}
    entry = {"command": "python", "args": [], "cwd": "."}

    merged = ms.merge_world_server(config, entry)

    assert merged["someOtherSetting"] is True
    assert merged["mcpServers"]["other"] == {"command": "x"}
    assert merged["mcpServers"]["world"] == entry
    assert config["mcpServers"] == {"other": {"command": "x"}}  # original untouched


def test_merge_world_server_creates_mcp_servers_key_if_missing():
    merged = ms.merge_world_server({}, {"command": "python"})
    assert merged == {"mcpServers": {"world": {"command": "python"}}}


# ---------------- describe_status ----------------

def test_describe_status_missing_config(tmp_path):
    entry = {"command": "python"}
    status = ms.describe_status(tmp_path / "nope.json", entry)
    assert status == {
        "config_exists": False, "other_servers": [], "world_present": False, "up_to_date": False,
    }


def test_describe_status_up_to_date(tmp_path):
    entry = {"command": "python"}
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"mcpServers": {"world": entry, "other": {"command": "y"}}}), encoding="utf-8")

    status = ms.describe_status(path, entry)

    assert status == {
        "config_exists": True, "other_servers": ["other"], "world_present": True, "up_to_date": True,
    }


def test_describe_status_stale_entry(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"mcpServers": {"world": {"command": "old"}}}), encoding="utf-8")

    status = ms.describe_status(path, {"command": "new"})

    assert status["world_present"] is True
    assert status["up_to_date"] is False


# ---------------- install ----------------

def test_install_writes_merged_config_and_backs_up_existing(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"mcpServers": {"other": {"command": "y"}}}), encoding="utf-8")
    entry = {"command": "python", "args": [], "cwd": "."}

    merged = ms.install(path, entry)

    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert on_disk == merged
    assert on_disk["mcpServers"]["world"] == entry
    assert on_disk["mcpServers"]["other"] == {"command": "y"}
    backup = json.loads((tmp_path / "config.json.bak").read_text(encoding="utf-8"))
    assert backup == {"mcpServers": {"other": {"command": "y"}}}


def test_install_creates_a_new_config_with_no_backup_when_none_existed(tmp_path):
    path = tmp_path / "config.json"
    entry = {"command": "python", "args": [], "cwd": "."}

    ms.install(path, entry)

    assert json.loads(path.read_text(encoding="utf-8"))["mcpServers"]["world"] == entry
    assert not (tmp_path / "config.json.bak").exists()


def test_chatgpt_config_path_uses_codex_home_when_set(monkeypatch, tmp_path):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    assert ms.default_config_path("chatgpt") == tmp_path / "config.toml"


def test_chatgpt_config_path_defaults_to_home(monkeypatch):
    monkeypatch.delenv("CODEX_HOME", raising=False)
    assert ms.default_config_path("chatgpt") == Path.home() / ".codex" / "config.toml"


def test_chatgpt_install_preserves_settings_comments_and_other_servers(tmp_path):
    path = tmp_path / "config.toml"
    original = ('# My settings\nmodel = "my-model" # keep this\n\n'
                '[mcp_servers.other]\ncommand = "other-command"\n\n'
                '[projects."D:/my project"]\ntrust_level = "trusted"\n')
    path.write_text(original, encoding="utf-8")
    entry = ms.build_world_server_entry(None, python_exe=tmp_path / "python.exe", repo_root=tmp_path)
    ms.install(path, entry, "chatgpt")
    text = path.read_text(encoding="utf-8")
    parsed = tomlkit.parse(text)
    assert '# My settings' in text and '# keep this' in text
    assert parsed["model"] == "my-model"
    assert parsed["mcp_servers"]["other"]["command"] == "other-command"
    assert parsed["projects"]["D:/my project"]["trust_level"] == "trusted"
    assert parsed["mcp_servers"]["world"] == entry
    assert path.with_name("config.toml.bak").read_text(encoding="utf-8") == original
    assert ms.describe_status(path, entry, "chatgpt") == {
        "config_exists": True, "other_servers": ["other"], "world_present": True, "up_to_date": True,
    }


def test_chatgpt_install_updates_the_existing_world_once(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('[mcp_servers.world]\nurl = "https://old.example/mcp"\n\n'
                    '[mcp_servers.world.http_headers]\nOld = "old"\n', encoding="utf-8")
    entry = {"command": "python", "args": ["-m", "world_index.mcp_server"], "env": {"PYTHONPATH": "D:\\repo"}}
    assert not ms.describe_status(path, entry, "chatgpt")["up_to_date"]
    ms.install(path, entry, "chatgpt")
    ms.install(path, entry, "chatgpt")
    parsed = tomlkit.parse(path.read_text(encoding="utf-8"))
    assert parsed["mcp_servers"]["world"] == entry
    assert "url" not in parsed["mcp_servers"]["world"]


def test_chatgpt_install_creates_parent_and_valid_toml(tmp_path):
    path = tmp_path / "new" / "config.toml"
    entry = {"command": "python", "args": ["-m", "world_index.mcp_server"]}
    ms.install(path, entry, "chatgpt")
    assert tomlkit.parse(path.read_text(encoding="utf-8"))["mcp_servers"]["world"] == entry
    assert not path.with_name("config.toml.bak").exists()


def test_invalid_chatgpt_config_is_not_overwritten(tmp_path):
    path = tmp_path / "config.toml"
    original = 'model = "unterminated'
    path.write_text(original, encoding="utf-8")
    with pytest.raises(Exception):
        ms.install(path, {"command": "python"}, "chatgpt")
    assert path.read_text(encoding="utf-8") == original
    assert not path.with_name("config.toml.bak").exists()


def test_chatgpt_preview_matches_installed_shape():
    entry = {"command": "python", "args": ["-m", "world_index.mcp_server"], "env": {"PYTHONPATH": "/repo"}}
    language, text = ms.preview(entry, "chatgpt")
    assert language == "toml"
    assert tomlkit.parse(text)["mcp_servers"]["world"] == entry
