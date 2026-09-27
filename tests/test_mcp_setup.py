import json
from pathlib import Path

from extraction_pipeline.control import mcp_setup as ms


# ---------------- default_config_path ----------------

def test_default_config_path_windows(monkeypatch):
    monkeypatch.setattr(ms.sys, "platform", "win32")
    monkeypatch.setenv("APPDATA", r"C:\Users\someone\AppData\Roaming")
    path = ms.default_config_path()
    assert path == Path(r"C:\Users\someone\AppData\Roaming\Claude\claude_desktop_config.json")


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
        "command": "D:\\venv\\python.exe",
        "args": ["-m", "world_index.mcp_server"],
        "cwd": "D:\\repo",
        "env": {"PYTHONPATH": "D:\\repo", "WORLD_DB": "D:\\world.db"},
    }


def test_build_world_server_entry_always_sets_pythonpath():
    entry = ms.build_world_server_entry(None, python_exe=Path("D:/venv/python.exe"), repo_root=Path("D:/repo"))
    assert entry["env"] == {"PYTHONPATH": "D:\\repo"}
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
