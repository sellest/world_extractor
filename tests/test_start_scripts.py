"""The double-click launchers: run the dashboard with uv, or offer to install
uv when it is missing. Only the paths that install nothing are run here."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
windows_only = pytest.mark.skipif(sys.platform != "win32", reason="start.bat is for Windows")
posix_only = pytest.mark.skipif(sys.platform == "win32" or shutil.which("sh") is None,
                                reason="start.command is for macOS and Linux")


def _copy_launcher(tmp_path: Path, name: str) -> Path:
    project = tmp_path / "project"
    project.mkdir()
    shutil.copy2(ROOT / name, project / name)
    return project / name


def _run_bat(launcher: Path, home: Path, path: list[Path], answer: str) -> subprocess.CompletedProcess:
    system32 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
    env = {**os.environ, "USERPROFILE": str(home), "PATH": os.pathsep.join(map(str, [system32, *path]))}
    return subprocess.run(["cmd", "/c", str(launcher)], input=answer + "\n\n", env=env,
                          capture_output=True, text=True, timeout=60)


def _fake_uv_bat(folder: Path) -> None:
    folder.mkdir(parents=True)
    (folder / "uv.bat").write_bytes(b"@echo fake uv %*\r\n")


@windows_only
def test_bat_offers_to_install_uv_and_stops_when_declined(tmp_path):
    launcher = _copy_launcher(tmp_path, "start.bat")
    result = _run_bat(launcher, tmp_path / "home", [], "n")
    assert result.returncode == 1
    assert "Install uv now?" in result.stdout and "run this file again" in result.stdout
    assert "fake uv" not in result.stdout


@windows_only
def test_bat_runs_the_dashboard_with_uv_on_path(tmp_path):
    launcher = _copy_launcher(tmp_path, "start.bat")
    _fake_uv_bat(tmp_path / "bin")
    result = _run_bat(launcher, tmp_path / "home", [tmp_path / "bin"], "n")
    assert "fake uv run main.py" in result.stdout and "Install uv now?" not in result.stdout


def _run_sh(launcher: Path, home: Path, path: list[Path], answer: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "HOME": str(home), "PATH": os.pathsep.join([*map(str, path), "/usr/bin", "/bin"])}
    return subprocess.run(["sh", str(launcher)], input=answer + "\n\n", env=env,
                          capture_output=True, text=True, timeout=60)


def _fake_uv_sh(folder: Path) -> None:
    folder.mkdir(parents=True)
    uv = folder / "uv"
    uv.write_text('#!/bin/sh\necho "fake uv $*"\n', encoding="utf-8")
    uv.chmod(0o755)


@posix_only
def test_command_offers_to_install_uv_and_stops_when_declined(tmp_path):
    if shutil.which("uv", path="/usr/bin:/bin"):
        pytest.skip("uv is installed system-wide here")
    launcher = _copy_launcher(tmp_path, "start.command")
    result = _run_sh(launcher, tmp_path / "home", [], "n")
    assert result.returncode == 1
    assert "Install uv now?" in result.stdout and "open this file again" in result.stdout


@posix_only
def test_command_finds_uv_where_its_installer_puts_it(tmp_path):
    # A Terminal opened before the install doesn't have ~/.local/bin on PATH.
    launcher = _copy_launcher(tmp_path, "start.command")
    _fake_uv_sh(tmp_path / "home" / ".local" / "bin")
    result = _run_sh(launcher, tmp_path / "home", [], "n")
    assert result.returncode == 0 and "fake uv run main.py" in result.stdout
